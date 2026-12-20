#!/usr/bin/env python3
"""Incremental coding-taste checker (standard library only).

    python3 -B scripts/code_taste_check.py --base origin/main   # diff against base ref (used by scripts/land.py)
    python3 -B scripts/code_taste_check.py --staged             # staged changes only
    python3 -B scripts/code_taste_check.py covey/               # scan specific paths

Calibrated rules:
- TASTE001 (error): unlogged silent ``except Exception`` swallowing without ``# noqa: BLE001`` (a body of only ``pass`` /
  ``return <constant>`` / ``name = <constant>``), and bare ``except:``, ``except BaseException`` or ``GeneratorExit``
  that neither re-raises, logs, writes a traceback nor hands the caught exception on
- TASTE002 (error): multi-alias ``x.get("a") or x.get("b")`` fallback (excluding ``os.environ`` / ``environ`` / ``env``)
- TASTE003 (error): ``@dataclass(frozen=True)`` with mutable ``list``/``dict`` field annotation or factory
- TASTE004 (warn): mechanical bare ``*,`` on a function with <= 3 parameters
- TASTE005 (error): runtime ``sys.path.insert`` / ``sys.path.append`` (exempting ``bin/``, ``scripts/``, ``core/extensions.py``)
- TASTE008 (warn): module top-level stub function (not class overrides) only passing or returning ``True`` or an empty
  value (``None`` / ``False`` / ``""`` / ``0`` / empty container), such as a switch left behind when its flag was
  removed; exempt are ``@abstractmethod`` / ``@overload``, the hooks an extension host looks up by name
  (``HOOK_NAMES``) and a function its own module uses as a value (registered in a table, passed as a callback) where
  no local of the same name (a parameter, an assignment) hides it, scoped as Python scopes it (``:=``, ``global``,
  ``nonlocal``, comprehensions and class bodies included; 3.12 type parameters not)
- TASTE010 (warn): class ``__init__`` or dataclass field taking an optional ``Callable`` hook (``Optional[...]`` or ``...|None``)
- TASTE017 (warn): unmarked slice truncation ``x[:N]`` (``N > 16``) without truncation cue (exempting ``cards/``), and
  a loop that drops an item over a limit with a bare ``if <size> > <limit>: continue`` in a function that neither
  counts nor marks what it skipped (``SKIP_CUES``: a whole piece of a name, a phrase, not 策略 or a docstring)
- TASTE018 (error): module top-level single-call <=3-line ``_private`` helper
- TASTE019 (error): module top-level function with >10 parameters
- TASTE020 (warn): a word list spelled as one string and split (``frozenset("a b c".split())``): write the literal
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PRUNE_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".claude", "build", "dist"})
# Pruned only at the repository root: the front end ``web/``, not the Python package ``covey/app/web/``.
ROOT_PRUNE_DIRS = frozenset({"web"})
# Module-level functions the extension host (covey/core/extensions.py) calls by name; returning a constant is their
# contract: features(app), models(), sources(environ), auto_mode().
HOOK_NAMES = frozenset({"features", "models", "sources", "auto_mode"})
# Catching these (or a bare ``except:``) and carrying on hides every error and a generator close. ``SystemExit`` is not
# here: catching it is how a caller keeps ``argparse`` or a ``raise SystemExit(...)`` from ending the process; nor is
# Ctrl-C (``KeyboardInterrupt``) in a command line.
SWALLOW_ALL = frozenset({"BaseException", "GeneratorExit"})
ENV_OWNERS = frozenset({"environ", "env"})
LOG_CALLS = frozenset({"log", "warn", "warning", "error", "exception", "critical", "debug", "info", "print", "record", "report", "notify"})
TRUNC_CUES = ("…", "...", "cut(", "safe_text(", "len(", "trunc", "clip(", "略")
# A loop's ``if <size> > <limit>: continue`` (TASTE017): what a size and a limit are called, matched against each piece
# of a snake_case or camelCase name (or a key such as ``item.get("size")``): ``st_size``, ``nbytes``, ``maxlen``,
# ``line_count``, ``capacity`` are; ``calendar``, ``account``, ``escape``, ``caption`` are not.
SIZE_PART = re.compile(r"[a-z]*(?:size|bytes|len|length|chars|lines)s?|(?:n|num)?(?:count|total)s?|counter")
LIMIT_PART = re.compile(r"(?:max|limit|budget|threshold)[a-z]*|[a-z]*(?:max|limit|budget|threshold)s?|caps?|capped|capacity")
# What in the function shows that it counts or marks what it skipped (SKIP_CUES): a piece of a name (SKIP_NAME), a
# name with SKIP_NAMES in it, a string that says so (SKIP_TEXT; an f-string read with ``{}`` for its values), or an
# ellipsis put in a list as the mark of the rest (``out + ["…"]``, ``out.append("…")``). Not 策略 or 忽略 (略), not a
# dropdown, not 还有 in a sentence without a number after it, and not the function's docstring.
SKIP_NAME = re.compile(r"(?:truncat|omit|skip|overflow)[a-z]*|drops?|dropped|dropping")
SKIP_NAMES = ("left_out", "has_more")
SKIP_TEXT = re.compile(r"\b(?:truncat\w*|omit\w*|skip\w*|drop(?:s|ped|ping)?|left out|overflow\w*|has_more)\b"
                       r"|省略|略去|略过|(?:还有|另有)\s*(?:\{|%|\d)", re.IGNORECASE)
ELLIPSES = ("…", "...", "⋯")
SKIP_CUES = (SKIP_NAME, SKIP_NAMES, SKIP_TEXT, ELLIPSES)
COMPREHENSIONS = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
SYS_PATH_EXEMPT = ("bin/", "scripts/", "covey/core/extensions.py")
SYS_PATH_EXEMPT_RE = re.compile(r"extensions/[^/]+/bin/.*")
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
IGNORE_RE = re.compile(r"#\s*taste:\s*ignore(?:\[([A-Z0-9,\s]+)\])?")


@dataclasses.dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    severity: str
    message: str


def _ignored(lines: list[str], lineno: int, code: str) -> bool:
    if lineno < 1 or lineno > len(lines):
        return False
    match = IGNORE_RE.search(lines[lineno - 1])
    if not match:
        return False
    if not match.group(1):
        return True
    return code in {item.strip() for item in match.group(1).split(",")}


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _is_env_target(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in ENV_OWNERS
    if isinstance(node, ast.Attribute):
        return node.attr in ENV_OWNERS
    return False


def _has_log_call(nodes: list[ast.stmt]) -> bool:
    for stmt in nodes:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Call):
                name = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                if name in LOG_CALLS or "log" in name.lower():
                    return True
    return False


def _is_constant_value(val: ast.AST | None) -> bool:
    """``None``, a literal, or an empty ``[]`` / ``{}`` / ``()`` / ``set()``-free literal container."""
    if val is None or isinstance(val, ast.Constant):
        return True
    return isinstance(val, (ast.List, ast.Dict, ast.Tuple, ast.Set)) and not (
        getattr(val, "elts", None) or getattr(val, "keys", None))


def _is_swallow_body(body: list[ast.stmt]) -> bool:
    if not body:
        return True
    for stmt in body:
        if isinstance(stmt, (ast.Pass, ast.Continue, ast.Break)):
            continue
        if isinstance(stmt, ast.Return) and _is_constant_value(stmt.value):
            continue
        if (isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets)
                and _is_constant_value(stmt.value)):
            continue
        return False
    return True


def _passes_it_on(node: ast.ExceptHandler) -> bool:
    """The handler re-raises, hands the caught exception on (``err_box[0] = exc``, ``f"{exc}"``) or writes a traceback."""
    for child in (c for stmt in node.body for c in ast.walk(stmt)):
        if isinstance(child, ast.Raise):
            return True
        if node.name and isinstance(child, ast.Name) and child.id == node.name:
            return True
        if isinstance(child, ast.Attribute) and isinstance(child.value, ast.Name) and child.value.id == "traceback":
            return True
    return False


def _is_frozen_dataclass(node: ast.ClassDef) -> bool:
    for dec in node.decorator_list:
        if isinstance(dec, ast.Call):
            name = dec.func.attr if isinstance(dec.func, ast.Attribute) else getattr(dec.func, "id", "")
            if name == "dataclass":
                for kw in dec.keywords:
                    if kw.arg == "frozen" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        return True
    return False


def _is_mutable_annotation(ann: ast.AST | None) -> bool:
    if isinstance(ann, ast.Name):
        return ann.id in ("list", "dict", "set", "List", "Dict", "Set")
    if isinstance(ann, ast.Subscript):
        return _is_mutable_annotation(ann.value)
    return False


def _is_mutable_factory(val: ast.AST | None) -> bool:
    if not isinstance(val, ast.Call):
        return False
    name = val.func.attr if isinstance(val.func, ast.Attribute) else getattr(val.func, "id", "")
    if name != "field":
        return False
    for kw in val.keywords:
        if kw.arg == "default_factory" and isinstance(kw.value, ast.Name) and kw.value.id in ("list", "dict", "set"):
            return True
    return False


def _contains_callable(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.Name):
        return ann.id == "Callable"
    if isinstance(ann, ast.Attribute):
        return ann.attr == "Callable"
    if isinstance(ann, ast.Subscript):
        return _contains_callable(ann.value) or _contains_callable(ann.slice)
    if isinstance(ann, ast.Tuple):
        return any(_contains_callable(e) for e in ann.elts)
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        return _contains_callable(ann.left) or _contains_callable(ann.right)
    return False


def _is_optional_callable(ann: ast.AST | None) -> bool:
    if ann is None:
        return False
    if isinstance(ann, ast.BinOp) and isinstance(ann.op, ast.BitOr):
        sides = (ann.left, ann.right)
        has_none = any(isinstance(s, ast.Constant) and s.value is None for s in sides)
        return has_none and any(_contains_callable(s) for s in sides)
    if isinstance(ann, ast.Subscript):
        base = ann.value.attr if isinstance(ann.value, ast.Attribute) else getattr(ann.value, "id", "")
        if base == "Optional":
            return _contains_callable(ann.slice)
        if base == "Union" and isinstance(ann.slice, ast.Tuple):
            has_none = any(isinstance(e, ast.Constant) and e.value is None for e in ann.slice.elts)
            return has_none and any(_contains_callable(e) for e in ann.slice.elts)
    return False


def _is_stub_body(body: list[ast.stmt]) -> bool:
    """Only ``pass`` or ``return`` of ``True`` or an empty value (``None``, ``False``, ``""``, ``0``, an empty container)
    after the docstring; a function returning a sentence or a number of its own carries content."""
    stmts = body
    if stmts and isinstance(stmts[0], ast.Expr) and isinstance(stmts[0].value, ast.Constant) and isinstance(stmts[0].value.value, str):
        stmts = stmts[1:]
    if len(stmts) != 1:
        return False
    only = stmts[0]
    if isinstance(only, ast.Pass):
        return True
    if not isinstance(only, ast.Return) or not _is_constant_value(only.value):
        return False
    return not isinstance(only.value, ast.Constant) or only.value.value is True or not only.value.value


def _has_abstract_or_overload(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for dec in node.decorator_list:
        name = dec.attr if isinstance(dec, ast.Attribute) else getattr(dec, "id", "")
        if name in ("overload", "abstractmethod"):
            return True
    return False


def _outer_parts(node: ast.AST) -> list[ast.AST]:
    """The parts of a def, class or lambda evaluated where it is defined: decorators, defaults, annotations, bases."""
    if isinstance(node, ast.ClassDef):
        return [*node.decorator_list, *node.bases, *node.keywords]
    a = node.args
    parts = [*a.defaults, *a.kw_defaults]
    if not isinstance(node, ast.Lambda):
        parts += [*node.decorator_list, node.returns,
                  *(arg.annotation for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if arg)]
    return [part for part in parts if part is not None]


def _own_names(scope: ast.AST) -> tuple[set[str], set[str]]:
    """(the names ``scope`` binds itself, the names it declares ``global``). ``scope``: a function, lambda, class body or
    comprehension. It binds its parameters and what it assigns, imports, defines, catches or captures in a ``match``,
    less what it declares ``global`` or ``nonlocal``; a ``:=`` in a comprehension it holds, or in the defaults and
    decorators of a def in it, binds here too (PEP 572). A comprehension binds its loop variables only; a bare
    annotation (``x: int``) binds nothing in a class body."""
    if isinstance(scope, COMPREHENSIONS):
        return {n.id for gen in scope.generators for n in ast.walk(gen.target)
                if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}, set()
    names: set[str] = set()
    if not isinstance(scope, ast.ClassDef):
        a = scope.args
        names.update(arg.arg for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if arg)
    declared: set[str] = set()
    global_: set[str] = set()
    stack: list[ast.AST] = list(scope.body) if isinstance(scope.body, list) else [scope.body]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            if not isinstance(node, ast.Lambda):
                names.add(node.name)
            stack.extend(_outer_parts(node))
            continue
        if isinstance(node, COMPREHENSIONS):  # Its loop variables are its own; the rest is read (or := bound) here.
            stack.extend(child for gen in node.generators for child in (gen.iter, *gen.ifs))
            stack.extend((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,))
            continue
        if isinstance(node, ast.AnnAssign) and node.value is None and isinstance(scope, ast.ClassDef):
            continue
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            declared.update(node.names)
            if isinstance(node, ast.Global):
                global_.update(node.names)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            names.add(node.name)
        elif isinstance(node, ast.MatchMapping) and node.rest:
            names.add(node.rest)
        stack.extend(ast.iter_child_nodes(node))
    return names - declared, global_


def _value_names(tree: ast.Module, called: set[int]) -> set[str]:
    """The names the module reads other than by calling them (a table entry, a callback), each only where no local of
    the function, lambda, class body or comprehension that reads it has that name: another function's parameter
    ``enabled`` is not the top-level ``enabled``. ``here``: the names local where a node is read; ``closure``: those a
    function nested there sees (a class body's own are not among them, a ``global`` declaration takes one out).
    Python 3.12 type parameters are not modelled."""
    found: set[str] = set()
    empty: frozenset[str] = frozenset()
    stack: list[tuple[ast.AST, frozenset[str], frozenset[str]]] = [(tree, empty, empty)]
    while stack:
        node, here, closure = stack.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and id(node) not in called and node.id not in here:
            found.add(node.id)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            stack.extend((child, here, closure) for child in _outer_parts(node))
            own, global_ = _own_names(node)
            inner = (closure - global_) | own
            # A class body reads its own names, but what is nested in it sees the enclosing function's only.
            within = closure if isinstance(node, ast.ClassDef) else inner
            stack.extend((child, inner, within) for child in (node.body if isinstance(node.body, list) else [node.body]))
        elif isinstance(node, COMPREHENSIONS):
            inner = closure | _own_names(node)[0]
            first = node.generators[0]
            stack.append((first.iter, here, closure))  # The outermost iterable is read where the comprehension is.
            rest = [first.target, *first.ifs, *node.generators[1:],
                    *((node.key, node.value) if isinstance(node, ast.DictComp) else (node.elt,))]
            stack.extend((child, inner, inner) for child in rest)
        else:
            stack.extend((child, here, closure) for child in ast.iter_child_nodes(node))
    return found


def _pieces(name: str) -> list[str]:
    """The lower-case pieces of a snake_case or camelCase name: ``st_size`` -> st, size; ``maxLen`` -> max, len."""
    return [part for part in re.split(r"[^a-z]+", re.sub(r"(?<=[a-z])(?=[A-Z])", "_", name).lower()) if part]


def _name_parts(expr: ast.AST) -> list[str]:
    """``_pieces`` of each name, attribute and string key in ``expr``."""
    found = []
    for node in ast.walk(expr):
        if isinstance(node, ast.Name):
            found += _pieces(node.id)
        elif isinstance(node, ast.Attribute):
            found += _pieces(node.attr)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found += _pieces(node.value)
    return found


def _over_limit(test: ast.AST) -> bool:
    """``test`` is true for an item whose size (``len(...)`` or a name with a SIZE_PART piece) is over a limit (a number
    of 100 or more, or a name with a LIMIT_PART piece): ``size > limit`` either way round, each pair of a chained
    comparison (``0 < size <= limit``) on its own, and under a ``not`` the other way (``not size <= limit``, ``not 0 <
    size <= limit``); ``not size > limit`` keeps the item, it does not drop it."""
    def size(expr):
        return ((isinstance(expr, ast.Call) and getattr(expr.func, "id", "") == "len")
                or any(SIZE_PART.fullmatch(part) for part in _name_parts(expr)))

    def limit(expr):
        if isinstance(expr, ast.Constant):
            return type(expr.value) is int and expr.value >= 100
        return any(LIMIT_PART.fullmatch(part) for part in _name_parts(expr))

    def over(left, op, right, negated):
        above, below = ((ast.Lt, ast.LtE), (ast.Gt, ast.GtE)) if negated else ((ast.Gt, ast.GtE), (ast.Lt, ast.LtE))
        return (isinstance(op, above) and size(left) and limit(right)) or (isinstance(op, below) and limit(left) and size(right))

    def holds(node, negated):
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return holds(node.operand, not negated)
        if isinstance(node, ast.Compare):
            sides = [node.left, *node.comparators]
            if any(over(sides[i], op, sides[i + 1], negated) for i, op in enumerate(node.ops)):
                return True
        return any(holds(child, negated) for child in ast.iter_child_nodes(node))

    return holds(test, False)


def _own_nodes(func: ast.FunctionDef | ast.AsyncFunctionDef):
    """The nodes of ``func``'s own body, not those of a function or class defined in it."""
    stack: list[ast.AST] = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _marks_skips(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """``func`` names or says what it skipped (SKIP_CUES) in its own body, its docstring left out."""
    first = func.body[0] if func.body else None
    doc = first.value if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) else None
    for node in _own_nodes(func):
        if node is doc:
            continue
        if isinstance(node, (ast.Name, ast.Attribute)):
            name = node.id if isinstance(node, ast.Name) else node.attr
            if any(cue in name.lower() for cue in SKIP_NAMES) or any(SKIP_NAME.fullmatch(part) for part in _pieces(name)):
                return True
        elif isinstance(node, ast.JoinedStr):
            if SKIP_TEXT.search("".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)):
                return True
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if SKIP_TEXT.search(node.value):
                return True
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Call)):
            items = node.elts if not isinstance(node, ast.Call) else (
                node.args if isinstance(node.func, ast.Attribute) and node.func.attr in ("append", "add", "insert") else ())
            if any(isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value.strip() in ELLIPSES
                   for item in items):
                return True
    return False


