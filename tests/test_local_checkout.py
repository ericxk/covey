"""tests/support/checkout.py: the copy the tests start the checkout's scripts from, that a deploy check's processes open
nothing in the checkout, and that no test starts its scripts from there."""

import ast
from dataclasses import dataclass, field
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

SUBPROCESS_CALLS = {"run", "Popen", "check_output", "check_call", "call"}
ASYNC_CALLS = {"create_subprocess_exec", "create_subprocess_shell"}
SHIM_BUILDERS = {"ensure_shim", "shim_text", "search_shim_text", "git_shim_text", "danger_shim_text"}
INTERPRETERS = {"bash", "sh", "python", "python3"}
WRAPPERS = {"env", "timeout"}
DICT_CMD_KEYS = {"command", "cmd", "argv"}
IMPORTED_PATHS = {"REPO": "root", "TESTS": "tests", "BIN_DIR": "script"}
CHECKOUT_KINDS = ("root", "tests", "other", "file", "script")

# On a child's PYTHONPATH: each file it opens, as it named it.
OPENS = """\
import os, sys
log = os.open(os.environ["OPENS_LOG"], os.O_WRONLY | os.O_APPEND | os.O_CREAT)
def audited(event, arguments):
    if event == "open" and isinstance(arguments[0], str):
        os.write(log, (os.path.abspath(arguments[0]) + "\\n").encode())
sys.addaudithook(audited)
"""


@dataclass
class Scope:
    """What names are bound to checkout paths, literal strings, or process-spawning imports at this point in a scope."""

    bound: dict = field(default_factory=lambda: {"REPO": "root", "__file__": "file"})
    strings: dict = field(default_factory=dict)
    sub_mods: set = field(default_factory=lambda: {"subprocess"})
    sub_funcs: set = field(default_factory=set)
    async_mods: set = field(default_factory=lambda: {"asyncio"})
    async_funcs: dict = field(default_factory=dict)

    def copy(self) -> "Scope":
        return Scope(dict(self.bound), dict(self.strings), set(self.sub_mods), set(self.sub_funcs),
                     set(self.async_mods), dict(self.async_funcs))

    def drop(self, names) -> None:
        for name in names:
            self.bound.pop(name, None)
            self.strings.pop(name, None)
            self.sub_mods.discard(name)
            self.sub_funcs.discard(name)
            self.async_mods.discard(name)
            self.async_funcs.pop(name, None)


def step_parent(kind):
    if kind == "file":
        return "tests"
    if kind in ("tests", "other", "script"):
        return "root"
    return None


def join_segment(kind, text):
    if kind not in CHECKOUT_KINDS:
        return None
    for part in (p for p in text.split("/") if p not in ("", ".")):
        if part == "..":
            kind = step_parent(kind)
            if kind is None:
                return None
        elif kind == "root":
            kind = "script" if part in ("bin", "scripts") else "other"
        elif kind != "script":
            kind = "other"
    return kind


