"""送审前检查: scripts/land.py ``check`` on tests/test_land.py's throwaway repositories, and what the Bridge reads of its
records (covey/core/land_checks.py)."""

import contextlib
import importlib.util
import io
import json
from types import SimpleNamespace
import unittest
from unittest import mock

from test_land import LandCase, land, run  # First: it puts the repository on sys.path.
from support import REPO
from covey.core import land_checks

GATE_TEST = "import unittest\n\n\nclass G(unittest.TestCase):\n"  # A stand-in for a module of land.py's GATE.
WEB_TEST = "import test from 'node:test';\nimport assert from 'node:assert/strict';\nimport fs from 'node:fs';\n"


def fails(*names):
    return GATE_TEST + "".join(f"    def test_{name}(self):\n        self.fail('no')\n\n" for name in names)


class CheckCase(LandCase):
    def check(self, where):
        """``land.py check`` in ``where`` -> (its exit code, what it printed)."""
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = land.check(cwd=where)
        return code, out.getvalue()

    def head(self, where):
        return run("rev-parse", "HEAD", cwd=where).strip()

    def record(self, where):
        return land.read(land.home(self.clone) / "checks" / f"{self.head(where)}.json")

    def main_with(self, message="main moves", **files):
        self.commit(self.clone, message, **files)
        run("push", "-q", "origin", "main", cwd=self.clone)


