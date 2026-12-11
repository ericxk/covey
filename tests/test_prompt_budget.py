"""Byte ceilings of what every turn of a role carries and of the tool descriptions its Harness loads: the rules of the
butler, a project's lead and a topic, their checkpoint contracts, the Bridge's and the browser's tool descriptions, the
background model's prompts, and the one-off lines the code tells a turn (问题卡退回, the format reminder).

Each ceiling is the size it was when it was set with about 5% of room. A change that needs more raises the ceiling in the
same commit and says why there; one that trims lowers it, so the room does not fill up again unseen. Sizes are UTF-8
bytes (Antigravity counts its tool budget in bytes: backends/agy/home.py ``tool_size``); the web page's 工作空间 shows
the rules in characters (app/memory/rule_layers.py)."""
from __future__ import annotations

import os
import unittest
from unittest import mock

from covey.app.butler import track_judge
from covey.app.memory import memory_learn, memory_weekly
from covey.app.project.project_lead import lead_rules
from covey.app.prompts import butler_rules, constraints
from covey.app.turns import reply_polish
from covey.backends.agy.home import EAGER_BYTES, tool_size
from covey.core import browser_mcp, question_gate
from covey.core.butler_tool_specs import listed
from covey.core.checkpoint import checkpoint_rules
from covey.core.reply_check import format_reminder

# The butler's and a lead's MCP servers as a fully set up machine lists them (tests/test_agy.py measures the same).
BUTLER_ENV = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1", "COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history",
              "COVEY_PROJECT_TIDY": "suggest", "COVEY_SCHEDULES": "1", "COVEY_TOPIC_FIRST": "1"}
LEAD_ENV = {"COVEY_PROJECT_LEAD": "p1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1"}

CEILINGS = {
    # Rules every turn of the role carries.
    "constraints.topic": 4400,
    "constraints.butler": 2400,
    "constraints.lead": 2300,
    "rules.butler": 9000,
    "rules.lead": 9400,
    "checkpoint.topic": 6700,
    "checkpoint.slim": 4600,
    # Tool descriptions a turn's Harness loads (Antigravity's up-front room is EAGER_BYTES).
    "tools.butler": 14100,
    "tools.lead": 14000,
    "tools.browser": 3100,
    # The background model's prompts.
    "assist.memory_learn": 2000,
    "assist.memory_repeat": 2000,
    "assist.memory_check": 2100,
    "assist.reply_polish": 2800,
    "assist.track_judge": 800,
    # Lines the code tells a turn once, when it applies.
    "once.question_bounce": 900,
    "once.format_reminder": 400,
}


def tools_bytes(tools) -> int:
    return sum(tool_size({"description": tool["description"], "inputSchema": tool.get("input_schema", tool.get("inputSchema"))})
               for tool in tools)


def measured() -> dict:
    """The size of each CEILINGS entry now, in a clean environment (no COVEY_ variable of the machine running the test)."""
    clean = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
    size = lambda text: len(text.encode("utf-8"))  # noqa: E731
    with mock.patch.dict(os.environ, clean, clear=True):
        worst = question_gate.Bounce((question_gate.PLAN, question_gate.COST), ("一个写得很长的推荐选项标签",) * 4)
        return {
            "constraints.topic": size(constraints("Claude Code")),
            "constraints.butler": size(constraints("Claude Code", butler=True)),
            "constraints.lead": size(constraints("Claude Code", lead=True)),
            "rules.butler": size(butler_rules()),
            "rules.lead": size(lead_rules(None, noted=True)),
            "checkpoint.topic": size(checkpoint_rules(topic_first=True)),
            "checkpoint.slim": size(checkpoint_rules(steps=False, delivery=False, images=False)),
            "tools.butler": tools_bytes(listed(BUTLER_ENV)),
            "tools.lead": tools_bytes(listed(LEAD_ENV)),
            "tools.browser": tools_bytes(browser_mcp.TOOLS),
            "assist.memory_learn": size(memory_learn.SYSTEM),
            "assist.memory_repeat": size(memory_weekly.REPEAT_SYSTEM),
            "assist.memory_check": size(memory_weekly.CHECK_SYSTEM),
            "assist.reply_polish": size(reply_polish.POLISH_SYSTEM),
            "assist.track_judge": size(track_judge.SYSTEM),
            "once.question_bounce": max(size(worst.prompt(to)) for to in (question_gate.CHECKPOINT, question_gate.LEAD, question_gate.NATIVE)),
            "once.format_reminder": size(format_reminder("说明。" * 2000 + "\n\n| a | b | c | d | e | f |\n|---|---|---|---|---|---|\n")),
        }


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
        self.assertLess(CEILINGS["tools.butler"], EAGER_BYTES)
        self.assertLess(CEILINGS["tools.lead"], EAGER_BYTES)


if __name__ == "__main__":
    unittest.main()
