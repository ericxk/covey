"""The scan behind tests/test_structure.py RealEntryTest: where a test puts something else in the place of this repository's code.

It starts at one test and follows what runs with it: the test, its class's ``setUp`` and the like, the functions, classes and
bases of ``tests/`` they use (a method as the test's own class has it), and what the modules reached do when they are imported,
the defaults and decorators of their functions with it. In all of that it finds

- ``mock.patch`` in each of its forms, ``setattr`` and ``delattr``, whose target is not the standard library's: one it cannot
  tell (a name built at run time, an object made on the way) counts, as it may be ours. What Python finds our modules by
  (``sys.modules``, ``sys.path`` ...) counts as ours;
- an attribute set on something other than ``self``: a module, a class, a part of the running Bridge; an item set, or a dict or
  list changed in place (``update``, ``insert`` ...), that is reached from one of those;
- a class made from one of Covey's to put something of its own in it;
- ``Mock``, ``SimpleNamespace`` and their like handed on in the place of an object (what stands in for the standard library's
  may be one);
- a test that may be skipped or may fail, which then holds nothing;
- ``import *``, which hides what a name is.

A name is what was assigned to it where it is read, in its module, or on ``self`` in its class: ``apps = bridge.app.apps`` is
the Bridge's. Replacing what is outside the repository is let be: ``mock.patch("time.time", ...)``,
``mock.patch.dict(os.environ, ...)``, a program put on PATH. A module is asked of ``source_of`` (its dotted name as the tests
import it → its text, or None), so the scan reads the tests' files and never runs them.

What it cannot tell, and a review has to: a fake written by hand and handed on as an argument; a dict or list of ours that a
function was given, or gave back, and that has an item changed; code made at run time (``exec``, a base class or a name that is
put together there).
"""
from __future__ import annotations

import ast
import builtins
import functools
import sys

from support import REPO
from support.source_cache import parse, walk

RUNS_WITH_IT = ("setUpClass", "setUp", "tearDown", "tearDownClass", "__init__", "run")
MODULE_RUNS = ("setUpModule", "tearDownModule", "load_tests")
PATCH = "unittest.mock.patch"
PATCHES = (PATCH, PATCH + ".object", PATCH + ".multiple", PATCH + ".dict")
MULTIPLE_WORDS = ("target", "spec", "create", "spec_set", "autospec", "new_callable")  # Not what patch.multiple replaces.
SETS = ("builtins.setattr", "builtins.delattr")
SET_METHODS = {"__setattr__": 2, "__delattr__": 1}  # What each takes on the object itself.
MOCK_WORDS = ("patch", "call", "ANY", "DEFAULT", "sentinel", "seal", "FILTER_DIR")  # unittest.mock's that stand for no object.
SKIPS = ("unittest.skip", "unittest.SkipTest", "unittest.expectedFailure")
LOADS_OURS = ("sys.modules", "sys.meta_path", "sys.path", "sys.path_hooks", "sys.path_importer_cache", "builtins.__import__",
              "importlib")
CHANGES = ("update", "setdefault", "pop", "popitem", "clear", "append", "appendleft", "extend", "extendleft", "insert", "remove",
           "discard", "add", "sort", "reverse", "__setitem__", "__delitem__", "__ior__", "__iadd__")
CONTAINERS = ("builtins.dict", "builtins.list", "builtins.set")
OPERATORS = ("operator.setitem", "operator.delitem", "operator.ior", "operator.iadd")
HANDS_OUT = ("values", "items", "get", "setdefault", "pop", "popitem", "__getitem__")  # A container's: what is in it.
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SELF = ("self", "cls")
MINE, UNKNOWN, OURS = range(3)  # Whose an object is: the test's own or the standard library's; not told; reached from Covey.


def within(dotted, homes) -> bool:
    return any(dotted == home or dotted.startswith(home + ".") for home in homes)


def outside(dotted) -> bool:
    """Whether ``dotted`` is the standard library's (the core uses nothing else that is not ours)."""
    return bool(dotted) and dotted.partition(".")[0] in sys.stdlib_module_names


def may_be_replaced(dotted) -> bool:
    return outside(dotted) and not within(dotted, LOADS_OURS)


