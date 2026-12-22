"""tests/support/checkout.py: the copy the tests start the checkout's scripts from, that a deploy check's processes open
nothing in the checkout, and that no test starts its scripts from there."""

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

STARTS = {"run", "Popen", "check_output", "check_call", "call"}
INTERPRETERS = {"bash", "sh", "python3"}  # As sys.executable: a list with one of them and a script is a command line.
PATH_CALLS = {"str", "Path", "fspath", "join", "joinpath", "resolve", "absolute", "as_posix"}  # A path in, the path out.

# On a child's PYTHONPATH: each file it opens, as it named it.
OPENS = """\
import os, sys
log = os.open(os.environ["OPENS_LOG"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
def audited(event, arguments):
    if event == "open" and isinstance(arguments[0], str):
        os.write(log, (os.path.abspath(arguments[0]) + "\\n").encode())
sys.addaudithook(audited)
"""


def parts_of(node):
    """The expression's nodes, without what only gives a name or a relative path (``X.name``, ``X.relative_to(REPO)``)."""
    if isinstance(node, ast.Attribute) and node.attr == "name" or (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "relative_to"):
        return
    yield node
    for each in ast.iter_child_nodes(node):
        yield from parts_of(each)


def names_in(node):
    return {each.id if isinstance(each, ast.Name) else each.attr for each in parts_of(node) if isinstance(each, (ast.Name, ast.Attribute))}


def texts_in(node):
    return [each.value for each in parts_of(node) if isinstance(each, ast.Constant) and isinstance(each.value, str)]


def of_the_checkout(node, bound):
    """Whether an expression, or one of a list's, names the checkout's bin/ or scripts/: a path from the checkout with one of
    them, or a name bound to that. ``bound``: name -> True for such a script, False for another path from the checkout."""
    if isinstance(node, (ast.List, ast.Tuple)):
        return any(of_the_checkout(each, bound) for each in node.elts)
    names = names_in(node)
    return any(bound.get(name) for name in names) or not names.isdisjoint(bound) and any(
        text.split("/")[0] in ("bin", "scripts") for text in texts_in(node))


def bound_in(statements, bound):
    """``bound`` with the names these statements, taken in order, bind to a path from the checkout or a list with one."""
    bound = dict(bound)
    for node in statements:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            path = not isinstance(node.value, ast.Call) or names_in(node.value.func) & PATH_CALLS
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if isinstance(target, (ast.Name, ast.Attribute)) and path and not names_in(node.value).isdisjoint(bound):
                    bound[target.id if isinstance(target, ast.Name) else target.attr] = of_the_checkout(node.value, bound)
    return bound


def starts_the_checkouts_scripts(source):
    """Whether a test module starts one: in a call of subprocess, or in a command line it hands to the code under test."""
    def starts(node, bound):
        if isinstance(node, ast.Call):
            return isinstance(node.func, ast.Attribute) and node.func.attr in STARTS and "subprocess" in names_in(node.func) \
                and any(of_the_checkout(each, bound) for each in [*node.args, *(each.value for each in node.keywords if each.arg == "args")])
        return isinstance(node, (ast.List, ast.Tuple)) and ("executable" in names_in(node) or INTERPRETERS & set(texts_in(node))) \
            and of_the_checkout(node, bound)

    def scan(scope, bound):
        """The scope's own statements, then each function in it with the names it sees."""
        own, functions, waiting = [], [], list(ast.iter_child_nodes(scope))
        while waiting:
            node = waiting.pop(0)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                functions.append(node)
            else:
                own.append(node)
                waiting[:0] = ast.iter_child_nodes(node)
        bound = bound_in(own, bound)
        return any(starts(node, bound) for node in own) or any(scan(node, bound) for node in functions)

    return scan(ast.parse(source), {"REPO": False, "__file__": False})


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

    def test_the_stand_in_programs_of_the_tests_are_in_it(self):
        for name in ("tests/support/fake_harness.py", "tests/fixtures/harness/claude_jsonl.py"):
            self.assertEqual((local_checkout() / name).read_bytes(), (REPO / name).read_bytes(), name)

    def test_no_test_starts_the_checkouts_own_scripts(self):
        found = [path.relative_to(TESTS).as_posix() for path in sorted([*TESTS.glob("test_*.py"), *TESTS.glob("support/*.py")])
                 if path != Path(__file__).resolve() and starts_the_checkouts_scripts(path.read_text(encoding="utf-8"))]
        self.assertEqual(found, [], "start bin/ and scripts/ from support.checkout.local_checkout(), not from REPO")

    def test_the_check_above_sees_the_ways_a_test_names_a_script(self):
        for source, seen in (
                ('BIN = REPO / "bin"\nsubprocess.run([python, str(BIN / "covey_bg.py")])\n', True),
                ('subprocess.Popen(["bash", str(REPO / "scripts/upgrade.sh")])\n', True),
                ('subprocess.run(args=[python, str(REPO / "bin/covey_bg.py")])\n', True),
                ('ROOT = Path(__file__).resolve().parent.parent\nBG = ROOT / "bin"\nsubprocess.run([python, str(BG)])\n', True),
                ('BG = Path(__file__).resolve().parents[1] / "bin/covey_bg.py"\nsubprocess.run([python, str(BG)])\n', True),
                ('def test(self):\n    entry = REPO / "bin" / "covey_bg.py"\n    subprocess.run([python, str(entry)])\n', True),
                ('class T:\n    def setUp(self):\n        command = [python, str(REPO / "bin/covey_bg.py")]\n'
                 '        subprocess.run([*command, "list"])\n', True),
                ('server = {"command": sys.executable, "args": ["-B", str(REPO / "bin/covey_mcp_tap.py"), "--", sys.executable]}\n', True),
                ('config = {"command": [sys.executable, "-B", str(REPO / "bin/covey_service.py"), "run"]}\n', True),
                ('subprocess.run([python, str(local_checkout() / "bin" / "covey_bg.py")])\n', False),
                ('BG = REPO / "bin/covey_bg.py"\nsubprocess.run([python, str(local_checkout() / BG.relative_to(REPO))])\n', False),
                ('BIN = REPO / "bin"\nsubprocess.run(["git", "status"], cwd=REPO)\n', False),
                ('text = (REPO / "scripts/upgrade.sh").read_text()\nsubprocess.run(["bash", "-c", text])\n', False),
                ('def one():\n    entry = REPO / "bin/covey_bg.py"\ndef other(entry):\n    subprocess.run([python, entry])\n', False)):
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
