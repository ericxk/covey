"""The skills the repository ships (skills/<name>/: SKILL.md and agents/openai.yaml) and that scripts/install_skills.sh syncs."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from support.checkout import local_checkout

REPO = Path(__file__).resolve().parents[1]
SKILLS = sorted(path for path in (REPO / "skills").iterdir() if path.is_dir())
# Every part of the butler's and a lead's turn switched on (tests/test_prompt_budget.py measures the same sets).
BUTLER_ON = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1", "COVEY_KNOWLEDGE": "1", "COVEY_HISTORY_CMD": "/absolute/history",
             "COVEY_PROJECT_TIDY": "suggest", "COVEY_SCHEDULES": "1", "COVEY_TOPIC_FIRST": "1"}
LEAD_ON = {"COVEY_PROJECT_LEAD": "p1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1"}


def front_matter(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    return dict(line.split(": ", 1) for line in match.group(1).splitlines()) if match else {}


class ShapeTest(unittest.TestCase):
    def test_each_skill_has_its_name_a_description_and_an_interface(self):
        self.assertIn("change-walkthrough", [path.name for path in SKILLS])
        for folder in SKILLS:
            with self.subTest(skill=folder.name):
                head = front_matter(folder / "SKILL.md")
                self.assertEqual(head.get("name"), folder.name)
                self.assertGreater(len(head.get("description", "")), 80)
                interface = (folder / "agents" / "openai.yaml").read_text(encoding="utf-8")
                self.assertIn(f"${folder.name}", interface)

    def test_the_walkthrough_names_its_four_parts_and_where_it_writes_and_lists_the_files(self):
        text = (REPO / "skills" / "change-walkthrough" / "SKILL.md").read_text(encoding="utf-8")
        for words in ("改了什么、为什么改", "关键流程", "怎么验证", "从哪里接上", "artifacts", "绝对路径", "输出", "单文件静态页"):
            self.assertIn(words, text)

    def test_each_description_is_one_short_line_since_every_session_carries_it(self):
        """Codex and Claude Code list every installed skill's description in each session and read the rest only when it is
        used: the body is where the length goes. deep-refactor is the lightest, it is for large changes only."""
        for folder in SKILLS:
            with self.subTest(skill=folder.name):
                self.assertLessEqual(len(front_matter(folder / "SKILL.md")["description"]), 600)
        self.assertLessEqual(len(front_matter(REPO / "skills" / "deep-refactor" / "SKILL.md")["description"]), 360)

    def test_deep_refactor_names_its_five_steps_and_that_small_fixes_do_not_need_it(self):
        text = (REPO / "skills" / "deep-refactor" / "SKILL.md").read_text(encoding="utf-8")
        for words in ("从头到尾看一遍", "基准", "改动范围", "硬验证", "回归测试", "没看过过程", "只读", "小修", "artifacts", "AGENTS.md"):
            self.assertIn(words, text)
        self.assertIn("Not for small fixes", front_matter(REPO / "skills" / "deep-refactor" / "SKILL.md")["description"])

    def test_no_role_carries_a_skill_in_its_rules_every_turn(self):
        """A skill is read when a turn needs it: nothing a butler, a lead or a topic carries each turn names one, with every
        part of each role switched on (rules, checkpoint contracts, the home block, resumed-turn reminders, tool lists)."""
        from covey.app.project.project_lead import lead_rules
        from covey.app.prompts import butler_rules, constraints, resume_reminders
        from covey.app.turns.home_turn import DEVICE_RULE, LEAD_DEVICE_RULE, RULES as HOME_RULES
        from covey.core.butler_tool_specs import listed
        from covey.core.checkpoint import BUTLER_CHECKPOINT_RULE, LEAD_RULE, checkpoint_rules
        clean = {name: value for name, value in os.environ.items() if not name.startswith(("COVEY_", "LARK_BRIDGE_"))}
        with mock.patch.dict(os.environ, {**clean, **BUTLER_ON, **LEAD_ON}, clear=True):
            rules = (constraints("Claude Code"), constraints("Claude Code", butler=True), constraints("Claude Code", lead=True),
                     butler_rules(), lead_rules(None, noted=True), lead_rules(None, noted=False), BUTLER_CHECKPOINT_RULE,
                     LEAD_RULE, checkpoint_rules(), checkpoint_rules(topic_first=True), HOME_RULES, DEVICE_RULE, LEAD_DEVICE_RULE,
                     resume_reminders(), resume_reminders(lead=True), resume_reminders(butler=True),
                     json.dumps([listed(BUTLER_ON), listed(LEAD_ON)], ensure_ascii=False))
        for folder in SKILLS:
            with self.subTest(skill=folder.name):
                self.assertFalse([text for text in rules if folder.name in text])

    def test_the_docs_where_skills_are_synced_name_every_skill(self):
        for doc in ("docs/deploy.md", "docs/install.md"):
            text = (REPO / doc).read_text(encoding="utf-8")
            for folder in SKILLS:
                self.assertIn(folder.name, text, f"{doc} does not name {folder.name}")


class InstallTest(unittest.TestCase):
    def test_the_install_script_copies_every_skill_to_both_homes(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "CODEX_HOME": f"{tmp}/codex", "CLAUDE_HOME": f"{tmp}/claude"}
            done = subprocess.run(["bash", str(local_checkout() / "scripts" / "install_skills.sh")], env=env, capture_output=True,
                                  text=True, timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual(done.returncode, 0, done.stderr)
            for home in ("codex", "claude"):
                for folder in SKILLS:
                    self.assertTrue((Path(tmp) / home / "skills" / folder.name / "SKILL.md").is_file(), (home, folder.name))


if __name__ == "__main__":
    unittest.main()
