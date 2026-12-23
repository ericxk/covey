"""Byte ceilings of what every turn of a role carries and of the tool descriptions its Harness loads: the rules of the
butler, a project's lead and a topic, their checkpoint contracts, the Bridge's and the browser's tool descriptions, the
background model's prompts, and the one-off lines the code tells a turn (问题卡退回, the format reminder).

Each ceiling is the size it was when it was set with about 5% of room. A change that needs more raises the ceiling in the
same commit and says why there; one that trims lowers it, so the room does not fill up again unseen. Sizes are UTF-8
bytes (Antigravity counts its tool budget in bytes: backends/agy/home.py ``tool_size``); the web page's 工作空间 shows
the rules in characters (app/memory/rule_layers.py)."""
from __future__ import annotations

import contextlib
import os
import unittest
from unittest import mock

from covey.app.butler import track_judge
from covey.app.memory import memory_learn, memory_weekly
from covey.app.project import corrections
from covey.app.project.project_lead import lead_rules
from covey.app.prompts import RULES_GUIDE, RULES_GUIDE_HEAD, RULES_SEARCH_LEAD, butler_rules, constraints, member_rules
from covey.app.turns import reply_polish
from covey.app.turns.home_turn import DEVICE_RULE, LEAD_DEVICE_RULE, RULES as HOME_RULES
from covey.backends.agy.home import EAGER_BYTES, tool_size
from covey.backends.codex.workspace_reader import ATTACHMENT
from covey.core import browser_mcp, device_tools, question_gate, triage
from covey.core.butler_tool_specs import listed
from covey.core.checkpoint import BUTLER_CHECKPOINT_RULE, LEAD_RULE, checkpoint_rules
from covey.core.reply_check import ReplyShape, format_reminder

# The butler's and a lead's MCP servers as a fully set up machine lists them (tests/test_agy.py measures the same).
BUTLER_ENV = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1", "COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history",
              "COVEY_PROJECT_TIDY": "suggest", "COVEY_SCHEDULES": "1", "COVEY_TOPIC_FIRST": "1"}
LEAD_ENV = {"COVEY_PROJECT_LEAD": "p1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1"}

CEILINGS = {
    # Rules every turn of the role carries.
    "constraints.topic": 4400,
    "constraints.butler": 2400,
    "constraints.lead": 2300,
    "rules.butler": 9000,
    # 9400 until COVEY_PROJECT_TRIAGE was retired (TRIAGE_RULES always included) and dual-mode custody rule added.
    "rules.lead": 10400,
    # 6700 and 4600 until a topic's turn wrote its checkpoint with covey checkpoint: the JSON of each field went to the
    # command's help and its checks (core/checkpoint_cli.py, core/checkpoint_write.py). ``slim`` is now what a 轻量档 turn
    # carries (话题优先 on, no steps or image rule); it measured a mix no turn had (话题优先 off).
    "checkpoint.topic": 5700,
    "checkpoint.slim": 5400,
    # Tool descriptions a turn's Harness loads (Antigravity's up-front room is EAGER_BYTES).
    "tools.butler": 14100,
    "tools.lead": 14000,
    # 3100 until the click, type and press tools said the Bridge itself asks on the page before a change, and the ask tool
    # that such a request is waited on, not asked again on a card (a second ask for the same click).
    "tools.browser": 3300,
    # 1230 until their schemas left additionalProperties to Tools.call, which refuses the same: room for ATTACHMENT below.
    "tools.devices": 1060,
    # What each role's turn really loads at once: a topic the browser's, the butler the Bridge's, a lead the Bridge's, the
    # read-only device tools' (core/tool_limits_map.py DEVICE_TOOLS) and the one that reads its attachments when they are
    # outside its workspace (backends/agy/home.py workspace_server). Antigravity moves what does not fit EAGER_BYTES to
    # load on demand without a word (backends/agy/home.py eager_names), so a lead's is held to it exactly, no room added.
    "tools.lead+devices": EAGER_BYTES,
    # The fixed parts of each role's rules together, as one turn has them (constraints, its own rules, its checkpoint
    # contract, the memory's guide and the home block's command lines): parts that grow one by one add up here.
    "role.topic": 10900,  # 11900 until covey checkpoint, as checkpoint.topic.
    "role.butler": 12900,
    # 12500 until COVEY_PROJECT_TRIAGE was retired and dual-mode custody rule added (matches rules.lead).
    "role.lead": 13400,
    # What a project member topic's rules add (app/prompts.py member_rules, a project name of 12 characters): it reports to
    # the lead, and asks the owner nothing in its words without a question card. 660 until a study, diagnosis or assessment
    # was told to hand its route choices (二档) and open items to the lead rather than ask them on a card: one line.
    "rules.member": 950,
    # The background model's prompts.
    "assist.memory_learn": 2000,
    "assist.memory_repeat": 2000,
    # 2100 until 体检 was told whose each line is (source) and that the owner's outranks any summary of it, and that its why
    # carries no short code: once a week, one call.
    "assist.memory_check": 2400,
    # 1700 until the polish became a one-screen digest: its shape in four lines, its length in the request
    # (app/turns/reply_polish.py build_polish_payload).
    "assist.reply_polish": 1550,
    "assist.track_judge": 800,
    # The owner's corrections (app/project/corrections.py): half of it is what each reason of core/rework.py covers.
    "assist.correction": 2600,
    # Lines the code tells a turn once, when it applies.
    # 900 until a small choice declared other went back to be done as recommended (core/question_gate.py SMALL): its
    # sentence beside the other two, and how a card left with no question is taken away. Only when a card goes back.
    "once.question_bounce": 1150,
    "once.format_reminder": 400,
    # Before a lead's answer in the owner's place, for the topic's model (core/triage.py LEAD_ANSWERED).
    "once.lead_answered": 250,
}