def _sig_end(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    if node.body and node.body[0].lineno > node.lineno:
        return node.body[0].lineno - 1
    return node.lineno


def check_file(path: Path, root: Path, changed_lines: set[int] | frozenset[int] | None = None,
               deletions: tuple[tuple[int, int, bool], ...] = (),
               reduced_names: set[str] | frozenset[str] = ()) -> list[Finding]:
    rel = _rel(path, root)
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    lines = source.splitlines()
    found: list[Finding] = []

    def emit(lineno: int, code: str, severity: str, message: str,
             end_lineno: int | None = None, extra_lines: set[int] | tuple[int, ...] = (),
             col_offset: int | None = None, force: bool = False) -> None:
        if changed_lines is not None and not force:
            stop = max(lineno, end_lineno or lineno)
            line_hit = (any(ln in changed_lines for ln in range(lineno, stop + 1))
                        or any(ln in changed_lines for ln in extra_lines))
            del_hit = False
            if not line_hit and deletions:
                for del_start, del_indent, has_dec in deletions:
                    if lineno <= del_start < stop:
                        del_hit = True
                        break
                    if col_offset is not None and del_start == stop and del_indent > col_offset:
                        del_hit = True
                        break
                    if has_dec and code == "TASTE008" and del_start == lineno - 1:
                        del_hit = True
                        break
            if not line_hit and not del_hit:
                return
        if _ignored(lines, lineno, code):
            return
        found.append(Finding(rel, lineno, code, severity, message))

    name_uses: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            name_uses[node.id] = name_uses.get(node.id, 0) + 1
        elif isinstance(node, ast.Attribute):
            name_uses[node.attr] = name_uses.get(node.attr, 0) + 1
    as_value = _value_names(tree, {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)})

    # Module top-level function checks: TASTE008, TASTE018, TASTE019.
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            n_params = len(args.posonlyargs) + len(args.args) + len(args.kwonlyargs)
            if n_params > 10:
                emit(node.lineno, "TASTE019", "error", f"top-level function '{node.name}' has {n_params} parameters (>10)",
                     end_lineno=_sig_end(node))
            if (not _has_abstract_or_overload(node) and node.name not in HOOK_NAMES and node.name not in as_value
                    and _is_stub_body(node.body)):
                emit(node.lineno, "TASTE008", "warning",
                     f"top-level stub function '{node.name}' only returns a constant or passes",
                     end_lineno=node.end_lineno, col_offset=node.col_offset)
            if node.name.startswith("_") and not node.name.startswith("__"):
                body = node.body
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) and isinstance(body[0].value.value, str):
                    body = body[1:]
                span = (body[-1].end_lineno - body[0].lineno + 1) if body else 0
                if 0 < span <= 3 and name_uses.get(node.name, 0) == 1:
                    emit(node.lineno, "TASTE018", "error", f"single-call <=3-line private helper '{node.name}' should be inlined",
                         end_lineno=node.end_lineno, col_offset=node.col_offset, force=(node.name in reduced_names))

    in_cards = "/cards/" in f"/{rel}" or rel.startswith("cards/")
    sys_path_exempt = (
        any(rel.startswith(prefix) or rel == prefix for prefix in SYS_PATH_EXEMPT)
        or SYS_PATH_EXEMPT_RE.fullmatch(rel) is not None
    )

    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler):
            line_text = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""
            if "noqa: BLE001" in line_text or _has_log_call(node.body):
                pass
            elif node.type is None or any(isinstance(t, ast.Name) and t.id in SWALLOW_ALL
                                          for t in (node.type.elts if isinstance(node.type, ast.Tuple) else [node.type])):
                if not _passes_it_on(node):
                    emit(node.lineno, "TASTE001", "error",
                         "bare except / except BaseException neither re-raises, logs nor passes the exception on",
                         end_lineno=node.end_lineno, col_offset=node.col_offset)
            elif isinstance(node.type, ast.Name) and node.type.id == "Exception" and _is_swallow_body(node.body):
                emit(node.lineno, "TASTE001", "error", "unlogged silent broad except Exception",
                     end_lineno=node.end_lineno, col_offset=node.col_offset)

        elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
            non_env_gets = sum(
                1 for v in node.values
                if isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                and v.func.attr == "get" and not _is_env_target(v.func.value)
            )
            if non_env_gets >= 2:
                emit(node.lineno, "TASTE002", "error", "multi-alias .get() or .get() fallback on non-env mapping",
                     end_lineno=node.end_lineno)

        elif isinstance(node, ast.ClassDef):
            if _is_frozen_dataclass(node):
                frozen_lines = {
                    ln for dec in node.decorator_list
                    for ln in range(dec.lineno, (dec.end_lineno or dec.lineno) + 1)
                }
                for stmt in node.body:
                    if isinstance(stmt, ast.AnnAssign) and (_is_mutable_annotation(stmt.annotation) or _is_mutable_factory(stmt.value)):
                        emit(stmt.lineno, "TASTE003", "error", "frozen dataclass has mutable list/dict/set field",
                             end_lineno=stmt.end_lineno, extra_lines=frozen_lines)
                    if isinstance(stmt, ast.AnnAssign) and _is_optional_callable(stmt.annotation):
                        emit(stmt.lineno, "TASTE010", "warning", "dataclass field holds optional Callable hook",
                             end_lineno=stmt.end_lineno)
            for stmt in node.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                    for arg in (*stmt.args.args[1:], *stmt.args.kwonlyargs):
                        if _is_optional_callable(arg.annotation):
                            emit(arg.lineno, "TASTE010", "warning", f"__init__ parameter '{arg.arg}' is an optional Callable hook",
                                 end_lineno=arg.end_lineno)

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            if args.kwonlyargs and args.vararg is None:
                regular = [a for a in (*args.posonlyargs, *args.args) if a.arg not in ("self", "cls")]
                total = len(regular) + len(args.kwonlyargs)
                if total <= 3:
                    emit(node.lineno, "TASTE004", "warning", f"bare '*' on '{node.name}' with only {total} parameters",
                         end_lineno=_sig_end(node))
            drops = [stmt for stmt in _own_nodes(node) if isinstance(stmt, ast.If) and not stmt.orelse
                     and all(isinstance(s, ast.Continue) for s in stmt.body) and _over_limit(stmt.test)]
            if drops and not _marks_skips(node):
                for stmt in drops:
                    emit(stmt.lineno, "TASTE017", "warning",
                         f"loop in '{node.name}' skips an item over a limit with a bare continue, nothing counted or marked",
                         end_lineno=stmt.end_lineno)

        elif isinstance(node, ast.Call):
            if (not sys_path_exempt and isinstance(node.func, ast.Attribute) and node.func.attr in ("insert", "append")
                    and isinstance(node.func.value, ast.Attribute) and node.func.value.attr == "path"
                    and isinstance(node.func.value.value, ast.Name) and node.func.value.value.id == "sys"):
                emit(node.lineno, "TASTE005", "error", "runtime sys.path mutation outside entrypoints",
                     end_lineno=node.end_lineno)
            words = node.args[0] if len(node.args) == 1 and not node.keywords else None
            if (isinstance(node.func, ast.Name) and node.func.id in ("set", "frozenset") and isinstance(words, ast.Call)
                    and isinstance(words.func, ast.Attribute) and words.func.attr == "split"
                    and isinstance(words.func.value, ast.Constant) and isinstance(words.func.value.value, str)):
                emit(node.lineno, "TASTE020", "warning", f"{node.func.id}() of a split string: write the words as a literal",
                     end_lineno=node.end_lineno)

        elif isinstance(node, ast.Subscript) and not in_cards and isinstance(node.slice, ast.Slice):
            sl = node.slice
            if sl.lower is None and isinstance(sl.upper, ast.Constant) and isinstance(sl.upper.value, int) and sl.upper.value > 16:
                stop = min(len(lines), node.end_lineno or node.lineno)
                span_text = "\n".join(lines[max(0, node.lineno - 1):stop])
                if not any(cue in span_text for cue in TRUNC_CUES):
                    emit(node.lineno, "TASTE017", "warning", f"slice [:{sl.upper.value}] without explicit truncation indicator",
                         end_lineno=node.end_lineno)

    return found


