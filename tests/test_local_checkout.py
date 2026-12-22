"""tests/support/checkout.py: the copy the tests start the checkout's scripts from, that a deploy check's processes open
nothing in the checkout, and that no other test module starts to run its scripts from there."""

import ast
import importlib.util
import json
import os
import subprocess
import unittest
from pathlib import Path

from covey.service.manager import runtime_environment
from support import REPO, TESTS
from support.checkout import NAME, local_checkout
from support.deploy import DeployFixture

# Modules that still start bin/ or scripts/ of the checkout as a process: a slow network disk can put such a child over its
# limit. Only ever fewer: a module moved to local_checkout() leaves the list, a new one does not join it.
FROM_THE_CHECKOUT = {
    "test_browser_live.py", "test_butler_tools.py", "test_checkpoint_cli.py", "test_device_shim.py",
    "test_inbound_ledger.py", "test_look.py", "test_mcp_tap.py", "test_nodes.py", "test_skills.py",
    "test_state_host.py", "test_state_importer.py",
}
STARTS = {"run", "Popen", "check_output", "check_call", "call"}

# On a child's PYTHONPATH: each file it opens, as it named it.
OPENS = """\
import os, sys
log = os.open(os.environ["OPENS_LOG"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
def audited(event, arguments):
    if event == "open" and isinstance(arguments[0], str):
        os.write(log, (os.path.abspath(arguments[0]) + "\\n").encode())
sys.addaudithook(audited)
"""


def names_in(node):
    return {each.id for each in ast.walk(node) if isinstance(each, ast.Name)}


def of_the_checkout(node, bound):
    """Whether an expression names the checkout's bin/ or scripts/: REPO with one of them, or a name bound to that."""
    texts = [each.value for each in ast.walk(node) if isinstance(each, ast.Constant) and isinstance(each.value, str)]
    return bool(names_in(node) & bound) or "REPO" in names_in(node) and any(
        text.split("/")[0] in ("bin", "scripts") for text in texts)


def starts_the_checkouts_scripts(source):
    tree, bound = ast.parse(source), set()
    for node in tree.body:
        if isinstance(node, ast.Assign) and of_the_checkout(node.value, bound):
            bound |= {target.id for target in node.targets if isinstance(target, ast.Name)}
    return any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in STARTS
               and "subprocess" in names_in(node.func) and any(of_the_checkout(each, bound) for each in node.args)
               for node in ast.walk(tree))


class LocalCheckoutTests(unittest.TestCase):
    def test_it_is_the_working_trees_code_in_a_repository_of_its_own(self):
        copy = local_checkout()
        self.assertIs(local_checkout(), copy)  # Once per process.
        self.assertFalse(copy.is_relative_to(REPO))
        for name in ("bin/covey_bridge.py", "scripts/deploy_bridge.sh", "covey/service/manager.py", "pyproject.toml"):
            self.assertEqual((copy / name).read_bytes(), (REPO / name).read_bytes(), name)
        git = lambda *args: subprocess.run(["git", *args], cwd=copy, capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual((git("status", "--porcelain"), git("rev-list", "--count", "HEAD")), ("", "1"))
        self.assertEqual(Path(git("rev-parse", "--show-toplevel")).resolve(), copy.resolve())

    def test_the_test_map_takes_what_ran_in_it_for_the_checkouts(self):
        spec = importlib.util.spec_from_file_location("test_map_of_the_copy", REPO / "scripts" / "test_map.py")
        test_map = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(test_map)
        self.assertEqual(test_map.LOCAL_COPY, NAME)
        self.assertEqual(test_map.repo_path(str(local_checkout() / "covey" / "core" / "env.py")), "covey/core/env.py")
        self.assertEqual(test_map.repo_path(str(REPO / "covey" / "core" / "env.py")), "covey/core/env.py")
        self.assertIsNone(test_map.repo_path(str(local_checkout().parent / "other.py")))

    def test_no_new_test_module_starts_the_checkouts_own_scripts(self):
        found = {path.name for path in TESTS.glob("test_*.py") if starts_the_checkouts_scripts(path.read_text(encoding="utf-8"))}
        self.assertEqual(sorted(found - FROM_THE_CHECKOUT), [],
                         "start bin/ and scripts/ from support.checkout.local_checkout(), not from REPO")
        self.assertEqual(sorted(FROM_THE_CHECKOUT - found), [], "moved already: take them off FROM_THE_CHECKOUT")

    def test_the_check_above_sees_a_name_bound_to_the_checkouts_bin(self):
        for source, seen in (('BIN = REPO / "bin"\nsubprocess.run([python, str(BIN / "covey_bg.py")])\n', True),
                             ('subprocess.Popen(["bash", str(REPO / "scripts/upgrade.sh")])\n', True),
                             ('subprocess.run([python, str(local_checkout() / "bin" / "covey_bg.py")])\n', False),
                             ('BIN = REPO / "bin"\nsubprocess.run(["git", "status"], cwd=REPO)\n', False)):
            self.assertEqual(starts_the_checkouts_scripts(source), seen, source)


class NothingFromTheCheckoutTests(DeployFixture):
    def test_the_processes_of_a_deploy_check_open_nothing_in_the_checkout(self):
        hooks, log = self.root / "hooks", self.root / "opens.log"
        hooks.mkdir()
        (hooks / "sitecustomize.py").write_text(OPENS)
        env = {**self.env, "PYTHONPATH": str(hooks), "OPENS_LOG": str(log)}
        self.manifest(runtime_environment(env), self.args)
        code, out = self.deploy("--check-only", "--workdir", str(self.workdir), "--profile", "bot", "--",
                                "--sandbox", "danger-full-access", env=env)
        self.assertEqual(code, 0, json.dumps(out, ensure_ascii=False))
        opened = log.read_text().splitlines()
        self.assertTrue([path for path in opened if f"{os.sep}{NAME}{os.sep}" in path], "the hook recorded nothing")
        self.assertEqual([path for path in opened if Path(path).is_relative_to(REPO)], [])


if __name__ == "__main__":
    unittest.main()