def tools_bytes(tools) -> int:
    return sum(tool_size({"description": tool["description"], "inputSchema": tool.get("input_schema", tool.get("inputSchema"))})
               for tool in tools)


@contextlib.contextmanager
def clean_covey_env():
    """Temporarily strip COVEY_* and LARK_BRIDGE_* variables so prompt sizes do not depend on host settings."""
    clean = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
    with mock.patch.dict(os.environ, clean, clear=True):
        yield


def texts() -> dict[str, str | tuple[str, ...]]:
    """The live text (or tuple of parts) of every non-tool CEILINGS entry, in a clean environment."""
    with clean_covey_env():
        # A card has ASK_MAX questions at most, each either a small choice or one without its cost: every split of them.
        label, most = "一个写得很长的推荐选项标签", 4
        worst = [question_gate.Bounce((question_gate.PLAN, question_gate.SMALL, question_gate.COST), (label,) * (most - n),
                                      (label,) * n) for n in range(1, most)]
        worst += [question_gate.Bounce((question_gate.PLAN, question_gate.COST), (label,) * most),
                  question_gate.Bounce((question_gate.PLAN, question_gate.SMALL), (), (label,) * most)]
        bounce = max(
            (one.prompt(to) for one in worst for to in (question_gate.CHECKPOINT, question_gate.LEAD, question_gate.NATIVE)),
            key=lambda text: len(text.encode("utf-8")),
        )
        return {
            "constraints.topic": constraints("Claude Code"),
            "constraints.butler": constraints("Claude Code", butler=True),
            "constraints.lead": constraints("Claude Code", lead=True),
            "rules.butler": butler_rules(),
            "rules.lead": lead_rules(None, noted=True),
            "checkpoint.topic": checkpoint_rules(topic_first=True),
            "checkpoint.slim": checkpoint_rules(steps=False, images=False, topic_first=True),
            "role.topic": (constraints("Claude Code"), checkpoint_rules(topic_first=True), RULES_GUIDE, HOME_RULES, DEVICE_RULE),
            "role.butler": (constraints("Claude Code", butler=True), butler_rules(), BUTLER_CHECKPOINT_RULE, RULES_GUIDE),
            "role.lead": (constraints("Claude Code", lead=True), lead_rules(None, noted=True), LEAD_RULE, RULES_GUIDE_HEAD,
                          RULES_SEARCH_LEAD, LEAD_DEVICE_RULE),
            "assist.memory_learn": memory_learn.SYSTEM,
            "assist.memory_repeat": memory_weekly.REPEAT_SYSTEM,
            "assist.memory_check": memory_weekly.CHECK_SYSTEM,
            "assist.reply_polish": reply_polish.POLISH_SYSTEM,
            "assist.track_judge": track_judge.SYSTEM,
            "assist.correction": corrections.SYSTEM,
            "once.question_bounce": bounce,
            "once.format_reminder": format_reminder(ReplyShape(6000, 6)),
            "rules.member": member_rules("Covey 产品与体验"),
            "once.lead_answered": triage.LEAD_ANSWERED,
        }


