"""The scan behind tests/test_structure.py RoutedFileTest: each filesystem call of Covey's code on a path a DB-mode state
directory keeps as a database row (core/state_codecs.py allowlist), the path seen through module constants, functions
returning a path and ``self`` attributes of any module, unless a routing answer guards the call (``if is_db_mode(...)``,
``handled, raw = read_routed_json(p)`` ...). tests/support/state_db.py DiskGuard checks the same calls as the DB-mode tests
run them; READERS names the functions both let be.

``routed`` is passed in (it classifies a shape with core/state_codecs.py), so this module has no covey import of its own.
"""
from __future__ import annotations

import ast
from operator import attrgetter

# Functions of Covey's (path under covey/, name) that touch such a path on purpose, and why: one a scan or DiskGuard finds
# goes here only with a reason the path is not the state directory's row.
READERS = {
    ("core/migrate.py", "_desk_topics"): "older releases' front-desk registry: files without .json, never imported",
    ("core/bg.py", "scan_turn_bg"): "runs/<key>/bg, the turn's own folder: not the state directory's bg/",
    ("service/memguard.py", "Guard._lookup_attribution_files"):
        "runs/<key>/bg, the turn's own folder: not the state directory's bg/",
    ("core/topic_repos.py", "_requests_file"): "runs/<key>/repos.json, the turn's request: not the state directory's",
    ("core/maintenance_rules.py", "TrackSessions.select"):
        "CLAUDE_CONFIG_DIR/projects, Claude Code's transcripts: not the state directory's projects/",
    ("core/turn_index.py", "Index._disk_listed"):
        "reconcile's file-mode half only: in DB mode it lists the turns table (_db_listed)",
}
ROUTED_PATH_CALLS = frozenset({"exists", "is_file", "is_dir", "read_text", "read_bytes", "write_text", "write_bytes", "unlink",
                               "stat", "lstat", "open", "iterdir", "glob", "rglob", "touch", "chmod", "rename", "replace"})
ROUTED_OS_CALLS = frozenset({"open", "stat", "lstat", "scandir", "listdir", "unlink", "remove", "replace", "rename", "chmod",
                             "utime"})
# Calls answering whether a path is a database row (or doing the routed half and saying whether they did): a bare
# filesystem call under such an answer is the file-mode half of the same step.
# Routing answers by how they say "not a database row": False (TRUTHY), None (NONE_ONLY), or the first of a
# ``(handled, value)`` pair unpacked into a name (PAIRS); a bare call is the file half only on that side of the answer.
TRUTHY = frozenset({"is_db_mode", "is_routed", "route_path", "route_directory", "find_db_state_root",
                    "write_routed_json", "write_routed_text", "delete_routed_path", "append_routed_jsonl"})
# Mode answers return the non-empty string "db"/"file", which is always truthy: a bare ``if not mode_of(p):`` is a dead
# branch and must NOT be accepted as a routing guard. Only an explicit comparison with "db"/"file" says which backend.
MODE_STRINGS = frozenset({"recent_mode_of", "mode_of"})
MODE_VALUES = frozenset({"db", "file"})
NONE_ONLY = frozenset({"routed_path_exists", "list_routed_directory", "fields_of_routed_directory"})
PAIRS = frozenset({"read_routed_json", "read_routed_text", "claim_routed_once"})
ROUTING_TESTS = TRUTHY | MODE_STRINGS | NONE_ONLY | PAIRS
ROUTING_MODULES = frozenset({"covey.core.state_router", "covey.core.state_adapter"})