def const_str(node, scope):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return scope.strings.get(node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
        return scope.strings.get(f"self.{node.attr}")
    return None


def is_rel_script(text):
    if not text or "\n" in text or text.startswith("/"):
        return False
    parts = [p for p in text.split("/") if p not in ("", ".")]
    return len(parts) >= 2 and parts[0] in ("bin", "scripts")


def _join_args(kind, args, scope):
    for arg in args:
        seg = const_str(arg, scope)
        if seg is not None:
            kind = join_segment(kind, seg)
        elif kind != "script":
            kind = "other" if kind in CHECKOUT_KINDS else None
    return kind


def _joined_str_kind(node, scope):
    best = None
    values = node.values
    for idx, part in enumerate(values):
        if not isinstance(part, ast.FormattedValue):
            continue
        kind = path_kind(part.value, scope)
        if kind == "script":
            return "script"
        if kind not in CHECKOUT_KINDS:
            continue
        tail = ""
        for nxt in values[idx + 1:]:
            if isinstance(nxt, ast.Constant) and isinstance(nxt.value, str):
                chunk = nxt.value
            elif isinstance(nxt, ast.FormattedValue):
                chunk = const_str(nxt.value, scope)
                if chunk is None:
                    break
            else:
                break
            if not chunk:
                continue
            if chunk[0].isspace():
                break
            piece = chunk.split()[0]
            tail += piece
            if len(piece) < len(chunk):
                break
        resolved = join_segment(kind, tail) if tail else kind
        if resolved == "script":
            return "script"
        if resolved is not None:
            best = resolved
    has_space = any(isinstance(p, ast.Constant) and isinstance(p.value, str) and any(c.isspace() for c in p.value)
                    for p in values)
    return best if best is not None and not has_space else None


def path_kind(node, scope):
    """Classify an expression relative to the checkout: ``script`` (bin/ or scripts/), ``script_list`` (a command list
    with one), ``root``, ``tests``, ``file``, ``other``, or None."""
    if isinstance(node, ast.Name):
        return scope.bound.get(node.id)
    if isinstance(node, ast.Attribute):
        if node.attr == "parent":
            return step_parent(path_kind(node.value, scope))
        if node.attr in ("name", "stem", "suffix", "suffixes"):
            return None
        if isinstance(node.value, ast.Name):
            return scope.bound.get(f"{node.value.id}.{node.attr}")
        return None
    if isinstance(node, ast.Subscript):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "parents" \
                and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, int):
            base, idx = path_kind(node.value.value, scope), node.slice.value
            if base == "file":
                return "tests" if idx == 0 else ("root" if idx in (1, 2) else None)
            if base in ("tests", "other", "script"):
                return "root" if idx == 0 else None
        return None
    if isinstance(node, ast.BinOp):
        left = path_kind(node.left, scope)
        if isinstance(node.op, ast.Div):
            return _join_args(left, [node.right], scope) if left in CHECKOUT_KINDS else None
        if isinstance(node.op, ast.Add):
            if left == "script_list" or path_kind(node.right, scope) == "script_list":
                return "script_list"
            return _join_args(left, [node.right], scope) if left in CHECKOUT_KINDS else None
        return None
    if isinstance(node, ast.JoinedStr):
        return _joined_str_kind(node, scope)
    if isinstance(node, ast.Call):
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr == "relative_to":
                return None
            if func.attr in ("resolve", "absolute", "as_posix"):
                return path_kind(func.value, scope)
            if func.attr == "joinpath":
                return _join_args(path_kind(func.value, scope), node.args, scope)
            name = func.attr
        elif isinstance(func, ast.Name):
            name = func.id
        else:
            return None
        if name in ("str", "Path", "fspath", "join") and node.args:
            return _join_args(path_kind(node.args[0], scope), node.args[1:], scope)
        return None
    if isinstance(node, (ast.List, ast.Tuple)):
        return "script_list" if command_starts_script(node.elts, scope, cwd_root=False) else None
    return None


def command_starts_script(elts, scope, *, cwd_root):
    if not elts:
        return False
    first = elts[0].value if isinstance(elts[0], ast.Starred) else elts[0]
    if path_kind(first, scope) in ("script", "script_list"):
        return True
    first_str = const_str(first, scope)
    shell_cmd = False
    if first_str is not None:
        if cwd_root and is_rel_script(first_str):
            return True
        base = os.path.basename(first_str)
        if base in ("bash", "sh"):
            shell_cmd = True
        elif base not in INTERPRETERS and not base.startswith("python") and base not in WRAPPERS:
            return False
    for idx, elt in enumerate(elts[1:], start=1):
        val = elt.value if isinstance(elt, ast.Starred) else elt
        text = const_str(val, scope)
        if text in ("-m", "--"):
            return False
        if text == "-c":
            if shell_cmd and idx + 1 < len(elts):
                nxt = elts[idx + 1]
                nxt_val = nxt.value if isinstance(nxt, ast.Starred) else nxt
                if path_kind(nxt_val, scope) in ("script", "script_list"):
                    return True
                nxt_text = const_str(nxt_val, scope)
                if cwd_root and nxt_text and any(is_rel_script(tok) for tok in nxt_text.split()):
                    return True
            return False
        if path_kind(val, scope) in ("script", "script_list"):
            return True
        if cwd_root and text is not None and is_rel_script(text):
            return True
    return False