def imported(nodes, package) -> dict:
    """Name → what it was imported as: ``mock`` → ``unittest.mock``. ``package``: what ``from . import x`` is of."""
    names = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update((alias.asname or alias.name.partition(".")[0], alias.name if alias.asname else alias.name.partition(".")[0])
                         for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            above = package.rsplit(".", node.level - 1)[0] if node.level else ""
            home = ".".join(part for part in (above, node.module) if part)
            names.update((alias.asname or alias.name, f"{home}.{alias.name}") for alias in node.names)
    return names


def item_of(container):
    """What is in ``container``, whatever its place there."""
    return ast.Subscript(container, ast.Constant(0), ast.Load())


def assigned(nodes) -> dict:
    """``x`` or ``self.x`` → each thing assigned to it in ``nodes``: an expression, a def, or None for one that is not told."""
    found: dict = {}

    def bind(target, value):
        if isinstance(target, (ast.Tuple, ast.List)):
            told = isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts) \
                and not any(isinstance(part, ast.Starred) for part in (*value.elts, *target.elts))
            for part, given in zip(target.elts, value.elts if told else [value and item_of(value)] * len(target.elts)):
                bind(part.value if isinstance(part, ast.Starred) else part, given)
        elif isinstance(target, ast.Name):
            found.setdefault(target.id, []).append(value)
        elif isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id in SELF:
            found.setdefault("self." + target.attr, []).append(value)

    for node in nodes:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            bind(node.target, node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            bind(node.target, item_of(node.iter))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if item.optional_vars is not None:
                    bind(item.optional_vars, item.context_expr)
        elif isinstance(node, (*FUNCTIONS, ast.Lambda)):
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs, node.args.vararg, node.args.kwarg):
                if arg is not None and arg.arg not in SELF:
                    found.setdefault(arg.arg, []).append(None)
            if not isinstance(node, ast.Lambda):
                found.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.ClassDef):
            found.setdefault(node.name, []).append(node)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            found.setdefault(node.name, []).append(None)
    return found


@functools.lru_cache(maxsize=None)
def names_in(node, package):
    """(what ``node`` imports, what it assigns), read once: the trees are support/source_cache.py's and stay as they are."""
    nodes = list(walk(node))
    return imported(nodes, package), assigned(nodes)


def at_import(body, scope="<module>"):
    """(scope, node, whether it is a decorator) of what runs as a module of ``body`` is imported or a class is made: its
    statements, and the defaults and decorators of its functions and classes."""
    for node in body:
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            yield from ((scope, part, True) for part in node.decorator_list)
        if isinstance(node, FUNCTIONS):
            yield from ((scope, part, False) for part in (*node.args.defaults, *node.args.kw_defaults) if part is not None)
        elif isinstance(node, ast.ClassDef):
            yield from ((scope, word.value, False) for word in node.keywords)
            yield from at_import(node.body, node.name if scope == "<module>" else f"{scope}.{node.name}")
        else:
            yield scope, node, False


@functools.lru_cache(maxsize=None)
class Module:
    """One module of ``tests/`` as read, kept for the scans after this one."""

    def __init__(self, name, source, is_package):
        self.name, self.tree, self.package = name, parse(source), name if is_package else name.rpartition(".")[0]
        self.defs = {node.name: node for node in self.tree.body if isinstance(node, (*FUNCTIONS, ast.ClassDef))}
        top = [part for node in self.tree.body if not isinstance(node, (*FUNCTIONS, ast.ClassDef)) for part in ast.walk(node)]
        self.names, self.values = imported(top, self.package), {**assigned(top), **{name: [node] for name, node in self.defs.items()}}


