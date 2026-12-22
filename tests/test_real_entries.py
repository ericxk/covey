"""The entries that broke in use while their tests passed, each driven as it is used: a click on the page, a message in
Feishu or a ``covey`` command, through the Bridge, its task runner and back. Every one of them had a test when it broke, and
that test replaced the function that was wrong.

Nothing of this repository is replaced here, and ``test_structure.py`` ``RealEntryTest`` keeps it so. What is replaced is
outside it, for the same reasons in every test (support/real_bridge.py says how):

- ``lark-cli``: the calls would reach a real Feishu. The program in its place writes each one down.
- the model CLIs: they would ask a real model, and a model does not do the same thing twice. The programs in their place
  speak each one's protocol and run the ``covey`` commands a test gives them.
- the page's site: it is a deployed service. An HTTP server on the loopback address hands out the clicks and keeps the pushes.

Each test names the ones it uses. Where a deployment waits for minutes, the round is told the time it looks at (``now``), or
the clock of this process is moved ahead (``clock_ahead``).
"""
from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from support.processes import leftover_check
from support.real_bridge import CHAT, GROUP, RealBridge

setUpModule, tearDownModule = leftover_check(timeout=5)

FINE = {"text": "好的"}  # What a turn no other rule names answers.


def clock_ahead(seconds):
    """This process's clock ``seconds`` ahead, the machine's and not Covey's: what waits that long is due."""
    real = time.time
    return mock.patch("time.time", lambda: real() + seconds)


