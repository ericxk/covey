"""scripts/deploy_bridge.sh run from an exported copy of the code to deploy, with --repo another checkout (the installer of an
extension repository does so: ``git archive`` of the target core commit, and the main checkout for its git objects). The
pre-checks are the exported copy's; --repo, which may stand at an old commit or hold uncommitted changes, only gives git
objects. --check-only on the fake state directory of tests/support/deploy.py; nothing is deployed."""

import ast
import json
import os
import shutil
import subprocess
import unittest

from covey.service.manager import runtime_environment
from support.deploy import DEPLOY, DeployFixture

GIT = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t",
       "GIT_AUTHOR_EMAIL": "t@localhost", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@localhost"}
OWNER_LINE = "OWNER_ENVS = (OWNER_TOPIC_ENV, OWNER_BG_ENV, OWNER_JOB_ENV)"
# A task's shell: the runner sets these for the processes it starts, the service manifest never keeps them.
TASK_SHELL = {"COVEY_OWNER_TOPIC": "0123abcd", "COVEY_OWNER_JOB": "7"}


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT, capture_output=True, text=True, check=True).stdout.strip()


class DeployToolingTests(DeployFixture):
    """``self.tooling``: the target commit exported without .git; ``self.stale``: the --repo checkout, a clone that has the
    commit but whose working tree a test makes old or broken."""

    def setUp(self):
        super().setUp()
        self.tooling, self.stale = self.root / "tooling", self.root / "stale"
        self.tooling.mkdir()
        packed = subprocess.run(["git", "archive", "HEAD", "covey", "bin", "scripts"], cwd=self.repo, capture_output=True,
                                check=True).stdout
        subprocess.run(["tar", "-x", "-C", str(self.tooling)], input=packed, check=True)
        git(self.root, "clone", "-q", "--shared", str(self.repo), str(self.stale))

    def edit(self, root, name, old, new):
        path = root / name
        text = path.read_text()
        self.assertEqual(text.count(old), 1, (name, old))
        path.write_text(text.replace(old, new))

    def check(self, *args, env=None):
        child = subprocess.run(["bash", str(self.tooling / "scripts" / DEPLOY.name), "--check-only", "--workdir",
                                str(self.workdir), "--profile", "bot", "--repo", str(self.stale), *args, "--", "--sandbox",
                                "danger-full-access"], env=env or self.env, capture_output=True, text=True, timeout=120)
        lines = child.stdout.splitlines()
        self.assertEqual(len(lines), 1, child.stdout + child.stderr)
        return child.returncode, json.loads(lines[0])

    def test_a_checkout_that_does_not_know_a_task_s_own_variables_does_not_report_them_as_extra(self):
        # The main checkout stood at a commit before the owner variables: its runtime_environment() counted them as
        # settings of the service, and every deploy started from a task stopped at env_extra.
        self.edit(self.stale, "covey/core/task_processes.py", OWNER_LINE, "OWNER_ENVS = ()")
        code, out = self.check(env={**self.env, **TASK_SHELL})
        self.assertEqual(out["pre"]["env_extra"], [], out)
        self.assertEqual((code, out["ok"], out["commit"]), (0, True, self.head), out)
        # A setting the manifest does not have still stops it.
        code, out = self.check(env={**self.env, **TASK_SHELL, "COVEY_CARD_TRANSPORT": "cardkit"})
        self.assertEqual((code, out["pre"]["env_extra"]), (1, ["LARK_BRIDGE_CARD_TRANSPORT"]), out)

    def test_no_code_of_the_checkout_runs(self):
        # Every Python file the pre-checks could start or import there leaves a mark and fails.
        mark = self.root / "ran"
        trap = f"open({str(mark)!r}, 'a').write(__file__ + '\\n')\nraise SystemExit('the checkout ran')\n"
        for path in [self.stale / "covey" / "__init__.py", *(self.stale / "bin").glob("*.py"), *(self.stale / "scripts").glob("*.py")]:
            path.write_text(trap)
        code, out = self.check()
        self.assertFalse(mark.exists(), mark.read_text() if mark.exists() else "")
        self.assertEqual((code, out["ok"]), (0, True), out)
        self.assertEqual({key: value for key, value in out["pre"].items() if value},
                         {"env_names": len(runtime_environment(self.env))})

    def test_dropped_configuration_and_permission_variables_are_what_the_deployed_code_says(self):
        from covey.core.dropped_config import RETIRED_OPTIONS
        from covey.core.roster import NAMES
        option, (harness, _what, _instead) = next((o, v) for o, v in RETIRED_OPTIONS.items() if v[0] != NAMES[0])
        (self.data / "harnesses.json").write_text(json.dumps({"harnesses": {harness: {"args": [option, "/x.json"]}}}))
        release = self.data / "releases" / "livefake"
        (release / "covey" / "core").mkdir(parents=True)
        for name in ("covey/__init__.py", "covey/core/__init__.py"):
            (release / name).write_text("")
        silent = "def read_config(path):\n    return {}\n\ndef dropped(*args):\n    return []\n"
        (release / "covey" / "core" / "dropped_config.py").write_text(silent)
        # The checkout is as old as the live release: neither lists the option, nor the permission variable.
        (self.stale / "covey" / "core" / "dropped_config.py").write_text(silent)
        (self.stale / "covey" / "core" / "ignored_env.py").write_text("def loosened(environ):\n    return []\n")
        loose = {"LARK_BRIDGE_CODEX_SANDBOX": "workspace-write"}
        (self.services / "services" / "a.json").write_text(json.dumps({
            "state_dir": str(self.state.resolve()), "environment": {**runtime_environment(self.env), **loose},
            "command": [shutil.which("python3", path=self.env["PATH"]), "-B", str(release / "bin" / "covey_bridge.py"),
                        *self.args]}))
        code, out = self.check("--allow-rollback", env={**self.env, **loose})
        self.assertEqual((code, len(out["pre"]["permission_env"])), (1, 1), out)
        dropped = out["pre"]["dropped_config"]
        self.assertEqual([word for word in (option, *loose) if any(word in line for line in dropped)], [option, *loose], out)
        self.assertEqual(out["error"], "pre-checks failed: ['permission_env', 'dropped_config']")

    def test_the_compatibility_report_is_the_deployed_code_s_and_asks_git_in_the_checkout(self):
        # The exported copy has no .git: without --repo the report could not place a live task's release by its commit.
        said = self.root / "argv.json"
        (self.tooling / "scripts" / "compat_report.py").write_text(
            f"import json, sys\njson.dump(sys.argv[1:], open({str(said)!r}, 'w'))\n"
            "print(json.dumps([{'check': 'from-tooling', 'count': 2, 'deprecated': True, 'detail': 'x'}]))\n")
        code, out = self.check()
        self.assertEqual((code, out["pre"]["deprecated_in_use"]), (0, ["from-tooling 2：x"]), out)
        argv = json.loads(said.read_text())
        self.assertEqual(argv[argv.index("--repo") + 1], str(self.stale))

    def test_the_checkout_still_gives_the_commit_and_the_history_a_rollback_is_judged_by(self):
        old = self.head
        (self.stale / "NEWS.md").write_text("newer\n")
        git(self.stale, "add", "NEWS.md")
        git(self.stale, "commit", "-q", "-m", "newer")
        newer = git(self.stale, "rev-parse", "HEAD")
        # Back to the old commit from its own exported code, while the checkout stands at the newer one.
        (self.services / "services" / "a.json").write_text(json.dumps({
            "state_dir": str(self.state.resolve()), "environment": runtime_environment(self.env),
            "command": [shutil.which("python3", path=self.env["PATH"]), "-B",
                        str(self.data / "releases" / newer / "bin" / "covey_bridge.py"), *self.args]}))
        env = {**self.env, **TASK_SHELL}
        code, out = self.check("--commit", old, env=env)
        self.assertEqual((code, out["error"]), (1, "pre-checks failed: ['rollback']"), out)
        self.assertEqual(out["pre"]["rollback"], [f"core: {old[:8]} does not contain the live {newer[:8]} (an older or another line)"])
        code, out = self.check("--commit", old, "--allow-rollback", env=env)
        self.assertEqual((code, out["ok"], out["commit"]), (0, True, old), out)
        code, out = self.check(env=env)  # The checkout's HEAD, which the exported copy (no git) cannot name.
        self.assertEqual((code, out["commit"], out["pre"]["rollback"]), (0, newer, []), out)


class DeployRepoUseTests(unittest.TestCase):
    """A gate on the script's text: a child process whose directory is the --repo checkout is git, never the code in it."""

    def test_only_git_runs_in_the_checkout(self):
        text = DEPLOY.read_text()
        tree = ast.parse(text[text.index("<<'PY'\n") + len("<<'PY'\n"):text.rindex("\nPY\n")])
        runners, seen = {"sh", "json_of", "status", "run"}, 0
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            passed = [*node.args, *(keyword.value for keyword in node.keywords)]
            if name not in runners or not any(isinstance(value, ast.Name) and value.id in ("repo", "repo_dir") for value in passed):
                continue
            seen += 1
            command = node.args[0]
            head = command.elts[0] if isinstance(command, ast.List) else command.values[0] if isinstance(command, ast.JoinedStr) else None
            said = head.value if isinstance(head, ast.Constant) else ""
            self.assertEqual(str(said).split(" ")[0], "git", f"line {node.lineno}: {ast.unparse(node)[:160]}")
        self.assertGreaterEqual(seen, 4)  # rev-parse, two shows and the archive: the walk still finds them.


if __name__ == "__main__":
    unittest.main()