class CheckTest(CheckCase):
    def test_a_branch_that_passes_is_kept_by_its_commit_and_neither_checked_nor_gated_again(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        fork = run("rev-parse", "origin/main", cwd=self.clone).strip()
        code, out = self.check(where)
        self.assertEqual((code, self.record(where)["state"]), (0, "passed"), out)
        # The modules its changes select, in a ledger of its own: never the full suite, never the driver's ledger.
        ledger = str(land.home(self.clone) / land.CHECK_LEDGER)
        self.assertEqual(self.map_calls(), [(["run", "--force", "--no-full", "--diff", fork], ledger)])
        self.assertNotEqual(land.CHECK_LEDGER, land.LEDGER)
        code, out = self.check(where)
        self.assertEqual((code, len(self.map_calls())), (0, 1))
        self.assertIn("tests: passed on", out)
        with mock.patch.object(land, "gate", side_effect=AssertionError("the hand-in checks ran again")):
            self.hand_in(where)
        self.assertEqual([entry["name"] for entry in land.queued(land.home(self.clone))], ["topic-a"])
        self.commit(where, "one more", **{"y.txt": "y\n"})  # Another commit: nothing is known of it.
        with mock.patch.object(land, "gate", return_value=None) as gate:
            self.hand_in(where)
        gate.assert_called_once()

    def test_one_run_names_all_there_is_to_fix_and_the_next_runs_only_what_did_not_pass(self):
        where = self.topic("a", breaks_foo="", **{"tests__test_glossary.py": fails("no_topic_numbers")})
        code, out = self.check(where)
        kept = self.record(where)
        self.assertEqual((code, kept["state"], kept["failed"]), (1, "failed", ["test_glossary", "tests"]), out)
        self.assertIn("test_no_topic_numbers", kept["parts"]["quick"]["failed"]["test_glossary"])
        self.assertEqual(kept["parts"]["tests"]["failed"]["tests"], "test_foo.C.test_y")
        self.assertIn("check FAILED on", out)
        self.assertIn("run --why ... tests/test_foo.py", out)
        with mock.patch.object(land, "check_web", side_effect=AssertionError("it passed")), \
                mock.patch.object(land, "check_quick", return_value={"ran": ["x"], "failed": {}, "repro": {}, "mains_own": []}):
            self.assertEqual(self.check(where)[0], 1)
        self.assertEqual(self.record(where)["failed"], ["tests"])
        with self.assertRaisesRegex(land.LandError, "hand-in checks failed.*test_glossary"):  # A hand-in runs its own then.
            land.submit("why", 0, cwd=where, spawn=False)

    def test_what_fails_where_the_branch_left_main_is_named_and_not_held_against_it(self):
        self.main_with(breaks_old="", **{"tests__test_old.py": "", "tests__test_glossary.py": fails("of_mains")})
        where = self.topic("a", **{"x.txt": "x\n"})
        code, out = self.check(where)
        self.assertEqual(code, 0, out)
        named = next(line for line in out.splitlines() if line.startswith("fails where the branch left main too"))
        self.assertIn("test_old.C.test_y", named)
        self.assertIn("test_of_mains", named)
        # What the branch adds beside them is its own, in the same module too.
        worse = self.topic("b", breaks_new="", **{"tests__test_glossary.py": fails("of_mains", "of_its_own")})
        code, out = self.check(worse)
        parts = self.record(worse)["parts"]
        self.assertEqual((code, parts["tests"]["failed"]["tests"]), (1, "test_new.C.test_y"), out)
        self.assertIn("test_of_its_own", parts["quick"]["failed"]["test_glossary"])
        self.assertNotIn("test_of_mains", parts["quick"]["failed"]["test_glossary"])
        self.assertEqual([path.name for path in (land.home(self.clone) / "checks").glob("main-*")], [])  # Removed after.
        self.assertNotIn("covey-land/checks/main-", run("worktree", "list", cwd=self.clone))

    def test_with_many_of_mains_own_what_is_left_runs_once_more_as_a_few_failed_modules_do(self):
        """test_map.py runs no failed module again when more than RETRIED failed; main's own do not count here."""
        olds = {f"breaks_old{n}": "" for n in range(land.RETRIED)}
        self.main_with(**olds, **{f"tests__test_old{n}.py": "" for n in range(land.RETRIED)}, tests__test_chance="")
        code, out = self.check(self.topic("a", flaky_chance=""))
        self.assertEqual((code, self.map_calls()[-1][0][-1]), (0, "tests/test_chance.py"), out)
        self.assertIn("failed once and passed when run again: test_chance.C.test_y", out)
        self.assertEqual(self.check(self.topic("b", breaks_new=""))[0], 1)  # Fails again: its own.

    def test_changed_web_pages_run_every_web_test_and_one_that_fails_once_is_chance(self):
        runs = self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        # No script of package.json names this one: the batch does not run it, a page's own check does.
        once = WEB_TEST + ("const seen = process.env.FAKE_WEB_RUNS + '.once';\ntest('by itself', () => {\n"
                           "  fs.appendFileSync(process.env.FAKE_WEB_RUNS, 'undeclared\\n');\n"
                           "  const again = fs.existsSync(seen);\n  fs.writeFileSync(seen, '1');\n"
                           "  assert.ok(again || !fs.existsSync(new URL('../ONCE', import.meta.url)));\n"
                           "  assert.ok(!fs.existsSync(new URL('../BROKEN', import.meta.url)));\n});\n")
        self.main_with(**{"web__scripts__undeclared.test.mjs": once})
        self.assertEqual(self.check(self.topic("bridge", **{"covey__x.py": "X = 1\n"}))[0], 0)
        self.assertEqual(self.web_runs(runs), {"look": 0, "test": 0, "lint": 0, "api": 0})  # web/ is as it was.
        page = self.topic("page", web__ONCE="", **{"web__page.ts": "1\n"})
        code, out = self.check(page)
        self.assertEqual(code, 0, out)
        self.assertIn("failed once and passed when run again: web_core_tests", out)
        # Only the failed file ran again; the sibling file that passed did not.
        self.assertEqual(self.web_runs(runs), {"look": 1, "test": 1, "lint": 1, "api": 0})
        self.assertEqual(runs.read_text().split().count("undeclared"), 2)
        self.hand_in(page)  # Its web checks go along, so the driver does not run them again either.
        self.assertEqual(land.queued(land.home(self.clone))[0]["web_checks"]["passed"],
                         ["web_gen_look", "web_core_tests", "web_lint"])
        broken = self.topic("broken", web__BROKEN="", **{"web__page.ts": "2\n"})
        self.assertEqual(self.check(broken)[0], 1)
        part = self.record(broken)["parts"]["web"]
        self.assertEqual(part["failed"], {"web_core_tests": "by itself"})
        self.assertIn("scripts/undeclared.test.mjs", part["repro"]["web_core_tests"])
        self.assertNotIn("scripts/sensitivity.test.mjs", part["repro"]["web_core_tests"])
        # A brand-new failing web test file is not on main: comparing on main skips it and keeps the failure.
        added = self.topic("added", **{"web__scripts__brand-new.test.mjs": WEB_TEST + "test('new fail', () => { assert.ok(false); });\n"})
        self.assertEqual(self.check(added)[0], 1)
        self.assertEqual(self.record(added)["parts"]["web"]["failed"], {"web_core_tests": "new fail"})
        # When a failure points to a helper outside the test file list, failing_test_files falls back to [].
        self.assertEqual(land.failing_test_files("test at scripts/helper.mjs:4:1\ntest at scripts/a.test.mjs:2:1\n",
                                                 ["scripts/a.test.mjs", "scripts/b.test.mjs"]), [])

    def test_a_run_cut_short_goes_on_where_it_stopped(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        with mock.patch.object(land, "check_web", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.check(where)
        self.assertEqual((self.record(where)["state"], sorted(self.record(where)["parts"])), ("unfinished", ["quick", "tests"]))
        self.assertEqual(self.check(where)[0], 0)
        self.assertEqual((self.record(where)["state"], len(self.map_calls())), ("passed", 1))

    def test_uncommitted_changes_and_a_branch_without_a_commit_are_refused(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        (where / "x.txt").write_text("changed\n")
        with self.assertRaisesRegex(land.LandError, "uncommitted changes"):
            self.check(where)
        with self.assertRaisesRegex(land.LandError, "nothing to check"):
            self.check(self.topic("e"))
        self.assertEqual(self.map_calls(), [])

    def test_a_file_no_module_maps_to_is_named_instead_of_a_full_run(self):
        code, out = self.check(self.topic("a", UNMAPPED="1\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("left to a full run, no test module maps to: UNMAPPED", out)
        self.assertFalse(any("--full" in args for args, _ in self.map_calls()))

    def test_another_internal_word_list_or_another_main_under_the_branch_is_checked_anew(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        self.commit(where, "second", **{"y.txt": "y\n"})
        self.assertEqual(self.check(where)[0], 0)
        words = self.root / "words.txt"
        words.write_text("acmecorp\n")
        with mock.patch.dict(land.os.environ, {land.PRIVACY_ENV: str(words)}):
            self.assertIsNone(land.passed_check(land.home(self.clone), where, self.head(where)))
            self.assertEqual(self.check(where)[0], 0)
            self.assertIsNotNone(land.passed_check(land.home(self.clone), where, self.head(where)))
            # Moving origin/main forward to absorb the branch's parent commit changes merge-base (fork), while words
            # stays identical: passed_check must not reuse the check from the older fork.
            parent = run("rev-parse", "HEAD~1", cwd=where).strip()
            run("push", "-q", "origin", f"{parent}:refs/heads/main", cwd=where)
            run("fetch", "-q", "origin", "main", cwd=where)
            self.assertIsNone(land.passed_check(land.home(self.clone), where, self.head(where)))
            self.assertEqual(self.check(where)[0], 0)
            self.assertEqual(self.record(where)["fork"], parent)
            self.assertIsNotNone(land.passed_check(land.home(self.clone), where, self.head(where)))
        self.assertEqual(len(self.map_calls()), 3)

    def test_a_missing_internal_word_list_does_not_reuse_an_unconfigured_check(self):
        where = self.topic("a", **{"x.txt": "x\n"})
        with mock.patch.dict(land.os.environ, {land.PRIVACY_ENV: ""}):
            self.assertEqual(land.words_digest(where), "")
            self.assertEqual(self.check(where)[0], 0)
            self.assertIsNotNone(land.passed_check(land.home(self.clone), where, self.head(where)))
        missing = str(self.root / "no-such-words.txt")
        with mock.patch.dict(land.os.environ, {land.PRIVACY_ENV: missing}):
            self.assertNotEqual(land.words_digest(where), "")
            self.assertIsNone(land.passed_check(land.home(self.clone), where, self.head(where)))

    def test_a_check_without_companion_extensions_is_not_reused_when_extensions_are_enabled(self):
        self.main_with(
            "core extensions",
            **{
                "covey____init__.py": "",
                "covey__core____init__.py": "",
                "covey__core__contract.py": "KEEP = 'ok'\n",
                "covey__core__roster.py": "NAMES = ('demo',)\n",
                "covey__core__providers.py": "PROVIDERS = ()\n",
                "covey__app____init__.py": "",
                "covey__app__unified.py": "class UnifiedBridgeApp:\n    pass\n",
                "covey__core__extensions.py": (
                    "import importlib, os, sys\n"
                    "from dataclasses import dataclass, field\n"
                    "@dataclass\n"
                    "class Extension:\n"
                    "    package: str\n"
                    "    harnesses: dict = field(default_factory=dict)\n"
                    "    hooks: dict = field(default_factory=dict)\n"
                    "def load():\n"
                    "    for p in os.environ.get('COVEY_EXTENSION_PATH', '').split(os.pathsep):\n"
                    "        if p and p not in sys.path: sys.path.insert(0, p)\n"
                    "    out = []\n"
                    "    for pkg in [x.strip() for x in os.environ.get('COVEY_EXTENSIONS', '').split(',') if x.strip()]:\n"
                    "        m = importlib.import_module(pkg + '.manifest')\n"
                    "        out.append(Extension(pkg, getattr(m, 'HARNESSES', {}), getattr(m, 'HOOKS', {})))\n"
                    "    return out\n"
                    "def import_problems(ext):\n"
                    "    bad = []\n"
                    "    for name, mod in ext.hooks.items():\n"
                    "        try: importlib.import_module(mod)\n"
                    "        except Exception as exc: bad.append(f'{name}: {type(exc).__name__}: {exc}')\n"
                    "    return bad\n"
                ),
            },
        )
        ext_dir = self.root / "ext-sidecar"
        (ext_dir / "demo_ext").mkdir(parents=True)
        (ext_dir / "enabled").write_text("demo_ext\n", encoding="utf-8")
        (ext_dir / "demo_ext" / "__init__.py").write_text("", encoding="utf-8")
        (ext_dir / "demo_ext" / "manifest.py").write_text("HOOKS = {'deploy_check': 'demo_ext.hook'}\n", encoding="utf-8")
        (ext_dir / "demo_ext" / "hook.py").write_text(
            "from covey.core.contract import KEEP\nassert KEEP == 'ok'\n", encoding="utf-8")

        bad = self.topic("ext-bad", **{"covey__core__contract.py": "RENAMED = 'oops'\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_EXTENSION_PATH": "", "COVEY_EXTENSIONS": ""}):
            self.assertEqual(self.check(bad)[0], 0)
            self.assertIsNotNone(land.passed_check(land.home(self.clone), bad, self.head(bad)))
        with mock.patch.dict(land.os.environ, {"COVEY_EXTENSION_PATH": str(ext_dir), "COVEY_EXTENSIONS": "demo_ext"}):
            self.assertIsNone(land.passed_check(land.home(self.clone), bad, self.head(bad)))
            with self.assertRaisesRegex(land.LandError, "extension_smoke.*cannot import name 'KEEP'"):
                land.submit("why", 0, cwd=bad, spawn=False)

        good = self.topic("ext-good", **{"x.txt": "clean\n"})
        with mock.patch.dict(land.os.environ, {"COVEY_EXTENSION_PATH": str(ext_dir), "COVEY_EXTENSIONS": "demo_ext"}):
            self.assertEqual(self.check(good)[0], 0)
            self.assertIn("extension_smoke(demo_ext)", self.record(good)["parts"]["quick"]["ran"])
            self.assertEqual(self.record(good)["parts"]["quick"]["mains_own"], [])
            self.assertIsNotNone(land.passed_check(land.home(self.clone), good, self.head(good)))
        with mock.patch.dict(land.os.environ, {"COVEY_EXTENSION_PATH": "", "COVEY_EXTENSIONS": ""}):
            self.assertIsNone(land.passed_check(land.home(self.clone), good, self.head(good)))

    def test_flaky_web_core_test_preserves_script_case_error_in_summary_record_and_ledger(self):
        self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        marker = self.root / "flaky-once.flag"
        self.env({"FLAKY_ONCE_FLAG": str(marker)})
        flaky_script = WEB_TEST + (
            "test('burst latency budget', () => {\n"
            "  const flag = process.env.FLAKY_ONCE_FLAG;\n"
            "  const seen = fs.existsSync(flag);\n"
            "  fs.writeFileSync(flag, '1');\n"
            "  if (!seen && fs.existsSync(new URL('../ONCE', import.meta.url))) {\n"
            "    assert.fail('p95=58.7ms exceeded 15ms budget');\n"
            "  }\n"
            "});\n"
        )
        self.main_with(**{"web__scripts__flaky-once.test.mjs": flaky_script})
        page = self.topic("web-flaky-detail", web__ONCE="1\n", **{"web__page.ts": "1\n"})
        code, out = self.check(page)
        self.assertEqual(code, 0, out)
        want_id = "web_core_tests: scripts/flaky-once.test.mjs :: burst latency budget"
        self.assertIn(f"failed once and passed when run again: {want_id}", out)
        self.assertIn("p95=58.7ms exceeded 15ms budget", out)
        web_part = self.record(page)["parts"]["web"]
        self.assertEqual(web_part["flaky"], [want_id])
        self.assertEqual(len(web_part["flaky_details"]), 1)
        detail = web_part["flaky_details"][0]
        self.assertEqual((detail["check"], detail["file"], detail["test"]),
                         ("web_core_tests", "scripts/flaky-once.test.mjs", "burst latency budget"))
        self.assertIn("p95=58.7ms exceeded 15ms budget", detail["error"])
        ledger_path = land.home(self.clone) / land.CHECK_LEDGER
        rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip().startswith("{")]
        web_rows = [row for row in rows if row.get("command") == "web_check"]
        self.assertEqual(len(web_rows), 1)
        self.assertEqual(web_rows[0]["flaky"], [want_id])
        self.assertIn("p95=58.7ms exceeded 15ms budget", web_rows[0]["flaky_details"][0]["error"])
        # Real `test_map.py flaky` reads and ranks the recorded web flaky entry from CHECK_LEDGER,
        # and `covers` never treats it as covering a Python test run.
        tm_spec = importlib.util.spec_from_file_location("test_map_flaky_check", REPO / "scripts" / "test_map.py")
        test_map_mod = importlib.util.module_from_spec(tm_spec)
        tm_spec.loader.exec_module(test_map_mod)
        self.assertFalse(test_map_mod.covers(web_rows[0], {"command": "run", "scope": ["test_x"], "slow": False, "tree": "abc"}))
        with mock.patch.object(test_map_mod, "FORBIDDEN", ()), contextlib.redirect_stdout(io.StringIO()) as flaky_out:
            self.assertEqual(test_map_mod.flaky(SimpleNamespace(ledger=str(ledger_path))), 0)
        self.assertIn(want_id, flaky_out.getvalue())

    def test_partial_web_retry_records_flaky_case_while_keeping_persistent_failure(self):
        self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        marker = self.root / "partial-flaky.flag"
        self.env({"PARTIAL_FLAKY_FLAG": str(marker)})
        mixed_script = WEB_TEST + (
            "test('flaky sibling', () => {\n"
            "  const flag = process.env.PARTIAL_FLAKY_FLAG;\n"
            "  const seen = fs.existsSync(flag);\n"
            "  fs.writeFileSync(flag, '1');\n"
            "  if (!seen && fs.existsSync(new URL('../MIXED', import.meta.url))) {\n"
            "    assert.fail('transient cpu spike');\n"
            "  }\n"
            "});\n"
            "test('real bug', () => {\n"
            "  if (fs.existsSync(new URL('../MIXED', import.meta.url))) {\n"
            "    assert.fail('broken invariant');\n"
            "  }\n"
            "});\n"
        )
        self.main_with(**{"web__scripts__mixed.test.mjs": mixed_script})
        page = self.topic("web-mixed", web__MIXED="1\n", **{"web__page.ts": "1\n"})
        code, out = self.check(page)
        self.assertEqual(code, 1, out)
        web_part = self.record(page)["parts"]["web"]
        self.assertEqual(web_part["failed"]["web_core_tests"], "real bug")
        want_flaky = "web_core_tests: scripts/mixed.test.mjs :: flaky sibling"
        self.assertEqual(web_part["flaky"], [want_flaky])
        self.assertIn("transient cpu spike", web_part["flaky_details"][0]["error"])
        self.assertIn(f"failed once and passed when run again: {want_flaky}", out)
        self.assertIn("transient cpu spike", out)

    def test_python_internal_retry_in_test_map_is_preserved_in_check_record_and_summary(self):
        where = self.topic("py-retried", retry_pass_alpha="", **{"x.txt": "1\n"})
        code, out = self.check(where)
        self.assertEqual(code, 0, out)
        self.assertIn("failed once and passed when run again: test_alpha.C.test_y", out)
        self.assertIn("first-run timeout in test_alpha", out)
        tests_part = self.record(where)["parts"]["tests"]
        self.assertEqual(tests_part["flaky"], ["test_alpha.C.test_y"])
        self.assertEqual(tests_part["flaky_details"][0]["test"], "test_alpha.C.test_y")
        self.assertIn("first-run timeout in test_alpha", tests_part["flaky_details"][0]["error"])

    def test_web_core_tests_passes_test_concurrency_bounded_by_web_test_jobs(self):
        self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        extra = WEB_TEST + "test('extra ok', () => { assert.ok(true); });\n"
        self.main_with(**{"web__scripts__extra-ok.test.mjs": extra})
        page = self.topic("web-conc", **{"web__page.ts": "1\n"})
        cmds: list[list[str]] = []
        real_run = land.subprocess.run

        def spy_run(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "node" and "--test" in cmd:
                cmds.append(list(cmd))
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(land, "WEB_TEST_JOBS", 1), mock.patch.object(land.subprocess, "run", side_effect=spy_run):
            _, failed, _, env_err, _, _, _, _ = land.run_web_checks_detailed(page, "origin/main", every=True)
        self.assertEqual((failed, env_err), ({}, ""))
        self.assertEqual(len(cmds), 1)
        self.assertIn("--test-concurrency=1", cmds[0])
        # Bounded by len(files) when 1 < len(files) < WEB_TEST_JOBS.
        cmds.clear()
        with mock.patch.object(land, "WEB_TEST_JOBS", 4), mock.patch.object(land.subprocess, "run", side_effect=spy_run):
            _, failed, _, env_err, _, _, _, _ = land.run_web_checks_detailed(page, "origin/main", every=True)
        self.assertEqual((failed, env_err), ({}, ""))
        self.assertEqual(len(cmds), 1)
        self.assertIn("--test-concurrency=2", cmds[0])
        # Single-file invocation (with every=True for unregistered file) omits --test-concurrency.
        cmds.clear()
        with mock.patch.object(land, "WEB_TEST_JOBS", 4), mock.patch.object(land.subprocess, "run", side_effect=spy_run):
            land.run_web_checks_detailed(page, "origin/main", only={"web_core_tests"}, every=True,
                                         files={"web_core_tests": ["scripts/extra-ok.test.mjs"]})
        self.assertEqual(len(cmds), 1)
        self.assertFalse(any(arg.startswith("--test-concurrency=") for arg in cmds[0]))
        # H5: with every=False, files= must intersect discover_web_tests and never run an unregistered file.
        cmds.clear()
        with mock.patch.object(land, "WEB_TEST_JOBS", 4), mock.patch.object(land.subprocess, "run", side_effect=spy_run):
            ran, _, _, _, _, _, _, _ = land.run_web_checks_detailed(
                page, "origin/main", only={"web_core_tests"}, every=False,
                files={"web_core_tests": ["scripts/extra-ok.test.mjs"]},
            )
        self.assertEqual((ran, cmds), ([], []))
        # L1: multi-file failures keep --test-concurrency in narrowed repro.
        fail_a = WEB_TEST + "test('fail a', () => { assert.fail('boom a'); });\n"
        fail_b = WEB_TEST + "test('fail b', () => { assert.fail('boom b'); });\n"
        page2 = self.topic("web-repro-conc", **{"web__scripts__fa.test.mjs": fail_a, "web__scripts__fb.test.mjs": fail_b})
        with mock.patch.object(land, "WEB_TEST_JOBS", 2):
            _, failed2, repro2, _, _, _, hit2, _ = land.run_web_checks_detailed(page2, "origin/main", every=True)
        self.assertIn("web_core_tests", failed2)
        self.assertEqual(sorted(hit2["web_core_tests"]), ["scripts/fa.test.mjs", "scripts/fb.test.mjs"])
        self.assertIn("--test-concurrency=2", repro2["web_core_tests"])

    def test_check_tests_rerun_flake_does_not_double_count_in_test_map_flaky(self):
        # H1: when check_tests strips main's failures (> RETRIED modules) and reruns the branch's own module which
        # passes, test_map.py already logged the initial fail row to CHECK_LEDGER, so flaky count must stay 1.
        main_breaks = {f"breaks_m{i}": "" for i in range(land.RETRIED)}
        main_tests = {f"tests__test_m{i}.py": "# m\n" for i in range(land.RETRIED)}
        self.main_with("main already red", **main_breaks, **main_tests)
        where = self.topic("check-rerun-flaky", flaky_own="", **{"tests__test_own.py": "# own\n"})
        code, out = self.check(where)
        self.assertEqual(code, 0, out)
        tests_part = self.record(where)["parts"]["tests"]
        self.assertEqual(tests_part["flaky"], ["test_own.C.test_y"])
        ledger_path = land.home(self.clone) / land.CHECK_LEDGER
        tm_spec = importlib.util.spec_from_file_location("test_map_h1_check", REPO / "scripts" / "test_map.py")
        test_map_mod = importlib.util.module_from_spec(tm_spec)
        tm_spec.loader.exec_module(test_map_mod)
        with mock.patch.object(test_map_mod, "FORBIDDEN", ()), contextlib.redirect_stdout(io.StringIO()) as flaky_out:
            self.assertEqual(test_map_mod.flaky(SimpleNamespace(ledger=str(ledger_path))), 0)
        text = flaky_out.getvalue()
        self.assertRegex(text, r"(?m)^\s*1\s+last\s+\S+\s+test_own\.C\.test_y\b", text)

    def test_check_web_rerun_timeout_or_unparsed_crash_never_marks_first_failure_flaky(self):
        # H2: if the rerun hits TimeoutExpired or crashes without naming failing cases/files, first-run real
        # failures must NEVER be misclassified as flaky or appended to CHECK_LEDGER.
        self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        always_bad = WEB_TEST + "test('real bug', () => { assert.fail('persistent failure'); });\n"
        self.main_with(**{"web__scripts__bad.test.mjs": "import test from 'node:test'; test('ok', () => {});\n"})
        page = self.topic("web-rerun-timeout", **{"web__scripts__bad.test.mjs": always_bad})
        real_run = land.subprocess.run
        calls = {"n": 0}

        def timeout_on_second(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "node" and "--test" in cmd:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise land.subprocess.TimeoutExpired(cmd, 300)
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(land.subprocess, "run", side_effect=timeout_on_second):
            code, out = self.check(page)
        self.assertEqual(code, 1, out)
        web_part = self.record(page)["parts"]["web"]
        self.assertEqual(web_part["flaky"], [])
        self.assertNotIn("flaky_details", web_part)
        self.assertNotIn("failed once and passed when run again", out)
        ledger_path = land.home(self.clone) / land.CHECK_LEDGER
        if ledger_path.exists():
            rows = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines() if line.strip().startswith("{")]
            self.assertEqual([r for r in rows if r.get("command") == "web_check"], [])

        # Unparsed crash (exit 1, no ✖ lines, no matching file) on rerun must also never mark first failure flaky.
        page2 = self.topic("web-rerun-crash", **{"web__scripts__bad.test.mjs": always_bad})
        calls["n"] = 0

        def crash_on_second(cmd, *args, **kwargs):
            if isinstance(cmd, list) and cmd and cmd[0] == "node" and "--test" in cmd:
                calls["n"] += 1
                if calls["n"] == 2:
                    return SimpleNamespace(returncode=137, stdout="", stderr="Killed")
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(land.subprocess, "run", side_effect=crash_on_second):
            code2, out2 = self.check(page2)
        self.assertEqual(code2, 1, out2)
        self.assertEqual(self.record(page2)["parts"]["web"]["flaky"], [])

    def test_check_web_partial_retry_matches_same_named_cases_by_file_and_test(self):
        # M2: two files share the exact same test name; one is flaky and the other stays broken.
        self.web_skeleton()
        (self.clone / "web" / "node_modules" / "fake-dep").mkdir(parents=True)
        (self.clone / "web" / "node_modules" / "fake-dep" / "ok").write_text("1\n")
        marker = self.root / "same-name-flaky.flag"
        self.env({"SAME_NAME_FLAKY_FLAG": str(marker)})
        flaky_a = WEB_TEST + (
            "test('shared case', () => {\n"
            "  const flag = process.env.SAME_NAME_FLAKY_FLAG;\n"
            "  const seen = fs.existsSync(flag);\n"
            "  fs.writeFileSync(flag, '1');\n"
            "  if (!seen && fs.existsSync(new URL('../DUP', import.meta.url))) {\n"
            "    assert.fail('flaky in a');\n"
            "  }\n"
            "});\n"
        )
        broken_b = WEB_TEST + (
            "test('shared case', () => {\n"
            "  if (fs.existsSync(new URL('../DUP', import.meta.url))) {\n"
            "    assert.fail('always broken in b');\n"
            "  }\n"
            "});\n"
        )
        self.main_with(**{"web__scripts__dup-a.test.mjs": flaky_a, "web__scripts__dup-b.test.mjs": broken_b})
        page = self.topic("web-same-name", web__DUP="1\n", **{"web__page.ts": "1\n"})
        code, out = self.check(page)
        self.assertEqual(code, 1, out)
        web_part = self.record(page)["parts"]["web"]
        self.assertEqual(web_part["flaky"], ["web_core_tests: scripts/dup-a.test.mjs :: shared case"])
        self.assertIn("flaky in a", web_part["flaky_details"][0]["error"])

    def test_web_failure_details_extracts_top_level_node_crash_from_stdout_and_skips_npm_banner(self):
        # H3: real node --test top-level ERR_MODULE_NOT_FOUND prints the real error to stdout before `✖ failing tests:`
        # with empty stderr; web_failure_details must extract the real error instead of degrading to "test failed".
        bad_file = self.root / "bad_top_level.test.mjs"
        bad_file.write_text("import { x } from './missing-module-xyz.mjs';\nconsole.log(x);\n", encoding="utf-8")
        res = land.subprocess.run(["node", "--test", str(bad_file)], capture_output=True, text=True, check=False)
        self.assertNotEqual(res.returncode, 0)
        details = land.web_failure_details("web_core_tests", res.stdout, res.stderr, [str(bad_file)], "test failed")
        self.assertEqual(len(details), 1)
        self.assertIn("ERR_MODULE_NOT_FOUND", details[0]["error"])
        self.assertIn("Cannot find module", details[0]["error"])
        self.assertNotEqual(details[0]["error"], "test failed")

        # M3: npm echo banners (`> ...`) are skipped for web_lint / build failures, and same-named cases at
        # distinct lines under `✖ failing tests:` are both preserved.
        lint_stdout = (
            "\n> covey-web@2.3.0 lint\n"
            "> tsc --noEmit\n"
            "client/src/demo.ts(12,5): error TS2304: Cannot find name 'oops'.\n"
        )
        lint_details = land.web_failure_details("web_lint", lint_stdout, "", [], "> covey-web@2.3.0 lint")
        self.assertEqual(len(lint_details), 1)
        self.assertIn("error TS2304", lint_details[0]["error"])
        self.assertNotIn("> covey-web", lint_details[0]["error"])

        dup_stdout = (
            "✖ failing tests:\n\n"
            "test at scripts/same.test.mjs:10:1\n"
            "✖ dup name (1.0ms)\n"
            "  AssertionError: first failure\n\n"
            "test at scripts/same.test.mjs:25:1\n"
            "✖ dup name (1.0ms)\n"
            "  AssertionError: second failure\n"
        )
        dup_details = land.web_failure_details("web_core_tests", dup_stdout, "", ["scripts/same.test.mjs"], "")
        self.assertEqual(len(dup_details), 2)
        self.assertEqual([d["error"] for d in dup_details], ["AssertionError: first failure", "AssertionError: second failure"])


class UncheckedTest(CheckCase):
    """``land_checks.unchecked``: the delivered commits nothing says passed."""

    def setUp(self):
        super().setUp()
        self.main_with("the check", **{"scripts__land.py": '"""python3 -B scripts/land.py check"""\n'})
        self.where = self.topic("a", **{"x.txt": "x\n"})
        self.commit(self.where, "second", **{"y.txt": "y\n"})
        self.first, self.last = run("rev-parse", "HEAD~1", "HEAD", cwd=self.where).split()

    def unchecked(self, *commits, repos=None):
        return land_checks.unchecked(repos or [str(self.where)], commits)

    def test_a_commit_without_a_record_or_with_one_that_did_not_pass_is_named_and_one_that_passed_is_not(self):
        self.assertEqual(self.unchecked(self.last, self.first[:9]), [self.last, self.first[:9]])
        self.assertEqual(self.unchecked(self.last, repos=[str(self.where), str(self.clone)]), [self.last])  # Two of a clone.
        path = land.home(self.clone) / "checks" / f"{self.last}.json"
        for state in ("failed", "unfinished"):
            path.write_text(json.dumps({"state": state}))
            self.assertEqual(self.unchecked(self.last), [self.last], state)
        self.assertEqual(self.check(self.where)[0], 0)  # What the command writes is what is read here.
        self.assertEqual(self.unchecked(self.last, self.last[:8], self.first), [])  # The commits under it went with it.
        self.commit(self.where, "third", **{"z.txt": "z\n"})
        self.assertEqual(self.unchecked(self.head(self.where), self.last), [self.head(self.where)])

    def test_a_branch_handed_in_or_landed_and_a_commit_of_main_are_let_go(self):
        self.assertEqual(self.unchecked(run("rev-parse", "origin/main", cwd=self.clone).strip()), [])
        self.hand_in(self.where)
        self.assertEqual(self.unchecked(self.last, self.first), [])
        self.assertEqual(land.drive(cwd=self.clone), 0)
        self.assertEqual(self.result("a")["state"], "merged")
        self.assertEqual(self.unchecked(self.last, self.first), [])

    def test_a_repository_without_the_check_and_a_commit_not_here_are_not_asked_about(self):
        self.assertEqual(self.unchecked("0bad0bad1"), [])
        old = self.topic("old", **{"scripts__land.py": '"""python3 -B scripts/land.py submit"""\n'})
        self.assertEqual(self.unchecked(self.head(old), repos=[str(old)]), [])
        self.assertEqual(self.unchecked(self.last, repos=[str(self.root)]), [])
        with mock.patch.object(land_checks, "GIT_SECONDS", 0):  # Git does not answer in time: nothing is said of it.
            self.assertEqual(self.unchecked(self.last), [])


if __name__ == "__main__":
    unittest.main()