class PageEntryTest(unittest.TestCase):
    """What the owner does on the page. Each click goes through the page's inbox and its outcome comes back to the page."""

    def bridge(self, *models, harnesses=("claude",), rules=(FINE,)):
        bridge = RealBridge(self, harnesses=harnesses)
        bridge.rules(*rules)
        bridge.menu(*models)
        bridge.say("在吗", "om_hello")  # The page works on the owner's private chat, known from his first message.
        # Over before the test goes on: a turn's prompt lists the other topics, and a rule may be found in there.
        hello = bridge.wait(lambda: bridge.jobs(message_id="om_hello", status="done"), "the first message to be answered")[0]
        bridge.settled(hello["topic_id"])
        return bridge

    def done(self, bridge, *args, **payload):
        said = bridge.click(*args, **payload)
        self.assertEqual(said["state"], "done", said)

    @staticmethod
    def ask(question):
        """The command with which a turn asks the owner ``question``."""
        return ["covey", "checkpoint", "ask", json.dumps({"questions": [question]}, ensure_ascii=False)]

    def launched(self, bridge, text, ends="done", **payload):
        """A new topic whose first turn is ``text``, once that turn is ``ends``; its key."""
        self.done(bridge, "launch", model="claude:model-a", effort="high", text=text, **payload)
        message = f"web-op-{bridge.clicks:04d}"
        job = bridge.wait(lambda: next(iter(bridge.jobs(message_id=message, status=ends)), None), f"the turn of {text}")
        return job["topic_id"]

    def test_stopping_a_turn_to_switch_leaves_the_topic_with_its_lead(self):
        """「停止本轮并换配置」 on a topic its project's lead looks after. The stop goes to the task runner as a card click, and
        that click took the topic away from the lead (2026-12-22). Replaced: lark-cli, claude, the site."""
        from covey.core import desk_state

        bridge = self.bridge("claude:model-a", "claude:model-b", rules=({"match": "一直做", "hang": True}, FINE))
        topic = self.launched(bridge, "一直做这件事", ends="running")
        bridge.wait(lambda: bridge.turns("一直做"), "the model to be at it")
        self.done(bridge, "group_create", name="长跑", topic_keys=[topic])
        self.done(bridge, "group_upgrade", "", bridge.topic(topic)["project"]["id"], delegate_members=True)
        self.assertEqual(desk_state.effective_custody(bridge.state, topic), desk_state.CUSTODY_DELEGATED)

        self.done(bridge, "switch", topic, model="claude:model-b", effort="high", force=True)

        bridge.wait(lambda: bridge.jobs(topic_id=topic, status="cancelled"), "the turn to be stopped")
        bridge.wait(lambda: bridge.topic(topic)["model"] == "model-b", "the topic to be on the model he chose")
        self.assertEqual(desk_state.effective_custody(bridge.state, topic), desk_state.CUSTODY_DELEGATED)

    def test_a_lead_opened_again_on_another_engine_keeps_its_topic(self):
        """A group's lead taken off and opened again on another model tool. The switch was given the Bridge's own state in
        place of the topic's, and the click failed on a file that is not there (2026-12-19).
        Replaced: lark-cli, claude, agy, the site."""
        from covey.core import projects

        bridge = self.bridge("claude:model-a", "agy:gemini-3.8-pro", harnesses=("claude", "agy"))
        self.done(bridge, "group_create", name="重开")
        project = projects.containers(bridge.state, CHAT)[0]["id"]
        self.done(bridge, "group_upgrade", "", project, goal="把清单理一遍",
                  lead={"harness": "claude", "model": "model-a", "effort": "high"})
        lead = projects.read_record(bridge.state, project)["lead_topic_id"]
        bridge.app.project_loop.tick()  # The look at the projects a deployment takes every few seconds: it wakes the lead.
        bridge.wait(lambda: bridge.jobs(topic_id=lead, status="done"), "the lead's first turn")
        bridge.settled(lead)
        self.done(bridge, "group_downgrade", "", project)

        self.done(bridge, "group_upgrade", "", project, lead={"harness": "agy", "model": "gemini-3.8-pro", "effort": "high"})

        self.assertEqual((bridge.topic(lead)["harness_id"], bridge.topic(lead)["model"]), ("agy", "gemini-3.8-pro"))
        self.assertEqual(projects.read_record(bridge.state, project)["lead_topic_id"], lead)

    def test_a_recap_feishu_refused_goes_out_at_the_next_look(self):
        """The recap of what was answered while the owner was away, refused by Feishu once. The next try, 30 s later, was
        taken for a repeat of the first and dropped, and the recap was written down as sent (2026-12-13).
        Replaced: lark-cli, claude, the site, this process's ``time.time`` (``clock_ahead``) while the owner is away."""
        name = {"id": "name", "header": "文件名", "question": "导出的文件叫什么名字？", "kind": "other", "night_auto": True,
                "options": [{"label": "report（推荐）", "description": "不选它会和旧文件对不上名字"},
                            {"label": "export", "description": "和旧文件不同名"}]}
        bridge = self.bridge("claude:model-a", rules=(
            {"match": "report（推荐）", **FINE},  # The turn that has the answer: the request is in its prompt too.
            {"match": "导出一份", "text": "做到这里，等你定", "run": [self.ask(name)]}, FINE))
        self.done(bridge, "settings", what="row", kind="bridge_main_quiet_hours", option="off")  # At night the recap waits for morning.
        self.done(bridge, "settings", what="autonomy", op="scope", default_mode="all_except")
        self.done(bridge, "settings", what="autonomy", op="temp_start", span=60, level="standard", wait_minutes=5)
        recap, away = bridge.app.autonomy_recap, bridge.app.night_auto_advance
        recap.tick(bridge.ctx)  # The round sees the time away begin, and below it end.
        topic = self.launched(bridge, "导出一份", ends="waiting_user")
        bridge.settled(topic)
        with clock_ahead(6 * 60):  # The card has waited its five minutes.
            self.assertEqual(len(away.tick(bridge.ctx)), 1)
            bridge.wait(lambda: bridge.questions(topic_id=topic, status="answered"), "the answer given for the owner")
            self.done(bridge, "settings", what="autonomy", op="temp_end")
            # The card, and the same words as Markdown, which a refused card is sent as at once.
            bridge.refuse("+messages-", "托管小结", times=2, type="validation", message="bad request")

            now, sent = time.time(), []
            for after in (0, 31, 62):
                recap.tick(bridge.ctx, now=now + after)
                sent.append([call["answer"].get("ok", True) for call in bridge.lark("+messages-", "托管小结")])

        self.assertEqual(sent, [[False, False], [False, False, True], [False, False, True]])

    def test_the_command_that_empties_a_question_card_takes_it_away(self):
        """``covey checkpoint set`` with no questions left, after the owner answered in his own words. The command refused the
        empty list, so the card stayed and the topic went on waiting (2026-12-18). Replaced: lark-cli, claude, the site."""
        bridge = self.bridge("claude:model-a", rules=(
            {"match": "两半都做", "text": "两半都做完了",
             "run": [["covey", "checkpoint", "set", '{"questions": [], "requires_user": false}']]},
            {"match": "分两半做", "text": "做到这里，等你定", "run": [self.ask({
                "id": "route", "header": "先后", "question": "先做哪一半？", "kind": "decision",
                "options": [{"label": "前一半（推荐）", "description": "不选它要多等一天"},
                            {"label": "后一半", "description": "晚一天看到结果"}]})]}, FINE))
        topic = self.launched(bridge, "分两半做", ends="waiting_user")
        bridge.settled(topic)
        self.assertEqual(len(bridge.questions(topic_id=topic, status="pending")), 1)

        self.done(bridge, "say", topic, text="两半都做，不用问")

        turn = bridge.wait(lambda: bridge.turns("两半都做"), "the turn that has his words")[0]
        self.assertEqual([(ran["code"], ran["err"]) for ran in turn["ran"]], [(0, "")])
        bridge.wait(lambda: bridge.jobs(topic_id=topic, status="done"), "that turn to end")
        self.assertEqual(bridge.questions(topic_id=topic, status="pending"), [])

    def test_a_discarded_branch_leaves_the_page(self):
        """A branch whose conclusion went back to its topic, then discarded. Taking it off the page called a function that does
        not exist, so every one of them stayed there (2026-12-20). Replaced: lark-cli, claude, the site."""
        bridge = self.bridge("claude:model-a")
        origin = self.launched(bridge, "写一份方案")
        branch = self.launched(bridge, "换个写法试试", from_topic=origin)
        bridge.settled(branch)
        self.done(bridge, "branch_merge", branch, text="结论：换个写法更短", mode="next_turn")

        self.done(bridge, "branch_discard", branch, reason="并回去了")

        bridge.wait(lambda: branch in bridge.site.deleted(), "the page to be told that the branch is gone")
        self.assertNotIn(origin, bridge.site.deleted())
        self.done(bridge, "say", origin, text="接着写")
        self.assertIn("换个写法更短", bridge.wait(lambda: bridge.turns("接着写"), "the topic's next turn")[0]["prompt"])


