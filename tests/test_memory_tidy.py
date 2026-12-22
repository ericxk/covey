"""整理记忆 (COVEY_MEMORY on, app/memory/memory_tidy.py, core/project_memory.py settle and unsettle, cards/digest.py memory_elements,
app/panels/digest.py memory_click): once a day, a project's 资料 and 决定 (memory.json's lines and decisions.jsonl's) put away by rules
alone (done, foreign, unused: only ``memory_used``, ``show`` and a question answered before count as a use, never being
carried) and put back by 撤销, never a 规矩 (the owner's nor the lead's), and the evening digest's part with its one button; no
model is asked.

ElsewhereTest is what went wrong once: a topic of one project asked the owner, on one card, how eight lines of another
project's memory should count from now on (a migration), the answers were noted as the first project's 当前决定, and that night's
整理 left six of them there and wrote two of the other project's rules into the first as its own."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support import UNSET_OFF
from support import make_context
from support import legacy_memory

from covey.app.memory import memory_tidy
from covey.cards.digest import MEMORY_KIND, digest_card, digest_text, memory_elements
from covey.core import memory, memory_usage, memstore, project_memory, projects
from covey.core.state import write_json

ON = {memory.ENV: "1", projects.ENV: "1", projects.MEMORY_ENV: "1"}
PID, CHAT = "a1b2c3d4e5f6", "oc_owner_dm"
DAY = 86400
NOW = 1_800_000_000.0


def buttons(card):
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("tag") == "button":
                found.append(node["behaviors"][0]["value"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(card)
    return found


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patcher = mock.patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                               if not name.startswith(("COVEY_", "LARK_BRIDGE_"))} | UNSET_OFF, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.dict(os.environ, ON)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = make_context(Path(tmp.name))
        self.state = self.ctx.state_dir
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="网关", goal="把网关发出去", project_id=PID, now=NOW))
        self.logs = []

    def line(self, text, source="owner_answer", kind="decision", at=NOW):
        entry, _ = project_memory.add(self.state, PID, text, kind, source, now=at)
        return entry["id"]

    def tidy(self):
        return memory_tidy.MemoryTidy(mock.Mock(log=self.logs.append))

    def parts(self):
        found = {}
        for row in project_memory.stored(self.state, PID):
            if not row["deleted"]:
                found[row["text"]] = memory.describe(row)
        return found


class SettleTest(Case):
    def test_a_settled_line_is_history_and_unsettle_puts_it_back(self):
        one = self.line("现在部署吗→部署")
        settled = project_memory.settle(self.state, PID, [{"id": one, "valid": "done"}, {"id": "nope", "valid": "done"}])
        self.assertEqual(settled, [(one, {})])
        self.assertEqual(self.parts()["现在部署吗→部署"]["layer"], memory.HISTORY)
        self.assertEqual(project_memory.unsettle(self.state, PID, settled), [one])
        self.assertEqual(self.parts()["现在部署吗→部署"]["part"], memory.DECISION)

    def test_superseded_keeps_who_replaced_it(self):
        old, new = self.line("用 A 方案"), self.line("改用 B 方案")
        project_memory.settle(self.state, PID, [{"id": old, "valid": "superseded", "superseded_by": new}])
        facts = self.parts()["用 A 方案"]
        self.assertEqual((facts["valid"], facts["superseded_by"]), ("superseded", new))


class RunTest(Case):
    def test_idle_lines_are_put_away_the_owners_rules_stay_and_what_went_is_in_the_log(self):
        a = self.line("主人答：镜像先发预发吗？→先发预发（推荐）", at=NOW - 40 * DAY)
        b = self.line("主人答：用哪个配置？→A", at=NOW - 40 * DAY)
        self.line("用中文回复", source="owner", kind="constraint", at=NOW - 40 * DAY)  # His 长期约定: never put away.
        run = self.tidy().run(self.ctx, CHAT, NOW, now=NOW)
        parts = self.parts()
        self.assertEqual(parts["主人答：镜像先发预发吗？→先发预发（推荐）"]["valid"], "done")
        self.assertEqual(parts["用中文回复"]["part"], memory.RULE)
        view = memory_tidy.view_of(run)
        self.assertEqual(view["away"], {"idle": 2, "done": 0, "foreign": 0})
        self.assertEqual(sorted(entry for entry, _, _ in run["projects"][0]["settled"]), sorted([a, b]))
        logged = [row for row in memstore.log_read(self.state) if row["action"] == "archive"]  # And what went away is in 记录.
        self.assertEqual(len(logged[0]["refs"]), 2)
        self.assertEqual(len(memstore.undo(self.state, logged[0]["undo_token"], now=NOW + 1)), 2)  # That line's own 撤销.
        self.assertEqual(self.parts()["主人答：镜像先发预发吗？→先发预发（推荐）"]["valid"], "active")

    def test_a_line_nobody_used_for_long_goes_without_the_model_and_one_used_stays(self):
        stale = self.line("主人答：旧问题→旧回答", at=NOW - 40 * DAY)
        used = self.line("主人答：常用的问题→常用的回答", at=NOW - 40 * DAY)
        legacy_memory.noted(self.state, [f"project:{PID}:{used}"], now=NOW - 2 * DAY)
        run = self.tidy().run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual(self.parts()["主人答：旧问题→旧回答"]["valid"], "done")
        self.assertEqual(self.parts()["主人答：常用的问题→常用的回答"]["valid"], "active")
        self.assertEqual(memory_tidy.view_of(run)["away"]["idle"], 1)
        self.assertEqual(stale, run["projects"][0]["settled"][0][0])

    def test_only_memory_used_show_and_a_question_answered_before_count_as_a_use_never_being_carried(self):
        """T908 4.2: being carried whole every turn is no use (a line carried and never of use stayed for good); a checkpoint's
        ``memory_used``, ``covey memory show`` and a question it answered before (question_dedup) are."""
        carried = self.line("主人答：天天带的问题→天天带的回答", at=NOW - 40 * DAY)
        listed = self.line("主人答：只列标题的问题→只列标题的回答", at=NOW - 40 * DAY)
        confirmed = self.line("主人答：确认过的问题→确认过的回答", at=NOW - 40 * DAY)
        used = {kind: self.line(f"主人答：{kind}用到的问题→回答", at=NOW - 40 * DAY) for kind in ("dedup", "show", "memory_used")}
        with mock.patch("time.time", return_value=NOW - DAY):
            memory_usage.carried(self.state, [f"project:{PID}:{carried}"])
            memory_usage.listed(self.state, [f"project:{PID}:{listed}"])
            memory_usage.signal(self.state, [f"project:{PID}:{confirmed}"], "confirm")
            for kind, entry in used.items():
                memory_usage.signal(self.state, [f"project:{PID}:{entry}"], kind)
        self.tidy().run(self.ctx, CHAT, NOW, now=NOW)
        parts = self.parts()
        self.assertEqual(parts["主人答：天天带的问题→天天带的回答"]["valid"], "done")
        self.assertEqual(parts["主人答：只列标题的问题→只列标题的回答"]["valid"], "done")
        self.assertEqual(parts["主人答：确认过的问题→确认过的回答"]["valid"], "done")
        for kind in used:
            self.assertEqual(parts[f"主人答：{kind}用到的问题→回答"]["valid"], "active", kind)
        row = memory_usage.counts(self.state)[f"project:{PID}:{carried}"]
        self.assertEqual((row["e"], row["last"]), (1.0, 0.0))  # Counted for the ranking, not as a use.

    def test_decisions_jsonl_is_read_and_its_idle_decision_goes_and_comes_back(self):
        """T908: 整理记忆 read only memory.json, so not one of the answers noted since (decisions.jsonl) was ever put in order."""
        old = memstore.add_decision(self.state, scope="project", owner_key=PID, question="镜像先发预发吗？", answer="先发预发",
                                    topic_key="ab" * 16, question_ref="0123456789abcdef-1", now=NOW - 40 * DAY)
        fresh = memstore.add_decision(self.state, scope="project", owner_key=PID, question="超时设多少？", answer="30 秒",
                                      topic_key="ab" * 16, question_ref="0123456789abcdef-2", now=NOW - DAY)
        tidy = self.tidy()
        run = tidy.run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual(run["projects"][0]["decided"], [[old.ref, "idle"]])
        self.assertEqual(memstore.find(self.state, old.ref).status, "done")
        self.assertEqual(memstore.find(self.state, fresh.ref).status, "active")
        self.assertEqual(memory_tidy.view_of(run)["away"], {"idle": 1, "done": 0, "foreign": 0})
        tidy.decide(self.ctx, run["id"], "undo")
        self.assertEqual(memstore.find(self.state, old.ref).status, "active")

    def test_no_rule_is_ever_put_away_the_owners_nor_the_leads(self):
        owner = memstore.add(self.state, kind="rule", scope="project", owner_key=PID, text="合入前先跑全量", now=NOW - 400 * DAY)
        lead = memstore.add(self.state, kind="rule", scope="project", owner_key=PID, text="不碰同事的机器", said="summary",
                            by="lead", now=NOW - 400 * DAY)
        older = self.line("改共享配置前先问负责人", source="lead", kind="constraint", at=NOW - 400 * DAY)
        memstore.add(self.state, kind="note", scope="project", owner_key=PID, text="预发地址在简报里", said="summary", by="lead",
                     now=NOW - 400 * DAY)
        run = self.tidy().run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual(memory_tidy.view_of(run)["away"]["idle"], 1)  # The note alone.
        self.assertEqual([memstore.find(self.state, entry.ref).status for entry in (owner, lead)], ["active", "active"])
        kinds = {entry.ref: entry.kind for entry in memstore.entries(self.state, scope="project", owner_key=PID, statuses=None)}
        self.assertEqual(kinds[f"project:{PID}:{older}"], "note")  # An older lead's limit no turn carried: read as a 资料,
        self.assertEqual(memstore.find(self.state, f"project:{PID}:{older}").status, "active")  # and still never put away.

    def test_it_runs_with_the_memory_alone_once_a_day_and_not_with_the_memory_off(self):
        """T908 4.2: it ran only with 记忆自己长 and the 早晚汇总 both on; now with COVEY_MEMORY, its own worker once a day."""
        self.line("主人答：旧问题→旧回答", at=NOW - 40 * DAY)
        tidy = self.tidy()
        with mock.patch.object(memory, "learning", return_value=False):
            self.assertEqual([name for name, _ in tidy.threads()], ["memory-tidy"])
            first = tidy.tick(self.ctx, now=NOW)
            self.assertEqual(memory_tidy.view_of(first)["away"]["idle"], 1)
            self.assertEqual(tidy.tick(self.ctx, now=NOW + 3600)["id"], first["id"])  # The same day: the same run.
            self.assertNotEqual(tidy.tick(self.ctx, now=NOW + DAY)["id"], first["id"])
        with mock.patch.dict(os.environ, {memory.ENV: "0"}):
            self.assertEqual(tidy.threads(), ())
            self.assertEqual(tidy.tick(self.ctx, now=NOW + 2 * DAY), {})

    def test_a_slot_is_tidied_once(self):
        self.line("主人答：旧问题→旧回答", at=NOW - 40 * DAY)
        tidy = self.tidy()
        self.assertEqual(tidy.view(self.ctx, CHAT, NOW, now=NOW)["away"]["idle"], 1)
        self.line("主人答：另一个旧问题→回答", at=NOW - 40 * DAY)
        self.assertEqual(tidy.view(self.ctx, CHAT, NOW, now=NOW)["away"]["idle"], 1)  # Not tidied again: the run is kept.
        self.assertEqual(len(memory_tidy.load(self.state)["runs"]), 1)

    def test_undo_puts_back_what_it_put_away_once_and_the_retired_buttons_decide_nothing(self):
        self.line("主人答：旧问题→旧回答", at=NOW - 40 * DAY)
        tidy = self.tidy()
        run = tidy.run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual(self.parts()["主人答：旧问题→旧回答"]["valid"], "done")
        for op in ("confirm", "wrong"):  # 确认长期 and 不对 of an older card: the run as it is.
            self.assertFalse(tidy.decide(self.ctx, run["id"], op, now=NOW).get("undone"))
        self.assertEqual(self.parts()["主人答：旧问题→旧回答"]["valid"], "done")
        undone = tidy.decide(self.ctx, run["id"], "undo")
        self.assertTrue(undone["undone"])
        self.assertEqual(self.parts()["主人答：旧问题→旧回答"]["valid"], "active")
        back = memstore.log_read(self.state)[0]  # The 撤销 is in 记录 too (T1039): the line put back, by the owner.
        self.assertEqual((back["who"], back["action"], back["because"]), ("owner", "restore", {"source": "tidy_undo"}))
        self.assertIsNone(tidy.decide(self.ctx, "tdeadbeef", "undo"))

    def test_a_record_an_older_release_wrote_is_read_and_its_new_rules_and_cursors_are_ignored(self):
        write_json(memory_tidy.path(self.state), {"schema_version": 1, "cursors": {PID: 40}, "runs": [
            {"id": "t0a1b2c3d", "slot": NOW, "chat_id": CHAT, "at": NOW, "expired": [], "projects": [
                {"id": PID, "name": "网关", "settled": [["e1", {}, "superseded"], ["e2", {}, "idle"]],
                 "rules": [{"entry": "e3", "text": "发网关镜像都先发预发", "state": "open"}]}]}]})
        run = memory_tidy.load(self.state)["runs"][0]
        view = memory_tidy.view_of(run)
        self.assertEqual(view["away"], {"idle": 1, "done": 1, "foreign": 0})  # A line the model called superseded counts as done.
        self.assertNotIn("rules", view)
        self.assertNotIn("cursors", memory_tidy.load(self.state))



OTHER = "f6e5d4c3b2a1"
CARD = "0f0e0d0c0b0a0908"  # The migration card's question record.


class ElsewhereTest(Case):
    """A topic of this project (网关) sorted out the memory of another project (回放, ``OTHER``) on one question card."""

    BASELINE = "回放口径（主人定）：每次回放另抽新的 50 个请求，新旧两版一起跑，抖动导致的差也算差，不拿抖动解释变差的请求。"
    SERVICE = "评估时不能把“挪给下游”直接算作合理的减少，要核实下游真的接住了，并说清每个指标的含义和判定方法。"

    def setUp(self):
        super().setUp()
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="回放", goal="回放工具上线", project_id=OTHER,
                                                        now=NOW))
        self.theirs = [project_memory.add(self.state, OTHER, text, "decision", "lead", now=NOW - 3 * DAY)[0]["id"]
                       for text in (self.BASELINE, self.SERVICE)]

    def migration(self, token=CARD):
        """The card as an older release noted it: a 当前决定 for each of 回放's lines, 长期都照这条做, each then carried out on
        its line by a correction whose origin names the question (as the migration's script wrote it)."""
        lines = [{"index": i, "item": f"memory-{entry}",
                  "text": f"主人答：回放专项的记忆〔{entry}〕「{text}」这条以后怎么算？→长期都照这条做（推荐）"}
                 for i, (entry, text) in enumerate(zip(self.theirs, (self.BASELINE, self.SERVICE)), 1)]
        legacy_memory.note_answers(self.state, PID, {"token": token, "topic_id": "ab" * 16}, lines, now=NOW - 2 * DAY)
        for entry in self.theirs:
            project_memory.fix(self.state, OTHER, entry, "confirm", now=NOW - 2 * DAY,
                               origin={"message_id": "om_card", "question": token, "item": f"memory-{entry}"})
        return [project_memory.answer_id(token, i) for i in (1, 2)]

    def facts(self, entry):
        return memory.describe(next(row for row in project_memory.stored(self.state, PID) if row["id"] == entry))

    def test_a_card_that_sorted_out_another_projects_memory_goes_by_rules(self):
        card = self.migration()
        for text in ("主人答：网关先发预发吗？→先发预发（推荐）", "主人答：这次网关也先发预发吗？→先发预发", "主人答：网关超时设多少？→30 秒"):
            self.line(text)
        tidy = self.tidy()
        run = tidy.run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual([(self.facts(entry)["valid"], self.facts(entry)["layer"]) for entry in card], [("done", memory.HISTORY)] * 2)
        self.assertEqual(run["projects"][0]["settled"], [[card[0], {}, "foreign"], [card[1], {}, "foreign"]])
        self.assertEqual(memory_tidy.view_of(run)["away"], {"idle": 0, "done": 0, "foreign": 2})
        tidy.decide(self.ctx, run["id"], "undo")
        self.assertEqual([self.facts(entry)["part"] for entry in card], [memory.DECISION] * 2)

    def test_an_answer_carried_out_on_another_line_goes_as_done_and_one_that_corrected_itself_stays(self):
        mine = self.line("网关用 A 方案部署", source="lead")
        token = "0123456789abcdef"
        legacy_memory.note_answers(self.state, PID, {"token": token}, [
            {"index": 1, "item": "keep", "text": "主人答：网关用 A 方案那条以后怎么算？→长期都照这条做"},
            {"index": 2, "item": "scope", "text": "主人答：超时只管预发吗？→只管预发"}], now=NOW - DAY)
        project_memory.fix(self.state, PID, mine, "confirm", origin={"message_id": "om_card", "question": token, "item": "keep"},
                           now=NOW)
        second = project_memory.answer_id(token, 2)
        project_memory.fix(self.state, PID, second, "scope", origin={"message_id": "om_card", "question": token, "index": 2},
                           applies="只在预发", now=NOW)
        run = self.tidy().run(self.ctx, CHAT, NOW, now=NOW)
        self.assertEqual(run["projects"][0]["settled"], [[project_memory.answer_id(token, 1), {}, "done"]])
        self.assertEqual(self.facts(second)["part"], memory.DECISION)  # Its own correction holds nothing elsewhere.
        self.assertEqual(self.facts(mine)["part"], memory.RULE)

class CardTest(Case):
    VIEW = {"run": "t0a1b2c3d", "away": {"idle": 1, "done": 8}, "undone": False}

    def test_the_part_says_what_went_away_and_has_its_one_button(self):
        elements = memory_elements({"memory_tidy": self.VIEW})
        text = json.dumps(elements, ensure_ascii=False)
        self.assertIn("收起 9 条：办完的 8 条、很久没用的 1 条", text)
        self.assertNotIn("候选", text)  # The evening candidates are gone.
        self.assertIn("可在网页「记忆」记录中恢复", text)
        self.assertNotIn("新约定", text)
        self.assertEqual([value["op"] for value in buttons(elements)], ["undo"])
        self.assertTrue(all(value["kind"] == MEMORY_KIND and value["run"] == "t0a1b2c3d" for value in buttons(elements)))
        elsewhere = {**self.VIEW, "away": {"idle": 0, "done": 2, "foreign": 6}}
        self.assertIn("收起 8 条：办完的 2 条、别的专项的 6 条", json.dumps(memory_elements({"memory_tidy": elsewhere}), ensure_ascii=False))

    def test_decided_and_undone_are_grey_lines_and_none_without_the_part(self):
        view = {**self.VIEW, "undone": True}
        text = json.dumps(memory_elements({"memory_tidy": view}), ensure_ascii=False)
        self.assertIn("已撤销，都放回去了", text)
        # A view an older release saved (rules with 确认长期 and 不对) is drawn without them.
        old = {**self.VIEW, "rules": [{"project": PID, "name": "网关", "entry": "e1", "text": "发网关镜像都先发预发", "state": "open"}]}
        self.assertEqual([value["op"] for value in buttons(memory_elements({"memory_tidy": old}))], ["undo"])
        self.assertEqual(buttons(memory_elements({"memory_tidy": view})), [])
        self.assertEqual(memory_elements({}), [])

    def test_the_digest_card_and_its_markdown_carry_it(self):
        view = {"slot": NOW, "since": NOW - DAY, "waiting": [], "running": [], "done": [], "memory_tidy": self.VIEW}
        self.assertIn("整理记忆", json.dumps(digest_card(view), ensure_ascii=False))
        self.assertIn("收起 9 条", digest_text(view))


class ClickTest(Case):
    def test_the_owners_click_is_decided_after_the_ack_and_others_are_ignored(self):
        from covey.app.panels.digest import Digest
        digest = Digest(mock.Mock(log=self.logs.append), mock.Mock(), mock.Mock())
        digest.memory_tidy = mock.Mock()
        event = {"message_id": "om_card"}
        with mock.patch("covey.app.panels.digest.after_ack", side_effect=lambda work: work()), \
                mock.patch.object(digest, "memory_decided") as decided:
            self.assertEqual(digest.claim(self.ctx, event, {"kind": MEMORY_KIND, "run": "t0a1b2c3d", "op": "undo"}, True),
                             "digest_memory")
            self.assertEqual(digest.claim(self.ctx, event, {"kind": MEMORY_KIND, "run": "bad", "op": "undo"}, True),
                             "digest_memory_ignored")
            self.assertEqual(digest.claim(self.ctx, event, {"kind": MEMORY_KIND, "run": "t0a1b2c3d", "op": "undo"}, False),
                             "owner_only")
        decided.assert_called_once_with(self.ctx, "om_card", "t0a1b2c3d", "undo")

    def test_an_older_cards_确认长期_and_不对_say_they_are_gone_and_decide_nothing(self):
        from covey.app.panels.digest import Digest
        digest = Digest(mock.Mock(log=self.logs.append), mock.Mock(), mock.Mock())
        digest.memory_tidy = mock.Mock()
        event = {"message_id": "om_card", "chat_id": CHAT, "event_id": "ev1"}
        for op in ("confirm", "wrong"):
            with mock.patch("covey.app.panels.digest.after_ack", side_effect=lambda work: work()), \
                    mock.patch.object(digest, "memory_decided") as decided:
                self.assertEqual(digest.claim(self.ctx, event, {"kind": MEMORY_KIND, "run": "t0a1b2c3d", "op": op, "project": PID,
                                                                "entry": "e1"}, True), "digest_memory_retired")
            decided.assert_not_called()
            digest.messenger.reply.assert_called()
        digest.memory_tidy.decide.assert_not_called()


class OneOffBatchArchiveTest(Case):
    """Deterministic auto-archival of completed one-off batch decisions as history (status ``done``) with zero false
    positives on long-term direction, architecture, design, division-of-labor, and preference decisions."""

    def setUp(self):
        super().setUp()
        from support.records import write_topic
        self.lead_tid = projects.lead_topic_id(CHAT, PID)
        write_topic(self.state, topic_id=self.lead_tid, chat_id=CHAT,
                    project=projects.project_field(PID, projects.LEAD))

    def _write_topic_job(self, topic_id: str, *, number: int, status: str, finished_at: float) -> None:
        from datetime import datetime, timezone
        from support.records import write_job, write_topic

        write_topic(self.state, topic_id=topic_id, chat_id=CHAT, topic_number=number,
                    project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, topic_id)
        job_path = self.state / "jobs" / f"job-{number}.json"
        if job_path.exists():
            job_path.unlink()
        iso = datetime.fromtimestamp(finished_at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_job(self.state, f"job-{number}", topic_id=topic_id, chat_id=CHAT, job_id=number,
                  status=status, created_at=iso, updated_at=iso, finished_at=iso,
                  timings={"execution_finished": finished_at})

    def test_member_topic_one_off_batch_decision_waits_for_completion_and_grace_then_archives_as_history(self):
        from covey.core import memory_search

        tid = "11" * 32
        self._write_topic_job(tid, number=501, status="running", finished_at=NOW - 48 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="M1-P4 这批改动是否现在合进 covey 主干并自动上线本机？", answer="同意合入并上线",
            topic_key=tid, question_ref="a1" * 8 + "-1", now=NOW - 48 * 3600,
        )
        # 1. Member topic still running -> stays active.
        self.tidy().run(self.ctx, CHAT, "2026-12-20", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # 2. Member topic waiting_user -> stays active.
        self._write_topic_job(tid, number=501, status="waiting_user", finished_at=NOW - 48 * 3600)
        self.tidy().run(self.ctx, CHAT, "2026-12-21", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # 3. Member topic done only 6h ago (< 24h grace) -> stays active.
        self._write_topic_job(tid, number=501, status="done", finished_at=NOW - 6 * 3600)
        self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # 4. Member topic done 25h ago (>= 24h grace) -> auto-archived as status="done", text preserved & searchable!
        self._write_topic_job(tid, number=501, status="done", finished_at=NOW - 25 * 3600)
        run = self.tidy().run(self.ctx, CHAT, "2026-12-23", now=NOW)
        archived = memstore.find(self.state, dec.ref)
        self.assertEqual(archived.status, "done")
        self.assertIn("M1-P4", archived.text)
        self.assertEqual(run["projects"][0]["decided"], [[dec.ref, memory_tidy.BATCH_DONE]])
        self.assertEqual(memory_tidy.view_of(run)["away"], {"idle": 0, "done": 1, "foreign": 0})
        hits = memory_search.search(self.state, "M1-P4 合进主干上线", topic_id=self.lead_tid)
        self.assertTrue(any(hit["code"] == dec.code and hit["status"] == "done" for hit in hits), hits)

    def test_lead_topic_one_off_batch_decision_waits_for_referenced_topic_and_72h_grace(self):
        ref_tid = "22" * 32
        self._write_topic_job(ref_tid, number=502, status="running", finished_at=NOW - 96 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="T502 查出本机残留进程，是否授权派话题做精准清理？", answer="同意清理",
            topic_key=self.lead_tid, question_ref="b2" * 8 + "-1", now=NOW - 96 * 3600,
        )
        # Referenced T502 is still running even though decision is 96h old -> stays active.
        self.tidy().run(self.ctx, CHAT, "2026-12-20", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # T502 finishes, but only 24h ago (< 72h lead grace) -> stays active.
        self._write_topic_job(ref_tid, number=502, status="done", finished_at=NOW - 24 * 3600)
        self.tidy().run(self.ctx, CHAT, "2026-12-21", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # T502 finished 73h ago (>= 72h grace) -> auto-archived!
        self._write_topic_job(ref_tid, number=502, status="done", finished_at=NOW - 73 * 3600)
        self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "done")

    def test_recent_use_protects_one_off_decision_until_24h_idle(self):
        tid = "33" * 32
        self._write_topic_job(tid, number=503, status="done", finished_at=NOW - 48 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="本次 1a-2 修复分支 c0ffee12 是否现在合入主干？", answer="同意合入",
            topic_key=tid, question_ref="c3" * 8 + "-1", now=NOW - 48 * 3600,
        )
        with mock.patch("time.time", return_value=NOW - 6 * 3600):
            memory_usage.signal(self.state, [dec.ref], "show")
        self.tidy().run(self.ctx, CHAT, "2026-12-21", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")
        # 25h after last use -> archives cleanly.
        self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW + 20 * 3600)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "done")

    def test_long_term_direction_design_division_and_preference_decisions_have_zero_false_positives(self):
        tid = "44" * 32
        self._write_topic_job(tid, number=504, status="done", finished_at=NOW - 15 * DAY)
        long_term_cases = [
            ("这个专项以后派活，用哪家模型怎么分？", "后端排查和审查用 Claude Opus，前端改版用 Gemini Neon"),
            ("本专项当前要不要切到 Flux Neon 立刻跑，并把无额度默认顺序定为 Flux -> Claude -> Codex？", "切到 Flux 并按这个默认顺序"),
            ("运行日志、部署临时目录和缓存默认迁到本机持久盘？", "全部迁到本机持久盘"),
            ("AsterGate 默认清空静态覆写，仅保留真实部署参数？", "同意全员配置打平"),
            ("批量合入要不要改成按改动自动选测并全员统一生效？", "改成按改动选测"),
            ("网页工作台替换现网组件库选哪套？", "统一选 Base UI 组件库"),
            ("允许后续清理残留轮次并直接标完成吗？", "允许后续直接清理"),
            ("这一波已全部验完上线，接下来按哪一步走？", "先开 2.0 存储重构主线"),
            ("10:00 群日报里同事人参与占比主指标怎么展示？", "只放主指标和趋势"),
            ("手机话题顶栏 U47 版式按哪套视觉样张做？", "按第二套留白样张"),
            ("状态服务底层存储分层方案选哪一版？", "选 SQLite WAL 单写多读方案"),
            ("以后所有合入前的门禁必须跑完结构检查再交卷吗？", "是的，每次都跑全"),
            ("本专项后续稳跑三天再进 stable 吗？", "稳跑三天再进 stable"),
            ("跨批次共性优化是否优先收进主干不再留功能开关？", "一律不留开关直接进主干"),
            ("工作台配色和三栏骨架要不要保留旧版样式？", "不用守旧，直接大力度重构"),
        ]
        entries = [
            memstore.add_decision(
                self.state, scope="project", owner_key=PID, question=q, answer=a,
                topic_key=tid if idx % 2 else self.lead_tid, question_ref=f"d{idx:015d}-1", now=NOW - 15 * DAY,
            )
            for idx, (q, a) in enumerate(long_term_cases)
        ]
        run = self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memory_tidy.view_of(run), {})
        for entry in entries:
            self.assertEqual(memstore.find(self.state, entry.ref).status, "active", entry.text)

    def test_explicit_once_legacy_line_and_undo_prevents_next_day_rearchive(self):
        tid = "55" * 32
        self._write_topic_job(tid, number=505, status="done", finished_at=NOW - 48 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="现在是否把这批热修推送给同事开发机做一次升级？", answer="推一次",
            topic_key=tid, question_ref="e5" * 8 + "-1", now=NOW - 48 * 3600,
        )
        legacy_id = self.line("主人答：这次先用临时镜像地址吗？→先用临时地址", at=NOW - 4 * DAY)
        project_memory.fix(self.state, PID, legacy_id, "once", origin={"message_id": "om_fix1"}, now=NOW - 4 * DAY)

        tidy = self.tidy()
        run1 = tidy.run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "done")
        self.assertEqual(self.parts()["主人答：这次先用临时镜像地址吗？→先用临时地址"]["valid"], "done")
        self.assertEqual(memory_tidy.view_of(run1)["away"], {"idle": 0, "done": 2, "foreign": 0})

        # Owner clicks 撤销 -> both return to active AND next day's run respects undo instead of re-archiving.
        tidy.decide(self.ctx, run1["id"], "undo", now=NOW + 60)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")
        self.assertEqual(self.parts()["主人答：这次先用临时镜像地址吗？→先用临时地址"]["valid"], "active")
        run2 = tidy.run(self.ctx, CHAT, "2026-12-23", now=NOW + DAY)
        self.assertEqual(memory_tidy.view_of(run2), {})
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")
        self.assertEqual(self.parts()["主人答：这次先用临时镜像地址吗？→先用临时地址"]["valid"], "active")

    def test_undo_persists_in_top_level_kept_beyond_runs_kept_14_days(self):
        tid = "66" * 32
        self._write_topic_job(tid, number=506, status="done", finished_at=NOW - 48 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="本次修复分支 c0ffee12 是否现在合入主干并部署本机？", answer="同意合入并部署",
            topic_key=tid, question_ref="f6" * 8 + "-1", now=NOW - 48 * 3600,
        )
        tidy = self.tidy()
        run1 = tidy.run(self.ctx, CHAT, "2026-12-01", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "done")
        tidy.decide(self.ctx, run1["id"], "undo", now=NOW + 60)
        self.assertIn(dec.ref, memory_tidy.load(self.state)["kept"])

        # Run 16 consecutive days so run1 is completely evicted from runs[-RUNS_KEPT:].
        for offset in range(1, 17):
            with mock.patch("time.time", return_value=NOW + offset * DAY - 3600):
                memory_usage.signal(self.state, [dec.ref], "show")
            slot = f"2026-12-{1 + offset:02d}"
            tidy.run(self.ctx, CHAT, slot, now=NOW + offset * DAY)

        saved = memory_tidy.load(self.state)
        self.assertEqual(len(saved["runs"]), memory_tidy.RUNS_KEPT)
        self.assertNotIn(run1["id"], {run["id"] for run in saved["runs"]})
        self.assertIn(dec.ref, saved["kept"])
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

    def test_a_put_back_line_is_not_taken_again_by_any_rule(self):
        """Restored lines (via web 放回 or digest 撤销) stay active across all tidy rules: idle, foreign, done, batch_done."""
        from covey.app.web import web_memory

        # 1. Idle (30+ days unused) decisions: one restored via web 放回, rest via digest 撤销.
        olds = [
            memstore.add_decision(
                self.state, scope="project", owner_key=PID,
                question=f"第 {n} 个镜像先发预发吗？", answer="先发预发",
                topic_key="ab" * 16, question_ref=f"0123456789abcde{n}-1", now=NOW - 40 * DAY,
            )
            for n in range(3)
        ]
        # 2. Foreign (references another project's memory id) & Done (carried out on another line) legacy entries.
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="回放", goal="回放工具", project_id=OTHER, now=NOW))
        other_id = project_memory.add(self.state, OTHER, "回放口径：每次抽 50 个请求", "decision", "lead", now=NOW - 3 * DAY)[0]["id"]
        legacy_memory.note_answers(
            self.state, PID, {"token": CARD, "topic_id": "ab" * 16},
            [{"index": 1, "item": f"memory-{other_id}",
              "text": f"主人答：回放专项的记忆〔{other_id}〕这条以后怎么算？→长期都照这条做"}],
            now=NOW - 2 * DAY,
        )
        foreign_id = project_memory.answer_id(CARD, 1)
        mine = self.line("网关用 A 方案部署", source="lead", at=NOW - 2 * DAY)
        done_tok = "1122334455667788"
        legacy_memory.note_answers(
            self.state, PID, {"token": done_tok},
            [{"index": 1, "item": "keep", "text": "主人答：网关用 A 方案那条以后怎么算？→长期都照这条做"}],
            now=NOW - DAY,
        )
        project_memory.fix(self.state, PID, mine, "confirm", origin={"message_id": "om_done", "question": done_tok, "item": "keep"}, now=NOW)
        done_id = project_memory.answer_id(done_tok, 1)

        tidy = self.tidy()
        run = tidy.run(self.ctx, CHAT, "2026-12-01", now=NOW)
        self.assertEqual([why for _, why in run["projects"][0]["decided"]], ["idle"] * 3)
        settled_map = {entry: why for entry, _, why in run["projects"][0]["settled"]}
        self.assertEqual((settled_map.get(foreign_id), settled_map.get(done_id)), ("foreign", "done"))

        web_memory.edit_v43(self.state, {"action": "restore", "keys": [olds[0].ref]}, token="w-1", now=NOW + 60)
        tidy.decide(self.ctx, run["id"], "undo", now=NOW + 120)

        for offset in (1, 2, 31):
            tidy.run(self.ctx, CHAT, f"d{offset}", now=NOW + offset * DAY)
            self.assertEqual([memstore.find(self.state, old.ref).status for old in olds], ["active"] * 3, offset)
            for lid in (foreign_id, done_id):
                self.assertEqual(memstore.find(self.state, f"project:{PID}:{lid}").status, "active", (offset, lid))

    def test_a_whole_undo_is_one_line_of_the_log_and_is_not_undone_itself(self):
        from covey.app.web import web_memory

        # Batch of 3 archived decisions undone from digest -> collapsed into 1 restore row without undo_token.
        refs = [
            memstore.add_decision(
                self.state, scope="project", owner_key=PID,
                question=f"第 {n} 个镜像先发预发吗？", answer="先发预发",
                topic_key="ab" * 16, question_ref=f"0123456789abcde{n}-1", now=NOW - 40 * DAY,
            ).ref
            for n in range(3)
        ]
        tidy = self.tidy()
        run = tidy.run(self.ctx, CHAT, "2026-12-01", now=NOW)
        tidy.decide(self.ctx, run["id"], "undo", now=NOW + 60)
        views = {ref: {"key": ref, "status": memstore.find(self.state, ref).status} for ref in refs}
        log = web_memory.log_view(memstore.log_read(self.state, limit=100), views=views)
        restores = [row for row in log if row["action"] == "restore"]
        self.assertEqual([(len(row["refs"]), "undo_token" in row) for row in restores], [(3, False)])
        archives = [row for row in log if row["action"] == "archive"]
        self.assertEqual(["undo_token" in row for row in archives], [False])

        # Single-item digest undo also omits undo_token so it cannot be reversed back into archived.
        single = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="单条旧镜像先发预发吗？", answer="先发预发",
            topic_key="ab" * 16, question_ref="single0000000001-1", now=NOW - 40 * DAY,
        )
        run2 = tidy.run(self.ctx, CHAT, "2026-12-02", now=NOW + DAY)
        tidy.decide(self.ctx, run2["id"], "undo", now=NOW + DAY + 60)
        restores2 = [row for row in web_memory.log_view(memstore.log_read(self.state, limit=100))
                     if row["action"] == "restore" and single.ref in row["refs"]]
        self.assertEqual([(len(row["refs"]), "undo_token" in row) for row in restores2], [(1, False)])

    def test_an_answer_that_turned_the_action_down_or_put_it_off_stays(self):
        tid = "88" * 32
        self._write_topic_job(tid, number=508, status="done", finished_at=NOW - 10 * DAY)
        held = [
            ("服务上线清单已全部入库就绪，是否现在安排启动第一组（4×8=32 卡）试跑上线？", "暂缓占卡，保持 0 组待命（推荐）"),
            ("这批改动是否现在合入并上线？", "先不合，等我看完再说"),
            ("现在是否热升本机并推送给同事？", "先别升，明天再看"),
            ("本批清理脚本是否现在重启一次？", "暂不重启"),
            ("是否现在把这批配置推到 stable？", "暂停推送"),
            ("是否现在升级这台开发机？", "不升，机器先别动"),
            ("要不要现在清掉旧缓存目录？", "别清，我还要看日志"),
            ("现在要不要回退本机版本？", "保持不回退"),
            ("这次是否切到 dev 通道验证？", "维持当前版本"),
        ]
        entries = [
            memstore.add_decision(
                self.state, scope="project", owner_key=PID, question=q, answer=a, topic_key=tid,
                question_ref=f"h{idx:015d}-1", now=NOW - 10 * DAY,
            )
            for idx, (q, a) in enumerate(held)
        ]
        approved = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="本次修复分支 c0ffee99 是否现在合入主干并部署本机？", answer="同意合入并部署",
            topic_key=tid, question_ref="happroved0000001-1", now=NOW - 10 * DAY,
        )
        self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(
            [(entry.text, memstore.find(self.state, entry.ref).status) for entry in entries],
            [(entry.text, "active") for entry in entries],
        )
        self.assertEqual(memstore.find(self.state, approved.ref).status, "done")

    def test_design_guard_scans_answer_and_rejects_open_choice_sizing_and_borderline_decisions(self):
        tid = "77" * 32
        self._write_topic_job(tid, number=507, status="done", finished_at=NOW - 10 * DAY)
        protected_cases = [
            # Answer carries long-term / design / quota requirement even though question sounds operational.
            ("现在是否合入本次修复并部署本机？", "同意合入，而且以后组件库统一按 Base UI 架构推进"),
            ("是否现在重启一次本机服务？", "重启一次，顺手把并发上限和配额都按 8 档定值"),
            # Sizing / model selection decision from cross-project audit.
            ("现在要不要把下一版数据合成先起飞并定好选型和规模？", "先用 32B 选型与 10 万条规模起飞"),
            # Open-choice questions in the final clause are never yes/no batch approvals.
            ("本批卡片和网页补齐上线后，独立只读审查按完成标准换哪家模型？", "换用 Gemini 做独立只读审查"),
            ("请选一下怎么继续：完成重授权还是直接把聊天截图发过来？", "已完成授权"),
            ("你打算怎么继续把私聊内容补进来？", "用新配置试拉"),
            ("本次双仓主干已前进，接下来如何切版推 stable？", "按最新提交切 v0.3.1"),
            ("这次线上升级卡住了，接下来怎么上线？", "等网络恢复后再重跑一次"),
            # Ownership / permanent isolation change.
            ("全端技能隔离已在本机上线，要不要现在把全局技能收进本专项独享？", "立即切为本专项独享并移走全局入口"),
        ]
        entries = [
            memstore.add_decision(
                self.state, scope="project", owner_key=PID, question=q, answer=a,
                topic_key=tid, question_ref=f"g{idx:015d}-1", now=NOW - 10 * DAY,
            )
            for idx, (q, a) in enumerate(protected_cases)
        ]
        run = self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memory_tidy.view_of(run), {})
        for entry in entries:
            self.assertEqual(memstore.find(self.state, entry.ref).status, "active", entry.text)

    def test_topic_activity_read_error_treated_as_live_with_log_and_waiting_workspace_blocks(self):
        tid = "88" * 32
        self._write_topic_job(tid, number=508, status="waiting_workspace", finished_at=NOW - 48 * 3600)
        dec = memstore.add_decision(
            self.state, scope="project", owner_key=PID,
            question="T508 本批修复是否现在合入主干并部署本机？", answer="同意合入并部署",
            topic_key=tid, question_ref="h8" * 8 + "-1", now=NOW - 48 * 3600,
        )
        # 1. waiting_workspace (in statuses.NOT_ENDED) keeps the decision active.
        self.tidy().run(self.ctx, CHAT, "2026-12-20", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")

        # 2. OSError reading topic job records -> treated as live, logs warning, never archives.
        self._write_topic_job(tid, number=508, status="done", finished_at=NOW - 48 * 3600)
        with mock.patch("covey.core.jobs.topic_job_records", side_effect=OSError("network disk timeout")):
            self.tidy().run(self.ctx, CHAT, "2026-12-21", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")
        self.assertTrue(any("memory tidy topic activity unread" in line for line in self.logs), self.logs)

        # 3. OSError looking up referenced topic by T-number -> treated as live, logs warning.
        with mock.patch("covey.core.topics.find_topic_by_number", side_effect=OSError("topics unreadable")):
            self.tidy().run(self.ctx, CHAT, "2026-12-22", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "active")
        self.assertTrue(any("memory tidy topic lookup unread" in line for line in self.logs), self.logs)

        # 4. Once readable again and past grace, archives cleanly and writes one grouped archive log row.
        self.tidy().run(self.ctx, CHAT, "2026-12-23", now=NOW)
        self.assertEqual(memstore.find(self.state, dec.ref).status, "done")
        archive_rows = [row for row in memstore.log_read(self.state)
                        if row.get("action") == "archive" and (row.get("because") or {}).get("source") == "memory_tidy"]
        self.assertEqual(len(archive_rows), 1)
        self.assertEqual(archive_rows[0]["refs"], [dec.ref])


if __name__ == "__main__":
    unittest.main()
