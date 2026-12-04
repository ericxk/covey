"""Tests for scripts/code_taste_check.py calibrated AST rules."""
from __future__ import annotations

import importlib.util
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


if __name__ == "__main__":
    unittest.main()