def measured() -> dict:
    """The size of each CEILINGS entry now, in a clean environment (no COVEY_ variable of the machine running the test)."""
    by_text = texts()
    with clean_covey_env():
        lead_tools = tools_bytes((*listed(LEAD_ENV), *device_tools.TOOLS, ATTACHMENT))
        tool_sizes = {
            "tools.butler": tools_bytes(listed(BUTLER_ENV)),
            "tools.lead": tools_bytes(listed(LEAD_ENV)),
            "tools.browser": tools_bytes(browser_mcp.TOOLS),
            "tools.devices": tools_bytes(device_tools.TOOLS),
            "tools.lead+devices": lead_tools,
        }
    out = {}
    for name in CEILINGS:
        if name in tool_sizes:
            out[name] = tool_sizes[name]
        else:
            val = by_text[name]
            out[name] = len(val.encode("utf-8")) if isinstance(val, str) else sum(len(part.encode("utf-8")) for part in val)
    return out


class PromptBudgetTest(unittest.TestCase):
    def test_each_role_and_each_tool_list_stays_under_its_ceiling(self):
        sizes = measured()
        self.assertEqual(set(sizes), set(CEILINGS))
        for name, size in sizes.items():
            with self.subTest(name):
                self.assertLessEqual(size, CEILINGS[name],
                                     f"{name} grew to {size} bytes (ceiling {CEILINGS[name]}): trim it, or raise the ceiling in "
                                     "the same commit and say why")

    def test_the_ceilings_leave_no_more_than_a_tenth_unused(self):
        """A ceiling far above its size lets the text grow again unseen: lower it when a change trims."""
        sizes = measured()
        for name, ceiling in CEILINGS.items():
            with self.subTest(name):
                self.assertGreaterEqual(sizes[name], ceiling * 0.9 if not name.startswith("once.") else 0,
                                        f"{name} is {sizes[name]} bytes, its ceiling {ceiling}: lower the ceiling")

    def test_the_tools_of_a_role_fit_antigravitys_up_front_room_with_the_ceilings(self):
        """By what each role's turn loads together, not tool list by tool list: a lead's Bridge tools were under their
        ceiling while with the device tools it mounts too they stood 42 bytes from EAGER_BYTES, and a ceiling of the two
        apart would have let them pass it."""
        for role in ("tools.browser", "tools.butler", "tools.lead+devices"):
            with self.subTest(role):
                self.assertLessEqual(CEILINGS[role], EAGER_BYTES)
        self.assertLessEqual(measured()["tools.lead+devices"], EAGER_BYTES)

    def test_a_lead_not_woken_by_its_topics_still_fits_the_up_front_room(self):
        """A machine without COVEY_PROJECT_AUTOWAKE=1 gives project_topic_start the longer NOT_WOKEN words: measured with
        AUTOWAKE on alone, a lead's tools stood 11 bytes from EAGER_BYTES and 64 over it without, and Antigravity moved
        a tool to load on demand without a word."""
        with clean_covey_env():
            for autowake in ("1", "0"):
                with self.subTest(autowake=autowake):
                    size = tools_bytes((*listed({**LEAD_ENV, "COVEY_PROJECT_AUTOWAKE": autowake}), *device_tools.TOOLS, ATTACHMENT))
                    self.assertLessEqual(size, EAGER_BYTES - 50, f"a lead's tools with AUTOWAKE={autowake}: {size} bytes")


if __name__ == "__main__":
    unittest.main()