class QuietTurnTest(unittest.TestCase):
    """A message in a group that the model chose not to answer: ``no_reply`` on its checkpoint and no text. Every model tool
    ends such a turn as a failure without output, and the group was told that the turn had failed (2026-12-19, and again
    after a repair of the same day). One test for each, as each has its own way of saying that there is no text.
    Replaced: lark-cli, that model tool, the site (the page's, and the gateway that dsh reads its model from)."""

    def quiet(self, harness, *models):
        bridge = RealBridge(self, harnesses=(harness,))
        bridge.rules({"match": "只是同步", "text": "", "run": [
            ["covey", "checkpoint", "set", '{"no_reply": true, "phase": "没有要回的"}']]}, FINE)
        bridge.menu(*models)

        bridge.say("只是同步一下进度", "om_group01", chat=GROUP)

        turn = bridge.wait(lambda: bridge.turns("只是同步"), "the turn")[0]
        self.assertEqual((turn["cli"], [(ran["code"], ran["err"]) for ran in turn["ran"]]), (harness, [(0, "")]))
        job = bridge.wait(lambda: next((job for job in bridge.jobs() if job["status"] not in ("queued", "running")), None),
                          "the turn to end")
        self.assertEqual((job["status"], job.get("quiet_skip"), job.get("quiet_skip_reason")), ("done", True, "checkpoint_no_reply"))
        bridge.wait(lambda: not self.left_in_the_group(bridge), "the group to have nothing of that turn")

    def left_in_the_group(self, bridge):
        """The messages sent there and not taken back: the turn's card goes out at once and is recalled at its quiet end."""
        sent = {call["answer"]["data"]["message_id"] for call in bridge.lark("+messages-", ok=True)}
        return {message for message in sent if not bridge.lark("messages", "delete", message, ok=True)}

    def test_a_quiet_turn_on_claude(self):
        self.quiet("claude", "claude:model-a")

    def test_a_quiet_turn_on_codex(self):
        self.quiet("codex", "codex:gpt-a")

    def test_a_quiet_turn_on_dsh(self):
        self.quiet("dsh", "dsh:gateway-a")

    def test_a_quiet_turn_on_agy(self):
        self.quiet("agy", "agy:gemini-3.8-pro")

    def test_a_quiet_turn_on_an_acp_agent(self):
        self.quiet("acp", "acp:fake/m-a")


if __name__ == "__main__":
    unittest.main()