class Names:
    """What the names in ``node`` of ``module`` stand for. ``owner``: (module, class) that ``self`` is one of there, if any."""

    def __init__(self, scan, module, node, owner):
        self.scan, self.module, self.owner = scan, module, owner
        names, self.local = names_in(node, module.package)
        self.imports = {**module.names, **names}
        self.asked = []  # The names being looked up: ``x = x.y`` ends there.

    def values(self, name):
        """What was assigned to ``name`` or ``self.name`` that can be read here; [] when nothing was."""
        if name.startswith("self.") and self.owner is not None:
            return self.scan.on_self(*self.owner, name)
        return (self.local if name in self.local else self.module.values).get(name, [])

    def through(self, name, look, nothing):
        """``look`` at each thing assigned to ``name``."""
        if name in self.asked:
            return []
        self.asked.append(name)
        try:
            return [nothing if value is None else look(value) for value in self.values(name)]
        finally:
            self.asked.pop()

    def is_self(self, node):
        return isinstance(node, ast.Name) and (node.id in SELF or True in self.through(node.id, self.is_self, False))

    def dotted(self, node):
        """What a name or a chain of attributes stands for (``mock.patch.object`` → unittest.mock.patch.object), followed
        through the modules of tests/ that only hand it on; None when it is no import: a local object, a call's answer."""
        found = None
        if isinstance(node, ast.Name):
            if node.id in self.imports:
                found = self.imports[node.id]
            elif told := [dotted for dotted in self.through(node.id, self.dotted, None) if dotted]:
                return next((dotted for dotted in told if not may_be_replaced(dotted) or dotted.startswith("unittest.")), told[0])
            elif not self.values(node.id) and hasattr(builtins, node.id):
                found = "builtins." + node.id
        elif isinstance(node, ast.Attribute):
            head = self.dotted(node.value)
            found = head and f"{head}.{node.attr}"
        elif isinstance(node, ast.Call) and node.args:
            func, last = self.dotted(node.func), node.args[-1]
            if isinstance(last, ast.Constant) and isinstance(last.value, str):
                if func == "importlib.import_module":
                    found = last.value
                elif func == "builtins.getattr" and len(node.args) == 2:
                    head = self.dotted(node.args[0])
                    found = head and f"{head}.{last.value}"
        return found and self.scan.final(found)

    def whose(self, node) -> int:
        """Whose the object is that ``node`` gives: MINE, UNKNOWN or OURS."""
        if isinstance(node, (ast.Name, ast.Attribute)):
            if self.is_self(node):
                return MINE
            dotted = self.dotted(node)
            if dotted:
                return MINE if may_be_replaced(dotted) else OURS
        if isinstance(node, ast.Name):
            return max(self.through(node.id, self.whose, UNKNOWN), default=UNKNOWN)
        if isinstance(node, ast.Attribute):
            if self.is_self(node.value):
                return MINE if node.attr == "__dict__" else max(self.through("self." + node.attr, self.whose, UNKNOWN),
                                                                default=UNKNOWN)
            return MINE if self.whose(node.value) == MINE else OURS
        if isinstance(node, ast.Subscript):
            return self.in_it(node.value)
        if isinstance(node, (ast.BoolOp, ast.IfExp)):
            return max(map(self.whose, node.values if isinstance(node, ast.BoolOp) else (node.body, node.orelse)))
        if isinstance(node, (ast.NamedExpr, ast.Starred, ast.Await)):
            return self.whose(node.value)
        if isinstance(node, ast.Call):
            return self.answer(node)
        return MINE  # A literal, an operation's result, a def.

    def answer(self, call) -> int:
        func = self.dotted(call.func)
        if func in ("builtins.vars", "builtins.getattr", "builtins.type") and call.args:
            return self.whose(call.args[0]) and OURS
        if func in ("builtins.next", "builtins.iter", "builtins.reversed", "builtins.min", "builtins.max"):
            return max(map(self.in_it, call.args), default=UNKNOWN)
        if outside(func):
            return MINE if may_be_replaced(func) else OURS
        if func is None and isinstance(call.func, ast.Attribute) and call.func.attr in HANDS_OUT:
            return self.in_it(call.func.value)
        return UNKNOWN

    def in_it(self, node) -> int:
        """Whose what is in the container ``node`` is."""
        if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            return max(map(self.whose, node.elts), default=MINE)
        if isinstance(node, ast.Dict):
            return max(map(self.whose, node.values), default=MINE)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            return self.whose(node.value if isinstance(node, ast.DictComp) else node.elt)
        if isinstance(node, ast.Name) and self.dotted(node) is None:
            return max(self.through(node.id, self.in_it, UNKNOWN), default=UNKNOWN)
        return self.whose(node)


