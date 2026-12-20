"""Tests for scripts/code_taste_check.py calibrated AST rules."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("code_taste_check_script", REPO / "scripts" / "code_taste_check.py")
checker = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = checker
_spec.loader.exec_module(checker)


class CodeTasteCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.tmp)

    def scan(self, rel: str, code: str, changed_lines=None):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(code).lstrip("\n"), encoding="utf-8")
        return checker.check_file(path, self.tmp, changed_lines=changed_lines)

    def codes(self, rel: str, code: str, changed_lines=None):
        return [f.code for f in self.scan(rel, code, changed_lines=changed_lines)]

    def test_taste001_blocks_unlogged_silent_except_and_allows_logged_or_noqa(self):
        self.assertIn("TASTE001", self.codes("covey/a.py", """
            def f():
                try:
                    return 1
                except Exception:
                    return None
        """))
        self.assertNotIn("TASTE001", self.codes("covey/b.py", """
            def f(log):
                try:
                    return 1
                except Exception as exc:
                    log.warning("failed: %s", exc)
                    return None
        """))
        self.assertNotIn("TASTE001", self.codes("covey/c.py", """
            def f():
                try:
                    return 1
                except Exception:  # noqa: BLE001 - intentional boundary
                    return None
        """))

    def test_taste001_catches_a_constant_assigned_in_place_of_the_error(self):
        self.assertIn("TASTE001", self.codes("covey/assign.py", """
            def f(load):
                try:
                    ok = load()
                except Exception:
                    ok = False
                return ok
        """))
        self.assertNotIn("TASTE001", self.codes("covey/assign_ok.py", """
            def f(load, log):
                try:
                    ok = load()
                except Exception as exc:
                    log.warning("load failed: %s", exc)
                    ok = False
                return ok
        """))
        self.assertNotIn("TASTE001", self.codes("covey/assign_used.py", """
            def f(load, other):
                try:
                    ok = load()
                except Exception:
                    ok = other()
                return ok
        """))

    def test_taste001_catches_base_exception_that_carries_on_but_not_one_that_hands_it_on(self):
        for rel, code in (
            ("covey/base.py", """
                def f(run):
                    try:
                        run()
                    except BaseException:
                        pass
            """),
            ("covey/bare.py", """
                def f(run, cleanup):
                    try:
                        run()
                    except:
                        cleanup()
            """),
            ("covey/gen.py", """
                def f(step):
                    try:
                        step()
                    except (OSError, GeneratorExit):
                        return None
            """),
        ):
            self.assertIn("TASTE001", self.codes(rel, code), rel)
        for rel, code in (
            ("covey/reraise.py", """
                def f(run, cleanup):
                    try:
                        run()
                    except BaseException:
                        cleanup()
                        raise
            """),
            ("covey/box.py", """
                def f(run, box):
                    try:
                        run()
                    except BaseException as exc:
                        box[0] = exc
            """),
            ("covey/trace.py", """
                import traceback
                def f(run, path):
                    try:
                        run()
                    except BaseException:
                        path.write_text(traceback.format_exc())
            """),
            ("covey/cli.py", """
                def main(run, say):
                    try:
                        return run()
                    except KeyboardInterrupt:
                        say("cancelled")
                        return 130
            """),
            ("covey/args.py", """
                def parse(parser, words):
                    try:
                        known, _ = parser.parse_known_args(words)
                    except (OSError, SystemExit):
                        return None
                    return known
            """),
            ("covey/bare_reraise.py", """
                def f(run, cleanup):
                    try:
                        run()
                    except:
                        cleanup()
                        raise
            """),
            ("covey/logged.py", """
                def f(run, log):
                    try:
                        run()
                    except BaseException:
                        log.exception("worker died")
            """),
        ):
            self.assertNotIn("TASTE001", self.codes(rel, code), rel)

    def test_taste002_excludes_environ_and_flags_non_env_multi_get(self):
        self.assertNotIn("TASTE002", self.codes("covey/env_ok.py", """
            import os
            def f(environ):
                a = os.environ.get("TOKEN_A") or os.environ.get("TOKEN_B")
                b = environ.get("ANTHROPIC_AUTH_TOKEN") or environ.get("ANTHROPIC_API_KEY")
                return a or b
        """))
        self.assertIn("TASTE002", self.codes("covey/bad_get.py", """
            def f(record):
                return record.get("user_id") or record.get("uid")
        """))

    def test_taste003_frozen_dataclass_mutable_field(self):
        self.assertIn("TASTE003", self.codes("covey/dc.py", """
            from dataclasses import dataclass, field
            @dataclass(frozen=True)
            class Box:
                items: list[str] = field(default_factory=list)
        """))
        self.assertNotIn("TASTE003", self.codes("covey/dc_ok.py", """
            from dataclasses import dataclass
            @dataclass(frozen=True)
            class Box:
                items: tuple[str, ...] = ()
        """))

    def test_taste005_exempts_bin_and_extensions(self):
        code = "import sys\nsys.path.insert(0, '/x')\n"
        self.assertIn("TASTE005", self.codes("covey/app/mod.py", code))
        self.assertNotIn("TASTE005", self.codes("bin/cli.py", code))
        self.assertNotIn("TASTE005", self.codes("covey/core/extensions.py", code))

    def test_taste005_exempts_extension_bin_entrypoints_only(self):
        code = "import sys\nsys.path.insert(0, '/x')\n"
        self.assertNotIn("TASTE005", self.codes("extensions/sample_ext/bin/sample_cli.py", code))
        self.assertNotIn("TASTE005", self.codes("extensions/sample_ext/bin/sub/helper.py", code))
        self.assertIn("TASTE005", self.codes("extensions/sample_ext/tunnel.py", code))
        self.assertIn("TASTE005", self.codes("extensions/a/b/bin/nested.py", code))

    def test_taste008_only_checks_module_top_level_not_class_overrides(self):
        self.assertIn("TASTE008", self.codes("covey/stub.py", """
            def stub(x):
                return None
        """))
        self.assertNotIn("TASTE008", self.codes("covey/override.py", """
            class NoRedirect:
                def redirect_request(self, req):
                    return None
        """))

    def test_taste008_catches_a_switch_left_returning_a_constant(self):
        for value in ("True", "False", '""', "0", "[]", "{}"):
            self.assertIn("TASTE008", self.codes("covey/switch.py", f"""
                def enabled(environ=None):
                    \"\"\"On by default.\"\"\"
                    return {value}
            """), value)
        self.assertIn("TASTE008", self.codes("covey/called.py", "def enabled():\n    return True\n\nif enabled():\n    x = 1\n"))
        for rel, code in (
            ("covey/hook.py", "def features(app):\n    return []\n"),
            ("covey/models_hook.py", "def models():\n    return []\n"),
            ("covey/sources_hook.py", "def sources(environ):\n    return []\n"),
            ("covey/mode_hook.py", "def auto_mode():\n    return ''\n"),
            ("tests/probe.py", "def acp_lead(ctx):\n    return False\n\nPROBES = {'acp': {'lead': acp_lead}}\n"),
            ("covey/real.py", "def enabled(environ):\n    return environ.get('X') == '1'\n"),
            ("covey/words.py", "def retry_hint():\n    return '到任务卡上点“检查并继续”'\n"),
            ("covey/abstract.py", "from abc import abstractmethod\n@abstractmethod\ndef enabled():\n    return True\n"),
            ("covey/method.py", "class Null:\n    def enabled(self):\n        return False\n"),
        ):
            self.assertNotIn("TASTE008", self.codes(rel, code), rel)

    def test_taste008_a_local_of_the_same_name_does_not_hide_the_stub(self):
        stub = "def enabled():\n    return True\n\n"
        for rel, rest in (
            ("covey/param.py", "def render(enabled: bool):\n    if enabled:\n        return 1\n"),
            ("covey/assigned.py", "def render():\n    enabled = load()\n    return [enabled]\n"),
            ("covey/closure.py", "def outer(enabled):\n    def inner():\n        return enabled\n    return inner\n"),
            ("covey/lam.py", "PICK = lambda enabled: enabled\n"),
            ("covey/comp.py", "def names(rows):\n    return [enabled for enabled in rows]\n"),
            ("covey/klass.py", "class Row:\n    enabled = False\n    shown = enabled\n"),
            ("covey/caught.py", "def f():\n    try:\n        pass\n    except OSError as enabled:\n        return enabled\n"),
        ):
            self.assertIn("TASTE008", self.codes(rel, stub + rest), rel)
        for rel, rest in (
            ("covey/table.py", "def table():\n    return {'on': enabled}\n"),
            ("covey/method.py", "class Row:\n    enabled = False\n    def read(self):\n        return [enabled]\n"),
            ("covey/default.py", "def run(check=enabled):\n    return check()\n"),
            ("covey/outer_iter.py", "def names():\n    return [x for x in enabled]\n"),
            ("covey/glob.py", "def f():\n    global enabled\n    return [enabled]\n"),
        ):
            self.assertNotIn("TASTE008", self.codes(rel, stub + rest), rel)

    def test_taste008_names_are_bound_where_python_binds_them(self):
        stub = "def enabled():\n    return True\n\n"
        hidden = (  # A local, wherever Python makes it one: the stub is not read.
            ("walrus_in_comp", "def f(rows):\n    xs = [enabled := r for r in rows]\n    return [enabled]\n"),
            ("walrus_read_in_comp", "def f(rows):\n    return [(enabled := r, enabled) for r in rows]\n"),
            ("walrus_nested_comp", "def f(rows):\n    xs = [[(enabled := x) for x in r] for r in rows]\n    return [enabled]\n"),
            ("walrus_in_lambda", "PICK = lambda: ((enabled := 1), enabled)\n"),
            ("walrus_in_default", "def f():\n    def g(x=(enabled := 1)):\n        return x\n    return [enabled]\n"),
            ("walrus_in_decorator", "def f():\n    @(enabled := (lambda fn: fn))\n    def g():\n        return 1\n"
                                    "    return [enabled]\n"),
            ("match_rest", "def f(v):\n    match v:\n        case {'a': 1, **enabled}:\n            return [enabled]\n"),
            ("nonlocal", "def f(enabled):\n    def g():\n        nonlocal enabled\n        return [enabled]\n    return g\n"),
        )
        read = (  # Python reads the module's own: the stub is used as a value.
            ("global_nested", "def f(enabled):\n    def g():\n        global enabled\n        return [enabled]\n    return g\n"),
            ("global_deeper", "def f(enabled):\n    def g():\n        global enabled\n        def h():\n"
                              "            return [enabled]\n        return h\n    return g\n"),
            ("global_in_class", "def f(enabled):\n    class C:\n        global enabled\n        x = [enabled]\n    return C\n"),
            ("comp_target_read", "def f(d, rows):\n    return [x for d[enabled] in rows for x in [1]]\n"),
            ("class_annotation", "class C:\n    enabled: int\n    xs = [enabled]\n"),
        )
        for name, rest in hidden:
            self.assertIn("TASTE008", self.codes(f"covey/{name}.py", stub + rest), name)
        for name, rest in read:
            self.assertNotIn("TASTE008", self.codes(f"covey/{name}.py", stub + rest), name)

    def test_taste020_a_word_list_split_from_one_string(self):
        for code in ('WORDS = frozenset("-a -b -c".split())\n', 'WORDS = set("x y".split())\n',
                     'WORDS = frozenset("a,b".split(","))\n'):
            self.assertIn("TASTE020", self.codes("covey/words.py", code), code)
        for code in ('WORDS = frozenset({"-a", "-b"})\n', "def f(text):\n    return frozenset(text.split())\n",
                     'WORDS = tuple("a b".split())\n'):
            self.assertNotIn("TASTE020", self.codes("covey/words.py", code), code)

    def test_taste017_a_loop_that_drops_an_item_over_a_limit_without_a_mark(self):
        loop = """
            def collect(rows):
                out = []
                for row in rows:
                    if len(row) > MAX_ROW:
                        continue
                    out.append(row)
                return out
        """
        self.assertIn("TASTE017", self.codes("covey/drop.py", loop))
        self.assertIn("TASTE017", self.codes("covey/drop_n.py", loop.replace("len(row) > MAX_ROW", "row.size >= 1000")))
        for rel, code in (
            ("covey/counted.py", loop.replace("continue", "skipped += 1\n                        continue")),
            ("covey/marked.py", loop.replace("return out", "return out + ['…']")),
            ("covey/small.py", loop.replace("MAX_ROW", "8")),
            ("covey/not_size.py", loop.replace("len(row)", "row.priority")),
            ("covey/other.py", loop.replace("continue", "break")),
            ("covey/else.py", loop.replace("continue", "continue\n                    else:\n                        out.append(None)")),
            ("covey/ign.py", loop.replace("MAX_ROW:", "MAX_ROW:  # taste: ignore[TASTE017]")),
        ):
            self.assertNotIn("TASTE017", self.codes(rel, code), rel)
        nested = """
            def outer(rows, skipped=0):
                def keep(chunk):
                    for row in chunk:
                        if len(row) > MAX_ROW:
                            continue
                        yield row
                return list(keep(rows)), skipped
        """
        found = self.scan("covey/nested.py", nested)
        self.assertEqual([(f.code, f.line) for f in found], [("TASTE017", 4)])  # The inner function counts nothing.
        self.assertEqual(self.codes("covey/drop.py", loop, changed_lines={7}), [])  # Only its own lines.
        self.assertEqual(self.codes("covey/drop.py", loop, changed_lines={4}), ["TASTE017"])

    def test_taste017_loop_rule_reads_not_chains_name_pieces_and_real_marks_only(self):
        loop = """
            def collect(rows):
                out = []
                for row in rows:
                    if len(row) > MAX_ROW:
                        continue
                    out.append(row)
                return out
        """
        flagged = {
            # A ``not`` turns the comparison round, a chain counts pair by pair, a key names a size too.
            "negated_chain": loop.replace("len(row) > MAX_ROW", "not 0 < row.st_size <= MAX_ROW"),
            "in_an_or": loop.replace("len(row) > MAX_ROW", 'row is None or not 0 < int(row.get("size") or 0) <= max_bytes'),
            "pieces": loop.replace("len(row) > MAX_ROW", "row.nbytes > row_limit or len(row) >= capacity"),
            # Not a mark: the function's own docstring, 策略 / 忽略, a dropdown, 还有 without a number, a text's ellipsis.
            "docstring": loop.replace("out = []", '"""Rows over the limit are skipped."""\n                out = []'),
            "strategy": loop.replace("return out", 'log("按策略忽略坏行")\n                return out'),
            "dropdown": loop.replace("return out", "return out, dropdown"),
            "sentence": loop.replace("return out", 'return out, "还有问题再说"'),
            "text_ellipsis": loop.replace("return out", "return out, str(rows)[:40] + '…'"),
        }
        for name, code in flagged.items():
            self.assertIn("TASTE017", self.codes(f"covey/{name}.py", code), name)
        kept = {
            "not_over": loop.replace("len(row) > MAX_ROW", "not (len(row) > MAX_ROW)"),
            "calendar": loop.replace("len(row) > MAX_ROW", "row.calendar > MAX_ROW or row.account > MAX_ROW"),
            "escape": loop.replace("len(row) > MAX_ROW", "len(row) > row.escape or len(row) > caption_width"),
            "count_said": loop.replace("return out", 'return out, f"还有 {len(rows) - len(out)} 行没列"'),
            "list_mark": loop.replace("return out", 'out.append("…")\n                return out'),
            "named": loop.replace("continue", "dropped.append(row)\n                        continue"),
        }
        for name, code in kept.items():
            self.assertNotIn("TASTE017", self.codes(f"covey/{name}.py", code), name)

    def test_a_full_scan_walks_the_python_web_package_but_not_the_root_front_end(self):
        for rel in ("covey/app/web/web_x.py", "web/deploy/tool.py", "covey/node_modules/m.py"):
            path = self.tmp / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x = 1\n", encoding="utf-8")
        for targets in ([self.tmp], [self.tmp / "covey"]):
            found = {p.relative_to(self.tmp).as_posix() for p in checker.iter_python_files(targets, self.tmp)}
            self.assertEqual(found, {"covey/app/web/web_x.py"}, targets)

    def test_taste010_catches_both_optional_and_pipe_none_callable(self):
        self.assertIn("TASTE010", self.codes("covey/hook1.py", """
            from typing import Callable, Optional
            class Client:
                def __init__(self, inner, sleep: Optional[Callable[[float], None]] = None):
                    self.inner = inner
        """))
        self.assertIn("TASTE010", self.codes("covey/hook2.py", """
            from typing import Callable
            class Client:
                def __init__(self, inner, clock: Callable[[], float] | None = None):
                    self.inner = inner
        """))

    def test_taste017_exempts_cards_and_allows_explicit_ellipsis(self):
        self.assertIn("TASTE017", self.codes("covey/app/x.py", "def f(s):\n    return s[:40]\n"))
        self.assertNotIn("TASTE017", self.codes("covey/app/y.py", "def f(s):\n    return s[:40] + '…'\n"))
        self.assertNotIn("TASTE017", self.codes("covey/cards/c.py", "def f(s):\n    return s[:40]\n"))

    def test_taste018_and_taste019_and_ignore_comment(self):
        self.assertIn("TASTE018", self.codes("covey/h.py", """
            def _one_line(x):
                return x + 1
            def main(v):
                return _one_line(v)
        """))
        self.assertIn("TASTE019", self.codes("covey/p.py", """
            def huge(a, b, c, d, e, f, g, h, i, j, k):
                return a
        """))
        self.assertNotIn("TASTE002", self.codes("covey/ign.py", """
            def f(d):
                return d.get("a") or d.get("b")  # taste: ignore[TASTE002]
        """))

    def test_incremental_changed_lines_catches_body_and_multiline_edits_without_old_signature_noise(self):
        # Editing only the body of except/stub/helper still flags TASTE001/TASTE008/TASTE018.
        self.assertIn("TASTE001", self.codes("covey/inc_exc.py", """
            def f():
                try:
                    return 1
                except Exception:
                    return None
        """, changed_lines={5}))
        self.assertIn("TASTE008", self.codes("covey/inc_stub.py", """
            def old_stub(x):
                return None
        """, changed_lines={2}))
        self.assertIn("TASTE018", self.codes("covey/inc_helper.py", """
            def _tiny(x):
                return x + 1
            def main(v):
                return _tiny(v)
        """, changed_lines={2}))

        # Multiline signature edits trigger TASTE004/TASTE019, while editing the body of an old function does not.
        sig_code = """
            def legacy(
                a,
                *,
                b=1,
            ):
                return a + b
        """
        self.assertIn("TASTE004", self.codes("covey/inc_sig.py", sig_code, changed_lines={4}))
        self.assertNotIn("TASTE004", self.codes("covey/inc_sig.py", sig_code, changed_lines={6}))

        many_code = """
            def huge(
                a, b, c, d, e,
                f, g, h, i, j, k,
            ):
                return a
        """
        self.assertIn("TASTE019", self.codes("covey/inc_many.py", many_code, changed_lines={3}))
        self.assertNotIn("TASTE019", self.codes("covey/inc_many.py", many_code, changed_lines={5}))

        # Multiline BoolOp continuation line triggers TASTE002.
        self.assertIn("TASTE002", self.codes("covey/inc_or.py", """
            def f(d):
                return (
                    d.get("a")
                    or d.get("b")
                )
        """, changed_lines={4}))

        # Adding frozen=True decorator triggers TASTE003 on existing mutable field.
        self.assertIn("TASTE003", self.codes("covey/inc_dc.py", """
            from dataclasses import dataclass, field
            @dataclass(frozen=True)
            class Box:
                items: list[str] = field(default_factory=list)
        """, changed_lines={2}))

        # Multiline slice continuation line triggers TASTE017 when no truncation cue is present.
        self.assertIn("TASTE017", self.codes("covey/inc_slice.py", """
            def f(s):
                return s[
                    :40
                ]
        """, changed_lines={3}))

    def test_diff_changes_catches_pure_deletion_and_reduced_helper_calls_without_false_positives(self):
        repo = self.tmp / "gitrepo"
        repo.mkdir()
        git_env = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com"}

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, env=git_env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        git("init", "-q")
        target = repo / "covey" / "sample.py"
        target.parent.mkdir(parents=True)
        target.write_text(textwrap.dedent("""
            def _tiny(x):
                return x + 1

            def _old_single(x):
                return x + 2

            def keep_old_silent():
                try:
                    return 1
                except Exception:
                    return None
                x = 1
                return x

            def logged_try(log):
                try:
                    return 1
                except Exception as exc:
                    log.warning("err: %s", exc)
                    return None

            def caller_a(v):
                return _tiny(v)

            def caller_b(v):
                return _tiny(v)

            def caller_old(v):
                return _old_single(v)
        """).lstrip("\n"), encoding="utf-8")
        git("add", "covey/sample.py")
        git("commit", "-q", "-m", "base")
        original = target.read_text(encoding="utf-8")

        # 1. Pure deletion of log.warning inside except -> TASTE001 on logged_try's except only.
        target.write_text(original.replace('        log.warning("err: %s", exc)\n', ""), encoding="utf-8")
        info = checker.diff_changes(repo, base="HEAD")[target]
        findings = checker.check_file(target, repo, changed_lines=info.lines,
                                      deletions=info.deletions, reduced_names=info.reduced_names)
        taste001_lines = [f.line for f in findings if f.code == "TASTE001"]
        self.assertEqual(taste001_lines, [18])
        self.assertNotIn("TASTE018", [f.code for f in findings])

        # 2. Pure deletion of `x = 1` immediately after old silent except does NOT trigger TASTE001.
        target.write_text(original.replace("    x = 1\n", ""), encoding="utf-8")
        info2 = checker.diff_changes(repo, base="HEAD")[target]
        findings2 = checker.check_file(target, repo, changed_lines=info2.lines,
                                       deletions=info2.deletions, reduced_names=info2.reduced_names)
        self.assertNotIn("TASTE001", [f.code for f in findings2])

        # 3. Pure deletion of second _tiny call triggers TASTE018 even though _tiny's definition lines are untouched.
        target.write_text(original.replace("def caller_b(v):\n    return _tiny(v)\n\n", ""), encoding="utf-8")
        info3 = checker.diff_changes(repo, base="HEAD")[target]
        findings3 = checker.check_file(target, repo, changed_lines=info3.lines,
                                       deletions=info3.deletions, reduced_names=info3.reduced_names)
        self.assertIn("TASTE018", [f.code for f in findings3])

        # 4. Rewriting second _tiny call away (modification hunk) also triggers TASTE018.
        target.write_text(original.replace("def caller_b(v):\n    return _tiny(v)", "def caller_b(v):\n    return v + 1"),
                          encoding="utf-8")
        info4 = checker.diff_changes(repo, base="HEAD")[target]
        findings4 = checker.check_file(target, repo, changed_lines=info4.lines,
                                       deletions=info4.deletions, reduced_names=info4.reduced_names)
        self.assertIn("TASTE018", [f.code for f in findings4])

        # 5. Moving the sole call of pre-existing _old_single (net delta == 0) does NOT falsely trigger TASTE018.
        target.write_text(original.replace("def caller_old(v):\n    return _old_single(v)",
                                           "def caller_old(v):\n    res = _old_single(v)\n    return res"),
                          encoding="utf-8")
        info5 = checker.diff_changes(repo, base="HEAD")[target]
        findings5 = checker.check_file(target, repo, changed_lines=info5.lines,
                                       deletions=info5.deletions, reduced_names=info5.reduced_names)
        self.assertNotIn("TASTE018", [f.code for f in findings5])

    def test_diff_changes_avoids_deleted_file_bleed_nested_sibling_and_next_line_false_positives(self):
        repo = self.tmp / "gitrepo_edges"
        repo.mkdir()
        git_env = {"GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com"}

        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, env=git_env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        git("init", "-q")
        py_file = repo / "covey" / "a_mod.py"
        py_file.parent.mkdir(parents=True)
        py_file.write_text(textwrap.dedent("""
            def _keep_me(x):
                return x + 1

            def old_cases(d, flag, s):
                try:
                    return 1
                except Exception:
                    return None
                if flag:
                    nested = 1
                    return nested
                val = d.get("a") or d.get("b")
                drop_after_get = 1
                short = s[:40]
                drop_after_slice = 2
                return val or short or drop_after_get or drop_after_slice
        """).lstrip("\n"), encoding="utf-8")
        md_file = repo / "docs" / "z_note.md"
        md_file.parent.mkdir(parents=True)
        md_file.write_text("line1\n_keep_me\nline3\n", encoding="utf-8")
        git("add", "covey/a_mod.py", "docs/z_note.md")
        git("commit", "-q", "-m", "base")
        original = py_file.read_text(encoding="utf-8")

        # 1. Deleting an unrelated file (+++ /dev/null) after a modified .py file must NOT bleed
        # deletions or removed identifiers into the preceding .py file.
        py_file.write_text(original + "\n# trailing note\n", encoding="utf-8")
        md_file.unlink()
        changes = checker.diff_changes(repo, base="HEAD")
        info_bleed = changes[py_file]
        self.assertEqual(info_bleed.deletions, ())
        self.assertNotIn("_keep_me", info_bleed.reduced_names)
        findings_bleed = checker.check_file(py_file, repo, changed_lines=info_bleed.lines,
                                            deletions=info_bleed.deletions, reduced_names=info_bleed.reduced_names)
        self.assertEqual(findings_bleed, [])

        # Restore deleted doc before next checks.
        git("checkout", "--", "docs/z_note.md")

        # 2. Deleting a sibling multi-line block (inner lines indented deeper than except) right after
        # an untouched silent except must NOT falsely trigger TASTE001.
        py_file.write_text(original.replace("    if flag:\n        nested = 1\n        return nested\n", ""),
                           encoding="utf-8")
        info_sib = checker.diff_changes(repo, base="HEAD")[py_file]
        findings_sib = checker.check_file(py_file, repo, changed_lines=info_sib.lines,
                                          deletions=info_sib.deletions, reduced_names=info_sib.reduced_names)
        self.assertNotIn("TASTE001", [f.code for f in findings_sib])

        # 3. Deleting the line right after untouched TASTE002 / TASTE017 nodes (del_start == stop)
        # must NOT falsely flag those pre-existing nodes.
        py_file.write_text(
            original.replace("    drop_after_get = 1\n", "").replace("    drop_after_slice = 2\n", ""),
            encoding="utf-8",
        )
        info_next = checker.diff_changes(repo, base="HEAD")[py_file]
        findings_next = checker.check_file(py_file, repo, changed_lines=info_next.lines,
                                           deletions=info_next.deletions, reduced_names=info_next.reduced_names)
        self.assertNotIn("TASTE002", [f.code for f in findings_next])
        self.assertNotIn("TASTE017", [f.code for f in findings_next])


if __name__ == "__main__":
    unittest.main()