def _arg_names(args):
    names = [a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    if args.vararg:
        names.append(args.vararg.arg)
    if args.kwarg:
        names.append(args.kwarg.arg)
    return names


def _target_names(target):
    if isinstance(target, ast.Name):
        return [target.id]
    if isinstance(target, (ast.Tuple, ast.List)):
        found = []
        for elt in target.elts:
            found.extend(_target_names(elt))
        return found
    return []


def _call_starts(node, scope):
    func = node.func
    call_kind = None
    if isinstance(func, ast.Attribute):
        if func.attr in SUBPROCESS_CALLS and isinstance(func.value, ast.Name) and func.value.id in scope.sub_mods:
            call_kind = "subprocess"
        elif func.attr in ASYNC_CALLS and isinstance(func.value, ast.Name) and func.value.id in scope.async_mods:
            call_kind = func.attr
        elif func.attr in SHIM_BUILDERS:
            call_kind = f"shim:{func.attr}"
    elif isinstance(func, ast.Name):
        if func.id in scope.sub_funcs:
            call_kind = "subprocess"
        elif func.id in scope.async_funcs:
            call_kind = scope.async_funcs[func.id]
        elif func.id in SHIM_BUILDERS:
            call_kind = f"shim:{func.id}"
    if call_kind is None:
        return False

    kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg is not None}
    if call_kind.startswith("shim:"):
        builder = call_kind.split(":", 1)[1]
        if builder == "ensure_shim":
            if "tool_bin" in kw_map:
                return path_kind(kw_map["tool_bin"], scope) == "script"
            return not any(kw.arg is None for kw in node.keywords)
        target = kw_map.get("tool_bin") or (node.args[0] if node.args else None)
        return target is not None and path_kind(target, scope) == "script"

    cwd_root = "cwd" in kw_map and path_kind(kw_map["cwd"], scope) == "root"
    if call_kind == "create_subprocess_exec":
        return command_starts_script(node.args, scope, cwd_root=cwd_root)
    cmd = kw_map.get("args") or (node.args[0] if node.args else None)
    if cmd is None:
        return False
    if isinstance(cmd, (ast.List, ast.Tuple)):
        return command_starts_script(cmd.elts, scope, cwd_root=cwd_root)
    if path_kind(cmd, scope) in ("script", "script_list"):
        return True
    cmd_str = const_str(cmd, scope)
    return bool(cwd_root and cmd_str and any(is_rel_script(tok) for tok in cmd_str.split()))


def _dict_starts(node, scope):
    items = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and isinstance(k.value, str)}
    for key in DICT_CMD_KEYS:
        if key not in items:
            continue
        val = items[key]
        if isinstance(val, (ast.List, ast.Tuple)):
            if command_starts_script(val.elts, scope, cwd_root=False):
                return True
        elif path_kind(val, scope) in ("script", "script_list"):
            return True
        elif "args" in items and isinstance(items["args"], (ast.List, ast.Tuple)):
            if command_starts_script([val, *items["args"].elts], scope, cwd_root=False):
                return True
    return False


def starts_in_expr(expr, scope):
    if isinstance(expr, ast.Lambda):
        inner = scope.copy()
        inner.drop(_arg_names(expr.args))
        return starts_in_expr(expr.body, inner)
    if isinstance(expr, ast.Call) and _call_starts(expr, scope):
        return True
    if isinstance(expr, ast.Dict) and _dict_starts(expr, scope):
        return True
    return any(starts_in_expr(child, scope) for child in ast.iter_child_nodes(expr))


def _bind_target(target, value, scope, record_self=None):
    if isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) \
            and len(target.elts) == len(value.elts):
        for t_elt, v_elt in zip(target.elts, value.elts):
            _bind_target(t_elt, v_elt, scope, record_self)
        return
    if isinstance(target, ast.Name):
        key = target.id
    elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self":
        key = f"self.{target.attr}"
    else:
        return
    kind = path_kind(value, scope)
    if kind is not None:
        scope.bound[key] = kind
    else:
        scope.bound.pop(key, None)
    text = const_str(value, scope)
    if text is not None:
        scope.strings[key] = text
    else:
        scope.strings.pop(key, None)
    if record_self is not None and key.startswith("self."):
        if kind is not None:
            record_self.bound[key] = kind
        else:
            record_self.bound.pop(key, None)
        if text is not None:
            record_self.strings[key] = text
        else:
            record_self.strings.pop(key, None)


def _apply_import(stmt, scope):
    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            local = alias.asname or alias.name.split(".")[0]
            if alias.name == "subprocess":
                scope.sub_mods.add(local)
            elif alias.name == "asyncio":
                scope.async_mods.add(local)
            elif alias.name == "support":
                scope.bound[f"{local}.REPO"] = "root"
                scope.bound[f"{local}.TESTS"] = "tests"
        return
    mod = stmt.module or ""
    for alias in stmt.names:
        if alias.name == "*":
            continue
        local = alias.asname or alias.name
        if mod == "subprocess" and alias.name in SUBPROCESS_CALLS:
            scope.sub_funcs.add(local)
        elif mod == "asyncio" and alias.name in ASYNC_CALLS:
            scope.async_funcs[local] = alias.name
        elif alias.name in IMPORTED_PATHS and (mod in ("support", "covey.core.paths") or mod.endswith(".support")):
            scope.bound[local] = IMPORTED_PATHS[alias.name]