# Module functions whose arguments are files: dotted name -> the positions of those arguments (both ends of a move).
ROUTED_FUNCTION_CALLS = {
    **{f"os.{name}": (0,) for name in ROUTED_OS_CALLS - {"replace", "rename"}},
    "os.replace": (0, 1), "os.rename": (0, 1),
    **{f"os.path.{name}": (0,) for name in ("exists", "lexists", "isfile", "isdir", "getmtime", "getsize")},
    "shutil.copy": (0, 1), "shutil.copy2": (0, 1), "shutil.copyfile": (0, 1), "shutil.copytree": (0, 1),
    "shutil.move": (0, 1), "shutil.rmtree": (0,), "glob.glob": (0,), "glob.iglob": (0,), "open": (0,),
}
PATH_WRAPPERS = frozenset({"Path", "pathlib.Path", "PurePath", "str", "os.fspath", "os.path.abspath", "os.path.normpath",
                           "os.path.realpath", "os.path.expanduser", "os.path.join"})
LOOP_WRAPPERS = frozenset({"sorted", "list", "tuple", "reversed", "set"})
# Record fields holding a state path (a turn's ``checkpoint_path``): ``job.checkpoint_path`` is that file whatever ``job`` is.
ROUTED_FIELDS = {"checkpoint_path": "^/checkpoints/x.json"}


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _key(node) -> str:
    """What a path expression names, ``Path(p)`` and ``str(p)`` as ``p``."""
    while isinstance(node, ast.Call) and _dotted(node.func) in PATH_WRAPPERS and len(node.args) == 1:
        node = node.args[0]
    return ast.dump(node)


def _mentions(node, defs: dict, seen: set) -> set:
    """The keys of ``node`` and its parts, through what local names are set to (``path = folder / name``)."""
    keys = set()
    for sub in ast.walk(node):
        keys.add(_key(sub))
        if isinstance(sub, ast.Name) and sub.id in defs and sub.id not in seen:
            seen.add(sub.id)
            for value in defs[sub.id]:
                keys |= _mentions(value, defs, seen)
    return keys


def _own_nodes(function):
    """The nodes of ``function`` outside the functions and classes nested in it."""
    todo = list(ast.iter_child_nodes(function))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            todo.extend(ast.iter_child_nodes(node))


def _exits(body) -> bool:
    return bool(body) and isinstance(body[-1], (ast.Return, ast.Raise, ast.Continue, ast.Break))


class _Settled(dict):
    """A class's ``self`` attributes while they are being worked out: those set to one shape so far."""

    def __init__(self, seen):
        super().__init__()
        self.seen = seen

    def get(self, attr, default=None):
        shapes = self.seen.get(attr, ())
        return next(iter(shapes)) if len(shapes) == 1 else default