class Scan:
    def __init__(self, source_of):
        self.source_of, self.modules, self.seen, self.found, self.selves = source_of, {}, set(), set(), {}

    def module(self, name):
        if name not in self.modules:
            source = self.source_of(name)
            self.modules[name] = found = Module(name, source, self.source_of(name + ".__init__") is not None) \
                if source is not None else None
            if found is not None:
                if "." in name:
                    self.module(name.rpartition(".")[0])  # Importing a.b runs a.
                for scope, node, decorator in at_import(found.tree.body):
                    (self.beside if decorator else self.visit)(found, scope, node)
        return self.modules[name]

    def test(self, name) -> None:
        """Scan the test ``module.Class.method``; KeyError when there is none of that name."""
        where, cls, method = name.rsplit(".", 2)
        module = self.module(where)
        if module is None or not isinstance(module.defs.get(cls), ast.ClassDef):
            raise KeyError(name)
        owner = module, module.defs[cls]
        self.method(owner, owner, method, needed=name)
        for hook in RUNS_WITH_IT:
            self.method(owner, owner, hook, all_of_them=True)
        for part in module.defs[cls].decorator_list:
            self.visit(module, cls, part, owner)
        for hook in MODULE_RUNS:
            if hook in module.defs:
                self.visit(module, hook, module.defs[hook])

    def beside(self, module, scope, node):
        """A decorator of something else in a module that is imported: it runs then, but what it patches or skips is that
        one's, when its turn comes."""
        dotted = Names(self, module, node, None).dotted(node.func if isinstance(node, ast.Call) else node)
        if dotted and dotted.startswith((PATCH, *SKIPS)):
            return
        seen, found = self.seen, self.found
        self.seen, self.found = set(seen), set()
        self.visit(module, scope, node)
        self.seen, self.found = seen, found | {place for place in self.found if place[2] != "skip"}

    def bases(self, module, cls):
        """(module, class) of ``tests/`` for each base of ``cls`` that is there."""
        names = Names(self, module, cls, None)
        found = (self.definition(module, names.dotted(base), base) for base in cls.bases)
        return [(home, node) for home, node in found if isinstance(node, ast.ClassDef)]

    def method(self, owner, where, name, *, all_of_them=False, needed=""):
        """Visit method ``name`` as an object of ``owner`` has it: from class ``where`` on, the first there is, or
        ``all_of_them`` (each calls the next one's)."""
        module, cls = where
        own = next((node for node in cls.body if isinstance(node, FUNCTIONS) and node.name == name), None)
        if own is not None:
            self.visit(module, f"{cls.name}.{name}", own, owner)
            if not all_of_them:
                return True
        there = False
        for base in self.bases(module, cls):
            there = self.method(owner, base, name, all_of_them=all_of_them) or there
            if there and not all_of_them:
                return True
        if needed and not there:
            raise KeyError(needed)
        return there or own is not None

    def on_self(self, module, cls, name):
        """What the class and its bases assign to ``self.x`` (``name``), or to ``x`` in their body."""
        key = id(cls), name
        if key not in self.selves:
            body = assigned(node for node in cls.body if not isinstance(node, FUNCTIONS))
            self.selves[key] = [*names_in(cls, module.package)[1].get(name, []), *body.get(name.partition(".")[2], [])]
            for base in self.bases(module, cls):
                self.selves[key] += self.on_self(*base, name)
        return self.selves[key]

    def final(self, dotted):
        """``dotted`` without the detours: ``support.beside.mock.patch`` is unittest.mock.patch when beside only imports it."""
        for _ in range(10):  # A chain of modules that hand it on ends long before.
            if dotted.startswith("unittest.case."):
                dotted = "unittest." + dotted.removeprefix("unittest.case.")
            if outside(dotted) or dotted.partition(".")[0] == "covey":
                return dotted
            home, rest = self.home(dotted)
            if home is None or not rest or rest[0] in home.defs:
                return dotted
            further = home.names.get(rest[0]) or next(
                filter(None, (Names(self, home, value, None).dotted(value) for value in home.values.get(rest[0], []) if value)), None)
            if further is None:
                return dotted
            dotted = ".".join([further, *rest[1:]])
        return dotted

    def home(self, dotted):
        """(the module of ``tests/`` that ``dotted`` is in, the rest of it)."""
        parts = dotted.split(".")
        for end in range(len(parts), 0, -1):
            home = self.module(".".join(parts[:end]))
            if home is not None:
                return home, parts[end:]
        return None, parts

    def definition(self, module, dotted, node=None):
        """(module, def) of ``tests/`` that ``dotted`` names, or the bare name ``node`` in ``module`` itself; (None, None) else."""
        if dotted is None or dotted.startswith("builtins."):
            if not isinstance(node, ast.Name):
                return None, None
            names = [node.id]
            for name in names:  # ``Base = Other``: the class of that name in the same module.
                if name in module.defs:
                    return module, module.defs[name]
                names += [value.id for value in module.values.get(name, []) if isinstance(value, ast.Name) and value.id not in names]
            return None, None
        if outside(dotted) or dotted.partition(".")[0] == "covey":
            return None, None
        home, rest = self.home(dotted)
        return (home, home.defs.get(rest[0]) if rest else None) if home is not None else (None, None)

    def is_module(self, dotted) -> bool:
        """Whether ``dotted`` is a module, whose ``update(...)`` is a function of it and changes no container."""
        path = REPO.joinpath(*dotted.split("."))
        return path.is_dir() or path.with_suffix(".py").is_file() or not dotted.startswith("covey.") and self.module(dotted) is not None

    def visit(self, module, scope, node, owner=None):
        """One def, class or expression of ``module``, once for each class whose object it is run on: its findings, and what of
        ``tests/`` it uses. ``owner``: (module, class) of that object."""
        key = id(node), id(owner[1]) if owner else None
        if key in self.seen:
            return
        self.seen.add(key)
        names, inside = Names(self, module, node, owner), [scope]

        def note(at, what):
            self.found.add((module.name, ".".join(inside), what, at.lineno, at.col_offset))

        def replaced(at, target, attributes, by_name) -> bool:
            """Whether what is replaced is the standard library's, which something made up may then stand for; noted when it is
            neither that nor the test's own. ``target``: an object or, ``by_name``, what may be a string that names one;
            ``attributes``: what of it is replaced, "" for itself and "?" for one that is not told."""
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                dotted = target.value
            else:
                dotted = names.dotted(target)
                if dotted is None and not by_name and names.whose(target) == MINE:
                    return False
            wrong = []
            for name in attributes:
                whole = (dotted or ast.unparse(target)) + (name and "." + name)
                hidden = name == "?" and any(home.startswith(f"{dotted}.") for home in LOADS_OURS)
                if hidden or not (may_be_replaced(dotted) and may_be_replaced(whole)):
                    wrong.append(whole)
                    note(at, whole)
            return not wrong

        def call(part) -> bool:
            """What a call replaces is noted; whether what it was given was looked at as well."""
            func, method = names.dotted(part.func) or "", part.func.attr if isinstance(part.func, ast.Attribute) else ""
            args, words = list(part.args), {word.arg: word.value for word in part.keywords}
            if method in SET_METHODS and len(args) == SET_METHODS[method]:
                args.insert(0, part.func.value)  # x.__setattr__(name, value), which object.__setattr__(x, name, value) is too.
            target = args[0] if args else next((words[word] for word in ("target", "in_dict") if word in words), None)
            if target is not None and (func in (*PATCHES, *SETS) or method in SET_METHODS):
                if func in (PATCH, PATCH + ".dict"):
                    attributes = [""]
                elif func == PATCH + ".multiple":
                    attributes = [name or "?" for name in words if name not in MULTIPLE_WORDS]
                else:
                    name = args[1] if len(args) > 1 else words.get("attribute")
                    attributes = [name.value if isinstance(name, ast.Constant) else "?"]
                of_library = replaced(part, target, attributes, by_name=func in PATCHES and func != PATCH + ".object")
                for given in (*part.args, *words.values()):
                    look(given, of_library)
                return True
            container = part.func.value if method in CHANGES else None
            if args and (func in OPERATORS or method in CHANGES and func.rpartition(".")[0] in CONTAINERS):
                container = args[0]  # dict.update(x, ...)
            if container is not None and names.whose(container) == OURS:
                dotted = names.dotted(container)
                if not (dotted and self.is_module(dotted)):
                    its_own = isinstance(part.func, ast.Attribute) and container is part.func.value
                    note(part, ast.unparse(part.func) + ("" if its_own else f"({ast.unparse(container)})"))
            if func == "builtins.type" and len(args) == 3 and isinstance(args[1], (ast.Tuple, ast.List)):
                derived(part, ast.unparse(args[0]), args[1].elts, True)
            return False

        def derived(at, name, bases, has_own):
            """A class of ``bases``: whether it puts something of its own, or of another class of the tests, in one of Covey's."""
            told = [names.dotted(base) for base in bases]
            covey = [dotted for dotted in told if dotted and dotted.partition(".")[0] == "covey"]
            if covey and (has_own or len(covey) < len(told)):
                note(at, f"class {name}({covey[0]})")

        def look(part, stands_for_outside=False):
            if isinstance(part, ast.Call) and call(part):
                return
            if isinstance(part, ast.Attribute) and not isinstance(part.ctx, ast.Load):
                if not names.is_self(part.value) and names.whose(part.value) != MINE:
                    note(part, ast.unparse(part))
            elif isinstance(part, ast.Subscript) and not isinstance(part.ctx, ast.Load):
                if names.whose(part.value) == OURS:
                    note(part, ast.unparse(part))
            elif isinstance(part, ast.AugAssign) and isinstance(part.target, ast.Name):
                if names.whose(part.target) == OURS:
                    note(part, ast.unparse(part.target))
            elif isinstance(part, ast.ClassDef):
                own = [inner for inner in part.body if not (isinstance(inner, ast.Pass) or isinstance(inner, ast.Expr)
                                                            and isinstance(inner.value, ast.Constant))]
                derived(part, part.name, part.bases, bool(own))
            elif isinstance(part, (ast.Import, ast.ImportFrom)):
                for dotted in imported([part], module.package).values():
                    if dotted.endswith(".*"):
                        note(part, f"from {dotted[:-2]} import *")
                    self.definition(module, self.final(dotted.removesuffix(".*")))  # What it does as it is imported.
            if isinstance(part, (ast.Name, ast.Attribute)) and isinstance(part.ctx, ast.Load):
                if used(part, stands_for_outside) or isinstance(part, ast.Name):
                    return
            named = isinstance(part, (*FUNCTIONS, ast.ClassDef)) and part is not node
            inside.extend([part.name] if named else [])
            for field, value in ast.iter_fields(part):
                if field not in ("annotation", "returns"):
                    for child in value if isinstance(value, list) else [value]:
                        if isinstance(child, ast.AST):
                            look(child, stands_for_outside)
            del inside[len(inside) - named:]

        def used(part, stands_for_outside) -> bool:
            """A name read: a skip, a patch handed on without being called, an object made up, or something of ``tests/`` to look
            into. Whether the whole chain was one name."""
            dotted = names.dotted(part)
            if dotted and dotted.startswith(SKIPS):
                note(part, "skip")
            elif dotted in PATCHES or dotted in SETS:
                note(part, dotted.partition("mock.")[2] or dotted.partition(".")[2])
            elif dotted == "types.SimpleNamespace" or dotted and dotted.startswith("unittest.mock.") \
                    and dotted.split(".")[2] not in MOCK_WORDS:
                if not stands_for_outside:
                    note(part, dotted.rpartition(".")[2])
            elif isinstance(part, ast.Attribute) and part.attr == "skipTest":
                note(part, "skip")
            elif isinstance(part, ast.Attribute) and owner is not None and names.is_self(part.value):
                self.method(owner, owner, part.attr)
            elif isinstance(part, ast.Attribute) and owner is not None and isinstance(part.value, ast.Call) \
                    and names.dotted(part.value.func) == "builtins.super":
                self.method(owner, owner, part.attr, all_of_them=True)
            else:
                home, found = self.definition(module, dotted, part)
                if found is not None:
                    self.visit(home, found.name, found, (home, found) if isinstance(found, ast.ClassDef) else None)
            return dotted is not None

        look(node)
        if isinstance(node, ast.ClassDef):
            for home, base in self.bases(module, node):  # What it takes over from a class of tests/ runs too, on its object.
                self.visit(home, base.name, base, owner)


def stand_ins(tests, source_of) -> dict:
    """``{"<module>::<where in it>::<what is replaced>": the line of each place}`` of the ``tests`` (``module.Class.method``)
    together. KeyError for a test that is not there."""
    scan = Scan(source_of)
    for name in tests:
        scan.test(name)
    found = {}
    for module, scope, what, line, _ in sorted(scan.found):
        found.setdefault(f"{module}::{scope}::{what}", []).append(line)
    return found