def _scan_class(stmt, scope):
    cls_scope = scope.copy()
    methods = []
    for item in stmt.body:
        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
            methods.append(item)
        elif isinstance(item, ast.Assign):
            if starts_in_expr(item.value, cls_scope):
                return True
            for target in item.targets:
                _bind_target(target, item.value, cls_scope)
                if isinstance(target, ast.Name):
                    if target.id in cls_scope.bound:
                        cls_scope.bound[f"self.{target.id}"] = cls_scope.bound[target.id]
                    if target.id in cls_scope.strings:
                        cls_scope.strings[f"self.{target.id}"] = cls_scope.strings[target.id]
        elif isinstance(item, ast.AnnAssign) and item.value is not None:
            if starts_in_expr(item.value, cls_scope):
                return True
            _bind_target(item.target, item.value, cls_scope)
            if isinstance(item.target, ast.Name):
                if item.target.id in cls_scope.bound:
                    cls_scope.bound[f"self.{item.target.id}"] = cls_scope.bound[item.target.id]
                if item.target.id in cls_scope.strings:
                    cls_scope.strings[f"self.{item.target.id}"] = cls_scope.strings[item.target.id]

    setup_self = Scope({}, {}, set(), set(), set(), {})
    for method in methods:
        if method.name in ("setUp", "setUpClass", "__init__"):
            fn_scope = cls_scope.copy()
            fn_scope.drop(_arg_names(method.args))
            if _scan_stmts(method.body, fn_scope, record_self=setup_self):
                return True
    cls_scope.bound.update(setup_self.bound)
    cls_scope.strings.update(setup_self.strings)
    for method in methods:
        if method.name in ("setUp", "setUpClass", "__init__"):
            continue
        fn_scope = cls_scope.copy()
        fn_scope.drop(_arg_names(method.args))
        if _scan_stmts(method.body, fn_scope):
            return True
    return False


def _scan_stmts(stmts, scope, *, record_self=None):
    scope = scope.copy()
    for stmt in stmts:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            _apply_import(stmt, scope)
        elif isinstance(stmt, ast.Assign):
            if starts_in_expr(stmt.value, scope):
                return True
            for target in stmt.targets:
                _bind_target(target, stmt.value, scope, record_self)
        elif isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                if starts_in_expr(stmt.value, scope):
                    return True
                _bind_target(stmt.target, stmt.value, scope, record_self)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_scope = scope.copy()
            fn_scope.drop(_arg_names(stmt.args))
            if _scan_stmts(stmt.body, fn_scope):
                return True
        elif isinstance(stmt, ast.ClassDef):
            if _scan_class(stmt, scope):
                return True
        else:
            if isinstance(stmt, (ast.For, ast.AsyncFor)):
                if starts_in_expr(stmt.iter, scope):
                    return True
                body_scope = scope.copy()
                body_scope.drop(_target_names(stmt.target))
                if _scan_stmts(stmt.body, body_scope, record_self=record_self) \
                        or _scan_stmts(stmt.orelse, scope, record_self=record_self):
                    return True
                continue
            if isinstance(stmt, (ast.With, ast.AsyncWith)):
                body_scope = scope.copy()
                for item in stmt.items:
                    if starts_in_expr(item.context_expr, body_scope):
                        return True
                    if item.optional_vars is not None:
                        body_scope.drop(_target_names(item.optional_vars))
                if _scan_stmts(stmt.body, body_scope, record_self=record_self):
                    return True
                continue
            for _name, value in ast.iter_fields(stmt):
                if isinstance(value, ast.AST) and not isinstance(value, ast.stmt):
                    if starts_in_expr(value, scope):
                        return True
                elif isinstance(value, list):
                    if value and isinstance(value[0], ast.stmt):
                        if _scan_stmts(value, scope, record_self=record_self):
                            return True
                    else:
                        for item in value:
                            if isinstance(item, ast.excepthandler):
                                handler_scope = scope.copy()
                                if item.name:
                                    handler_scope.drop([item.name])
                                if _scan_stmts(item.body, handler_scope, record_self=record_self):
                                    return True
                            elif isinstance(item, ast.AST) and starts_in_expr(item, scope):
                                return True
    return False