class Module:
    """One module's imports, module-level names, functions (``f`` and ``Class.method``) and classes."""

    def __init__(self, name: str, rel: str, tree: ast.Module):
        self.name, self.rel, self.tree = name, rel, tree
        self.modules: dict[str, str] = {}  # local alias -> module (``from covey.core import memstore`` too)
        self.members: dict[str, tuple[str, str]] = {}  # local name -> (module, name) of ``from m import name``
        self.values: dict[str, ast.expr] = {}  # module-level ``NAME = value``
        self.functions: dict[str, tuple[str | None, ast.AST]] = {}
        package = name.rsplit(".", 1)[0]
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.modules[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    kept = package.split(".")[:len(package.split(".")) - node.level + 1]
                    base = ".".join(kept + ([base] if base else []))
                for alias in node.names:
                    self.members[alias.asname or alias.name] = (base, alias.name)
                    self.modules[alias.asname or alias.name] = f"{base}.{alias.name}"
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if len(targets) == 1 and isinstance(targets[0], ast.Name):
                    self.values[targets[0].id] = node.value

        def collect(body, cls):
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.functions[f"{cls}.{node.name}" if cls else node.name] = (cls, node)
                elif isinstance(node, ast.ClassDef):
                    collect(node.body, node.name)

        collect(tree.body, None)


class Shapes:
    """Package-wide path shapes: ``state / "jobs" / f"{key}.json"`` is ``^/jobs/x.json`` (``^`` a root not known, ``x``
    a component not known), seen through module constants, functions returning a path and ``self`` attributes, of this
    module or one it imports. Each is worked out once, when first asked for (a cycle reads as not known)."""

    def __init__(self, modules: dict[str, Module], routed):
        self.modules, self.routed = modules, routed
        self._consts: dict = {}
        self._helpers: dict = {}
        self._attrs: dict = {}
        self._tests: dict = {}
        self._flag_attrs: dict = {}
        self._sinks: dict = {}

    # ---- what names stand for
    def const(self, module: Module, name: str) -> str:
        key = (module.name, name)
        if key not in self._consts:
            self._consts[key] = "^"
            if name in module.values:
                self._consts[key] = self.shape(module.values[name], module, None, {})
            elif name in module.members:
                other = self.modules.get(module.members[name][0])
                self._consts[key] = self.const(other, module.members[name][1]) if other else "^"
        return self._consts[key]

    def helper(self, module: Module, qual: str) -> str:
        """The shape of the path ``qual`` returns: one shape for all its returns, a path (``/``) at that."""
        key = (module.name, qual)
        if key not in self._helpers:
            self._helpers[key] = "^"
            if qual in module.functions:
                cls, function = module.functions[qual]
                names = self.local_names(function, module, cls)
                shapes = {self.shape(node.value, module, cls, names) for node in _own_nodes(function)
                          if isinstance(node, ast.Return) and node.value is not None
                          and not (isinstance(node.value, ast.Constant) and node.value.value is None)}
                if len(shapes) == 1 and "/" in next(iter(shapes)):
                    self._helpers[key] = shapes.pop()
            elif qual in module.members:
                other = self.modules.get(module.members[qual][0])
                self._helpers[key] = self.helper(other, module.members[qual][1]) if other else "^"
        return self._helpers[key]

    def attrs(self, module: Module, cls: str) -> dict:
        """``self.<attr>`` of class ``cls`` -> shape, when every method setting it sets the same."""
        key = (module.name, cls)
        if key not in self._attrs:
            seen: dict[str, set] = {}
            # Meanwhile self.<attr> reads what the methods above set (``self.pair_path = self.hub_dir / NAME``).
            self._attrs[key] = _Settled(seen)
            for qual, (owner, function) in module.functions.items():
                if owner == cls:
                    self.local_names(function, module, cls, seen)
            self._attrs[key] = {attr: shapes.pop() for attr, shapes in seen.items() if len(shapes) == 1 and "^" not in shapes}
        return self._attrs[key]

    def tests(self, module: Module) -> dict:
        """This module's functions each of whose returns is a TRUTHY answer itself
        (``def _db(s): return is_db_mode(s)``): name -> the answer it passes on. A wrapper doing its own stat
        (health_scan.there) or mixing an answer with a file check (state_router.is_dir) is not one."""
        if module.name not in self._tests:
            self._tests[module.name] = {}
            for qual, (_cls, function) in module.functions.items():
                returns = [node.value for node in _own_nodes(function) if isinstance(node, ast.Return)]
                names = {self.test_name(value, module) for value in returns}
                if returns and len(names) == 1 and next(iter(names)) in TRUTHY:
                    self._tests[module.name][qual.rsplit(".", 1)[-1]] = names.pop()
        return self._tests[module.name]

    def test_name(self, node, module: Module):
        """The routing answer ``node`` calls directly (``is_routed(p)``, ``state_router.is_routed(p)``, ``_db(s)``)."""
        if not isinstance(node, ast.Call):
            return None
        func = node.func
        if isinstance(func, ast.Name):
            owner = module.members.get(func.id, ("", ""))
            if owner[0] in ROUTING_MODULES and owner[1] in ROUTING_TESTS:
                return owner[1]
            return self._tests.get(module.name, {}).get(func.id)
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            target = module.modules.get(func.value.id, "")
            if target in ROUTING_MODULES and func.attr in ROUTING_TESTS:
                return func.attr
            other = self.modules.get(target)
            return self.tests(other).get(func.attr) if other is not None else None
        return None

    def answer(self, node, module: Module, flags: dict):
        """(the path asked about, how it says no) when ``node`` is a routing answer or a name holding one."""
        if isinstance(node, ast.Name):
            return flags.get(node.id)
        if isinstance(node, ast.Attribute) and _dotted(node.value) == "self" and node.attr in self.flag_attrs(module):
            return ("*", "truthy")  # Set in another method: what it asked about is not followed there.
        if isinstance(node, ast.IfExp):  # ``routed_path_exists(p) if c else False``: None comes from the answer only.
            for one, other in ((node.body, node.orelse), (node.orelse, node.body)):
                found = self.answer(one, module, flags)
                if found and found[1] == "none" and isinstance(other, ast.Constant) and other.value is not None:
                    return found
            return None
        name = self.test_name(node, module)
        if name is None or name in PAIRS:
            return None
        key = _key(node.args[0]) if node.args else None
        if not key:
            return None
        if name in TRUTHY:
            return (key, "truthy")
        if name in MODE_STRINGS:
            # A "db"/"file" string answer is only a guard through an explicit comparison (file_when's Compare branch).
            return (key, "mode_str")
        return (key, "none")

    def file_when(self, test, truth: bool, module: Module, flags: dict) -> set:
        """The paths ``test`` coming out ``truth`` tells are files, not database rows."""
        if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            return self.file_when(test.operand, not truth, module, flags)
        if isinstance(test, ast.BoolOp):  # and-true, or-false: every operand came out so; otherwise any one did.
            sides = [self.file_when(value, truth, module, flags) for value in test.values]
            return set().union(*sides) if isinstance(test.op, ast.And) == truth else set.intersection(*sides)
        if (isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Is, ast.IsNot))
                and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None):
            found = self.answer(test.left, module, flags)
            return {found[0]} if found and truth == isinstance(test.ops[0], ast.Is) else set()
        if (isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1
                and isinstance(test.ops[0], (ast.Eq, ast.NotEq))
                and isinstance(test.comparators[0], ast.Constant)
                and test.comparators[0].value in MODE_VALUES):
            # ``recent_mode_of(p) == "db"`` / ``!= "db"``: the mode answer is a "db"/"file" string, not a bool.
            found = self.answer(test.left, module, flags)
            if not found or found[1] == "none":
                return set()
            op, value = test.ops[0], test.comparators[0].value
            test_true_is_db = ((isinstance(op, ast.Eq) and value == "db")
                               or (isinstance(op, ast.NotEq) and value == "file"))
            branch_is_file = not test_true_is_db  # The branch this ``truth`` selects is the file-mode half.
            return {found[0]} if truth == branch_is_file else set()
        found = self.answer(test, module, flags)
        return {found[0]} if found and found[1] == "truthy" and not truth else set()

    def flag_attrs(self, module: Module) -> set:
        """``self.<attr>`` set to a TRUTHY answer (``self._db_mode = state_adapter.is_db_mode(...)``)."""
        if module.name not in self._flag_attrs:
            self._flag_attrs[module.name] = set()
            self._flag_attrs[module.name] = {
                target.attr for node in ast.walk(module.tree) if isinstance(node, ast.Assign)
                for target in node.targets
                if isinstance(target, ast.Attribute) and _dotted(target.value) == "self"
                and self.test_name(node.value, module) in TRUTHY}
        return self._flag_attrs[module.name]

    # ---- shapes
    def local_names(self, function, module: Module, cls, attrs_seen: dict | None = None) -> dict:
        """Each local name's shape, assignments taken in source order (a name rebound to something not known drops)."""
        names: dict[str, str] = {}
        steps = [node for node in ast.walk(function) if isinstance(node, (ast.Assign, ast.AnnAssign, ast.For, ast.AsyncFor))]
        for node in sorted(steps, key=attrgetter("lineno")):
            if isinstance(node, (ast.For, ast.AsyncFor)):
                if isinstance(node.target, ast.Name):
                    self._bind(names, node.target.id, self.loop_shape(node.iter, module, cls, names))
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value is None or len(targets) != 1:
                continue
            target = targets[0]
            if isinstance(target, ast.Name):
                self._bind(names, target.id, self.shape(node.value, module, cls, names))
            elif (attrs_seen is not None and isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                  and target.value.id == "self"):
                attrs_seen.setdefault(target.attr, set()).add(self.shape(node.value, module, cls, names))
        return names

    @staticmethod
    def _bind(names, name, shape):
        if shape == "^":
            names.pop(name, None)
        else:
            names[name] = shape

    def loop_shape(self, node, module, cls, names) -> str:
        """What ``for item in node`` gives: one of the paths listed (a routed one first), or a file of a folder listed."""
        while isinstance(node, ast.Call) and _dotted(node.func) in LOOP_WRAPPERS and node.args:
            node = node.args[0]
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            shapes = [self.shape(item, module, cls, names) for item in node.elts]
            return next((s for s in shapes if self.routed(s)), next((s for s in shapes if s != "^"), "^"))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in ("glob", "rglob") and node.args:
                pattern = self.shape(node.args[0], module, cls, names).replace("*", "x").replace("^", "x")
                return self.shape(node.func.value, module, cls, names) + "/" + pattern
            if attr == "iterdir":
                return self.shape(node.func.value, module, cls, names) + "/x"
            if attr == "json_paths" and node.args:  # state_router.json_paths(folder): its rows' paths, no files
                return self.shape(node.args[0], module, cls, names) + "/x.json"
        return "^"

    def shape(self, node, module: Module, cls, names: dict) -> str:
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            right = self.shape(node.right, module, cls, names)
            return self.shape(node.left, module, cls, names) + "/" + ("x" if right == "^" else right)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):  # key + ".json", "%s.json" % key
            left, right = self.shape(node.left, module, cls, names), self.shape(node.right, module, cls, names)
            return ((left if "/" in left else left.replace("^", "x"))
                    + (right if right.startswith("/") else right.replace("^", "x")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(str(part.value) if isinstance(part, ast.Constant)
                           else self.shape(part.value, module, cls, names).replace("^", "x") for part in node.values)
        if isinstance(node, ast.Name):
            return names[node.id] if node.id in names else self.const(module, node.id)
        if isinstance(node, ast.Attribute):
            if node.attr in ROUTED_FIELDS:
                return ROUTED_FIELDS[node.attr]
            if node.attr == "parent":
                base = self.shape(node.value, module, cls, names)
                return base.rsplit("/", 1)[0] if "/" in base else "^"
            if isinstance(node.value, ast.Name) and node.value.id == "self" and cls:
                return self.attrs(module, cls).get(node.attr, "^")
            if isinstance(node.value, ast.Name) and node.value.id not in names:
                other = self.modules.get(module.modules.get(node.value.id, ""))
                return self.const(other, node.attr) if other else "^"
            return "^"
        if isinstance(node, ast.Call):
            func, dotted = node.func, _dotted(node.func)
            if dotted in PATH_WRAPPERS and node.args:
                parts = [self.shape(arg, module, cls, names) for arg in node.args]
                return "/".join([parts[0]] + [("x" if p == "^" else p) for p in parts[1:]])
            if isinstance(func, ast.Attribute) and func.attr == "joinpath":
                parts = [self.shape(arg, module, cls, names) for arg in node.args]
                return "/".join([self.shape(func.value, module, cls, names)] + [("x" if p == "^" else p) for p in parts])
            if isinstance(func, ast.Attribute) and func.attr in ("resolve", "absolute", "expanduser") and not node.args:
                return self.shape(func.value, module, cls, names)
            if isinstance(func, ast.Name):
                return self.helper(module, func.id)
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                if func.value.id in ("self", "cls") and cls:
                    return self.helper(module, f"{cls}.{func.attr}")
                other = self.modules.get(module.modules.get(func.value.id, ""))
                return self.helper(other, func.attr) if other else "^"
        return "^"

    # ---- guards
    def guarded(self, function, module: Module) -> dict[int, set]:
        """Each call of ``function`` (nested functions too) on the file side of a routing answer -> the paths that
        answer was about (``*`` any): the else of ``if <routed>``, the body of ``if not <routed>``, what follows
        ``if <routed>: return``, the operand after ``<routed> or``. A name keeps the answer it is set to
        (``db = is_db_mode(s)``, ``handled`` of ``handled, raw = read_routed_json(p)``) until set to anything else."""
        self.tests(module)
        out: dict[int, set] = {}
        flags: dict = {}

        def expr(node, known):
            if isinstance(node, ast.IfExp):
                expr(node.test, known)
                expr(node.body, known | self.file_when(node.test, True, module, flags))
                expr(node.orelse, known | self.file_when(node.test, False, module, flags))
            elif isinstance(node, ast.BoolOp):
                for value in node.values:
                    expr(value, known)
                    known = known | self.file_when(value, isinstance(node.op, ast.And), module, flags)
            elif isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
                inner = known.union(*(self.file_when(test, True, module, flags)
                                      for gen in node.generators for test in gen.ifs))
                for gen in node.generators:
                    child_nodes(gen, known)
                for part in (getattr(node, field) for field in ("elt", "key", "value") if hasattr(node, field)):
                    expr(part, inner)
            else:
                if isinstance(node, ast.Call) and known:
                    out[id(node)] = known
                child_nodes(node, known)

        def child_nodes(node, known):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.stmt):
                    stmt(child, known)
                elif isinstance(child, ast.expr):
                    expr(child, known)
                else:  # arguments, keyword, comprehension, withitem, excepthandler, match_case
                    child_nodes(child, known)

        def block(statements, known):
            for statement in statements:
                stmt(statement, known)
                if isinstance(statement, ast.If) and _exits(statement.body) != _exits(statement.orelse):
                    known = known | self.file_when(statement.test, not _exits(statement.body), module, flags)

        def stmt(node, known):
            if isinstance(node, (ast.If, ast.While)):
                expr(node.test, known)
                block(node.body, known | self.file_when(node.test, True, module, flags))
                block(node.orelse, known | self.file_when(node.test, False, module, flags))
                return
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    expr(child, known)
                elif not isinstance(child, ast.stmt):
                    child_nodes(child, known)
            for field in ("body", "orelse", "finalbody"):
                if isinstance(getattr(node, field, None), list):
                    block(getattr(node, field), known)
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                    for sub in ast.walk(target):
                        if isinstance(sub, ast.Name):
                            flags.pop(sub.id, None)
                    pair = self.test_name(node.value, module) in PAIRS and node.value.args
                    if isinstance(target, ast.Tuple) and pair and isinstance(target.elts[0], ast.Name):
                        flags[target.elts[0].id] = (_key(node.value.args[0]), "truthy")
                    elif isinstance(target, ast.Name) and (found := self.answer(node.value, module, flags)):
                        flags[target.id] = found

        block(function.body, set())
        return out

    def sinks(self, module: Module) -> dict:
        """This module's functions handing a parameter as it is to a bare filesystem call, never asking a routing answer
        about it (``def there(path): os.stat(path)``): name -> those parameters' positions. One asking is the routing
        layer's own half and is checked where it is called with a path of known shape."""
        if module.name not in self._sinks:
            self._sinks[module.name] = {}
            if module.name in ROUTING_MODULES or module.name.startswith("covey.state."):
                return self._sinks[module.name]
            self.tests(module)
            for qual, (cls, function) in module.functions.items():
                params = [arg.arg for arg in function.args.posonlyargs + function.args.args]
                keys = {_key(ast.Name(id=name, ctx=ast.Load())): position for position, name in enumerate(params)}
                if cls is not None or not keys:
                    continue
                calls = [node for node in ast.walk(function) if isinstance(node, ast.Call)]
                asked = {"*" if name == "is_db_mode" else _key(node.args[0]) if node.args else ""
                         for node in calls if (name := self.test_name(node, module)) is not None}
                bare = {_key(target) for node in calls for target in self.targets(node, module, follow=False)}
                if "*" not in asked and (found := {keys[key] for key in bare - asked if key in keys}):
                    self._sinks[module.name][qual] = found
        return self._sinks[module.name]

    def targets(self, call, module: Module, follow: bool = True) -> list:
        """The path expressions a filesystem call works on (both ends of a rename, replace, copy or move), a call of a
        function of a module given that hands an argument to one (``there(path)``) too."""
        func, dotted = call.func, _dotted(call.func)
        owner, name = None, None
        if isinstance(func, ast.Name):
            source, member = module.members.get(func.id, ("", ""))
            owner, name = (module, func.id) if func.id in module.functions else (self.modules.get(source), member)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            owner, name = self.modules.get(module.modules.get(func.value.id, "")), func.attr
        if follow and owner is not None and name in self.sinks(owner):
            return [call.args[i] for i in sorted(self.sinks(owner)[name]) if i < len(call.args)]
        if dotted in ROUTED_FUNCTION_CALLS and not (isinstance(func, ast.Name) and func.id in module.functions):
            return [call.args[i] for i in ROUTED_FUNCTION_CALLS[dotted] if i < len(call.args)]
        if isinstance(func, ast.Attribute) and func.attr in ROUTED_PATH_CALLS:
            root = dotted.split(".")[0] if dotted else ""
            if root in module.modules and (root not in module.members or module.modules[root] in self.modules):
                return []  # state_router.exists(path), file_cache.read_text(path): a module's function, not a path's
            return [func.value] + (call.args[:1] if func.attr in ("rename", "replace") else [])
        return []


def scan(shapes: Shapes, module: Module, readers) -> list[str]:
    """``rel:line function call shape`` of each bare filesystem call of ``module`` on a path a DB-mode state directory keeps
    as a database row, unless a routing answer guards it or ``(rel, function)`` is in ``readers``."""
    found = []
    for qual, (cls, function) in module.functions.items():
        if (module.rel, qual) in readers:
            continue
        calls = [(node, target) for node in ast.walk(function) if isinstance(node, ast.Call)
                 for target in shapes.targets(node, module)]
        if not calls:
            continue
        names = shapes.local_names(function, module, cls)
        hits = [(node, target, shape) for node, target in calls
                if shapes.routed(shape := shapes.shape(target, module, cls, names))]
        if not hits:
            continue
        guarded = shapes.guarded(function, module)  # The costly part: only where a routed path is touched.
        defs: dict = {}
        for node in ast.walk(function):
            if isinstance(node, (ast.Assign, ast.For, ast.AsyncFor, ast.withitem, ast.NamedExpr)):
                targets = (node.targets if isinstance(node, ast.Assign) else [node.optional_vars]
                           if isinstance(node, ast.withitem) else [node.target])
                value = node.context_expr if isinstance(node, ast.withitem) else node.iter if isinstance(
                    node, (ast.For, ast.AsyncFor)) else node.value
                for target in targets:
                    for sub in ast.walk(target) if target is not None else ():
                        if isinstance(sub, ast.Name):
                            defs.setdefault(sub.id, []).append(value)
        for node, target, shape in sorted(hits, key=lambda hit: hit[0].lineno):
            keys = guarded.get(id(node), set())
            if "*" in keys or keys & _mentions(target, defs, set()):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else _dotted(node.func)
            found.append(f"{module.rel}:{node.lineno} {function.name} {name} {shape}")
    return found