PRIVATE_NAME_RE = re.compile(r"\b(_[A-Za-z0-9_]+)\b")


@dataclasses.dataclass(frozen=True)
class DiffInfo:
    lines: frozenset[int]
    deletions: tuple[tuple[int, int, bool], ...]
    reduced_names: frozenset[str]


def diff_changes(root: Path, base: str = "", staged: bool = False) -> dict[Path, DiffInfo]:
    cmd = ["git", "diff", "--unified=0", "--no-color"]
    if staged:
        cmd.append("--cached")
    elif base:
        mb = subprocess.run(["git", "merge-base", base, "HEAD"], cwd=root, capture_output=True, text=True, check=False)
        ref = mb.stdout.strip() if mb.returncode == 0 and mb.stdout.strip() else base
        cmd.append(ref)
    done = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip() or f"git diff failed ({done.returncode})")
    changed: dict[Path, set[int]] = {}
    deletions: dict[Path, list[tuple[int, int, bool]]] = {}
    removed_names: dict[Path, dict[str, int]] = {}
    added_names: dict[Path, dict[str, int]] = {}
    current: Path | None = None
    pure_del = False
    del_start = 0
    del_indent = -1
    del_has_dec = False

    def flush_del() -> None:
        nonlocal pure_del, del_indent, del_has_dec
        if pure_del and current is not None:
            deletions.setdefault(current, []).append((del_start, del_indent, del_has_dec))
        pure_del = False
        del_indent = -1
        del_has_dec = False

    for line in done.stdout.splitlines():
        if line.startswith("diff --git "):
            flush_del()
            current = None
        elif line.startswith("+++ "):
            flush_del()
            if line.startswith("+++ b/"):
                rel = line[6:].strip()
                current = (root / rel) if rel.endswith(".py") else None
            else:
                current = None
        elif line.startswith("@@ ") and current is not None:
            flush_del()
            match = HUNK_RE.match(line)
            if not match:
                continue
            start = int(match.group(1))
            count = 1 if match.group(2) is None else int(match.group(2))
            if count > 0:
                changed.setdefault(current, set()).update(range(start, start + count))
            else:
                pure_del = True
                del_start = start
        elif current is not None and line.startswith("-") and not line.startswith("--- "):
            text = line[1:]
            bucket = removed_names.setdefault(current, {})
            for name in PRIVATE_NAME_RE.findall(text):
                if not name.startswith("__"):
                    bucket[name] = bucket.get(name, 0) + 1
            if pure_del:
                stripped = text.lstrip()
                if stripped and not stripped.startswith("#"):
                    if del_indent < 0:
                        del_indent = len(text) - len(stripped)
                    if stripped.startswith("@"):
                        del_has_dec = True
        elif current is not None and line.startswith("+") and not line.startswith("+++ "):
            text = line[1:]
            bucket = added_names.setdefault(current, {})
            for name in PRIVATE_NAME_RE.findall(text):
                if not name.startswith("__"):
                    bucket[name] = bucket.get(name, 0) + 1
    flush_del()

    result: dict[Path, DiffInfo] = {}
    for path in set(changed) | set(deletions) | set(removed_names):
        rem = removed_names.get(path, {})
        add = added_names.get(path, {})
        reduced = frozenset(name for name, count in rem.items() if count > add.get(name, 0))
        path_lines = frozenset(changed.get(path, ()))
        path_dels = tuple(deletions.get(path, ()))
        if path_lines or path_dels or reduced:
            result[path] = DiffInfo(lines=path_lines, deletions=path_dels, reduced_names=reduced)
    return result