def starts_the_checkouts_scripts(source):
    """Whether a test module starts one: via subprocess/asyncio, a command dict handed to the code under test, or a
    shim builder pointed at the checkout's bin/."""
    return _scan_stmts(ast.parse(source).body, Scope())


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
                ('server = {"command": sys.executable, "args": ["-B", str(REPO / "bin/covey_mcp_tap.py"), "--", "/opt/s.py"]}\n', True),
                ('config = {"command": [sys.executable, "-B", str(REPO / "bin/covey_service.py"), "run"]}\n', True),
                # Import aliases, cwd=REPO with relative paths, f-strings / concatenation, and shim builders.
                ('from support import REPO as ROOT\nsubprocess.run(["bash", str(ROOT / "scripts/bootstrap_harness_bridge.sh")])\n', True),
                ('from support import TESTS\nsubprocess.run([sys.executable, str(TESTS.parent / "bin/covey_bg.py")])\n', True),
                ('subprocess.run([sys.executable, "-B", "bin/covey_bg.py"], cwd=REPO)\n', True),
                ('subprocess.run([sys.executable, "-B", "scripts/code_taste_check.py"], cwd=REPO)\n', True),
                ('subprocess.run([sys.executable, f"{REPO}/bin/covey_bg.py"])\n', True),
                ('subprocess.run([sys.executable, str(REPO) + "/bin/covey_bg.py"])\n', True),
                ('subprocess.run(f"bash {REPO}/scripts/upgrade.sh", shell=True)\n', True),
                ('from subprocess import run\nrun([sys.executable, str(REPO / "bin/covey_bg.py")])\n', True),
                ('import subprocess as sp\nsp.run([sys.executable, str(REPO / "bin/covey_bg.py")])\n', True),
                ('async def f():\n    await asyncio.create_subprocess_exec(sys.executable, str(REPO / "bin/covey_bg.py"))\n', True),
                ('class T:\n    def setUp(self):\n        self.script = REPO / "bin/covey_bg.py"\n'
                 '    def test_x(self):\n        subprocess.run([sys.executable, str(self.script)])\n', True),
                ('script, _ = REPO / "bin/covey_bg.py", 1\nsubprocess.run([sys.executable, str(script)])\n', True),
                ('SHIM_BIN = Path(__file__).resolve().parents[1] / "bin"\nhome.ensure_shim(data, tool_bin=SHIM_BIN)\n', True),
                ('home.ensure_shim(data)\n', True),
                ('shim.write_text(home.git_shim_text(REPO / "bin"))\n', True),
                ('shim.write_text(home.search_shim_text(tool_bin=REPO / "bin"))\n', True),
                ('shim.write_text(home.danger_shim_text(REPO / "bin"))\n', True),
                ('shim.write_text(home.shim_text(REPO / "bin"))\n', True),
                # Safe uses that must not be rejected.
                ('subprocess.run([python, str(local_checkout() / "bin" / "covey_bg.py")])\n', False),
                ('BG = REPO / "bin/covey_bg.py"\nsubprocess.run([python, str(local_checkout() / BG.relative_to(REPO))])\n', False),
                ('BIN = REPO / "bin"\nsubprocess.run(["git", "status"], cwd=REPO)\n', False),
                ('text = (REPO / "scripts/upgrade.sh").read_text()\nsubprocess.run(["bash", "-c", text])\n', False),
                ('def one():\n    entry = REPO / "bin/covey_bg.py"\ndef other(entry):\n    subprocess.run([python, entry])\n', False),
                ('home.ensure_shim(data, tool_bin=local_checkout() / "bin")\n', False),
                ('shim.write_text(home.git_shim_text(local_checkout() / "bin"))\n', False),
                ('shim.write_text(home.git_shim_text())\n', False),
                ('self.assertEqual(build_cmd(REPO), [sys.executable, "-B", str(REPO / "bin/covey_bridge.py")])\n', False),
                ('popen.assert_called_once_with([sys.executable, "-B", str(REPO / "bin/covey_state.py")])\n', False),
                ('subprocess.run(["git", "log", "-n", "1", str(REPO / "scripts/upgrade.sh")])\n', False),
                ('subprocess.run([sys.executable, "-m", "py_compile", str(REPO / "bin/covey_bg.py")])\n', False),
                ('SCRIPT = REPO / "scripts/foo.py"\ndef f():\n    SCRIPT = local_checkout() / "scripts/foo.py"\n'
                 '    subprocess.run([sys.executable, str(SCRIPT)])\n', False),
                ('SCRIPT = REPO / "scripts/foo.py"\ndef run_any(SCRIPT):\n    subprocess.run([sys.executable, SCRIPT])\n', False),
                ('cmd = [sys.executable, "--cwd", str(REPO)]\nsubprocess.run(cmd + ["scripts"])\n', False),
                ('doc = REPO / "docs" / "scripts"\nsubprocess.run(["git", "ls-files", str(doc)])\n', False),
                ('HERE = Path(__file__).parent\nfixture = HERE / "fixtures" / "bin" / "tool.py"\n'
                 'subprocess.run([sys.executable, str(fixture)])\n', False)):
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