def diff_changed_lines(root: Path, base: str = "", staged: bool = False) -> dict[Path, set[int]]:
    return {path: set(info.lines) for path, info in diff_changes(root, base=base, staged=staged).items() if info.lines}


def iter_python_files(targets: list[Path], root: Path) -> list[Path]:
    files: list[Path] = []
    for target in targets:
        if target.is_file() and target.suffix == ".py":
            files.append(target)
        elif target.is_dir():
            for dirpath, dirnames, filenames in os.walk(target):
                at_root = Path(dirpath).resolve() == root.resolve()
                dirnames[:] = sorted(d for d in dirnames
                                     if d not in PRUNE_DIRS and not (at_root and d in ROOT_PRUNE_DIRS))
                for name in sorted(filenames):
                    if name.endswith(".py"):
                        files.append(Path(dirpath) / name)
    return files


def is_test_path(path: Path, root: Path) -> bool:
    rel = _rel(path, root)
    parts = Path(rel).parts
    return "tests" in parts or path.name.startswith("test_")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Pure-stdlib incremental coding-taste checker")
    parser.add_argument("paths", nargs="*", help="Files or directories to scan (default: diff mode or covey/)")
    parser.add_argument("--base", default="", help="Check only added/modified lines against git ref (e.g. origin/main)")
    parser.add_argument("--staged", action="store_true", help="Check only staged lines")
    parser.add_argument("--include-tests", action="store_true", help="Also scan test files in diff mode")
    parser.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    root = Path.cwd().resolve()
    findings: list[Finding] = []
    if args.base or args.staged:
        changes = diff_changes(root, base=args.base, staged=args.staged)
        for path, info in sorted(changes.items()):
            if not path.is_file():
                continue
            if not args.include_tests and is_test_path(path, root):
                continue
            findings.extend(check_file(path, root, changed_lines=info.lines,
                                       deletions=info.deletions, reduced_names=info.reduced_names))
    else:
        targets = [Path(p) for p in args.paths] if args.paths else [root / "covey"]
        for path in iter_python_files(targets, root):
            if not args.paths and not args.include_tests and is_test_path(path, root):
                continue
            findings.extend(check_file(path, root))

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity != "error"]
    if args.json:
        print(json.dumps({
            "errors": len(errors),
            "warnings": len(warnings),
            "findings": [dataclasses.asdict(f) for f in findings],
        }, ensure_ascii=False, indent=1))
    else:
        for f in findings:
            print(f"{f.path}:{f.line}: [{f.severity}] {f.code} {f.message}")
        print(f"code_taste_check: {len(errors)} error(s), {len(warnings)} warning(s)")
    if errors or (args.strict and warnings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
