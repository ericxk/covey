"""The scan behind tests/test_structure.py RealEntryTest: where a test puts something else in the place of this repository's code.

It starts at one test and follows what runs with it: the test, its class's ``setUp`` and the like, the functions, classes and
bases of ``tests/`` they use, and what the modules reached do when they are imported. In all of that it finds

- ``mock.patch`` in each of its forms, ``setattr`` and ``delattr``, whose target is not the standard library's: one it cannot
  tell (a name built at run time, an object made on the way) counts, as it may be ours;
- an attribute or an item set on something other than ``self``: a module, a class, a part of the running Bridge;
- a class made from one of Covey's to put its own methods in;
- ``Mock``, ``SimpleNamespace`` and their like handed on in the place of an object (what stands in for the standard library's
  may be one);
- a test that may be skipped, which then holds nothing.

Replacing what is outside the repository is let be: ``mock.patch("time.time", ...)``, ``mock.patch.dict(os.environ, ...)``, a
program put on PATH. A module is asked of ``source_of`` (its dotted name as the tests import it → its text, or None), so the
scan reads the tests' files and never runs them.
"""
from __future__ import annotations

import ast
import sys

from support.source_cache import parse, walk

RUNS_WITH_IT = ("setUpClass", "setUp", "tearDown", "tearDownClass", "__init__", "run")
MODULE_RUNS = ("setUpModule", "tearDownModule", "load_tests")
PATCH = "unittest.mock.patch"
PATCHES = (PATCH, PATCH + ".object", PATCH + ".multiple", PATCH + ".dict")
MADE_UP = {*("unittest.mock." + name for name in ("Mock", "MagicMock", "AsyncMock", "NonCallableMock", "NonCallableMagicMock",
                                                  "PropertyMock", "create_autospec")), "types.SimpleNamespace"}
SKIPS = ("unittest.skip", "unittest.SkipTest")
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def outside(dotted) -> bool:
    """Whether ``dotted`` is the standard library's (the core uses nothing else that is not ours); ``sys.modules`` is where a
    module of ours would be replaced."""
    return bool(dotted) and dotted.partition(".")[0] in sys.stdlib_module_names and not dotted.startswith("sys.modules")


def imported(nodes, package) -> dict:
    """Name → what it was imported as: ``mock`` → ``unittest.mock``. ``package``: what ``from . import x`` is of."""
    names = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            names.update((alias.asname or alias.name.partition(".")[0], alias.name if alias.asname else alias.name.partition(".")[0])
                         for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            home = ".".join(part for part in (package if node.level else "", node.module) if part)
            names.update((alias.asname or alias.name, f"{home}.{alias.name}") for alias in node.names)
    return names


class Module:
    def __init__(self, name, source):
        self.name, self.tree, self.package = name, parse(source), name.partition(".")[0]  # tests/support/ is flat.
        self.defs = {node.name: node for node in self.tree.body if isinstance(node, (*FUNCTIONS, ast.ClassDef))}
        self.top = [node for node in self.tree.body if not isinstance(node, (*FUNCTIONS, ast.ClassDef))]
        self.names = imported((node for part in self.top for node in ast.walk(part)), self.package)


class Scan:
    def __init__(self, source_of):
        self.source_of, self.modules, self.seen, self.found = source_of, {}, set(), set()

    def module(self, name):
        if name not in self.modules:
            source = self.source_of(name)
            self.modules[name] = Module(name, source) if source is not None else None
            if self.modules[name] is not None:
                if "." in name:
                    self.module(name.rpartition(".")[0])  # Importing a.b runs a.
                for node in self.modules[name].top:
                    self.visit(self.modules[name], "<module>", node)
        return self.modules[name]

    def test(self, name) -> None:
        """Scan the test ``module.Class.method``; KeyError when there is none of that name."""
        where, cls, method = name.rsplit(".", 2)
        module = self.module(where)
        if module is None or not isinstance(module.defs.get(cls), ast.ClassDef):
            raise KeyError(name)
        self.method(module, module.defs[cls], method, needed=name)
        for hook in RUNS_WITH_IT:
            self.method(module, module.defs[cls], hook, all_of_them=True)
        for part in (*module.defs[cls].decorator_list, *(node for node in module.defs[cls].body
                                                         if not isinstance(node, (*FUNCTIONS, ast.ClassDef)))):
            self.visit(module, cls, part, module.defs[cls])
        for hook in MODULE_RUNS:
            if hook in module.defs:
                self.visit(module, hook, module.defs[hook])

    def method(self, module, cls, name, *, all_of_them=False, needed=""):
        """Visit method ``name`` of ``cls``, or of the bases that have it: the first of them, or ``all_of_them`` (each calls
        the next one's)."""
        own = next((node for node in cls.body if isinstance(node, FUNCTIONS) and node.name == name), None)
        if own is not None:
            self.visit(module, f"{cls.name}.{name}", own, cls)
            if not all_of_them:
                return True
        there = False
        for base in cls.bases:
            home, node = self.definition(module, self.dotted(base, module.names), base)
            if isinstance(node, ast.ClassDef):
                there = self.method(home, node, name, all_of_them=all_of_them) or there
        if needed and not there:
            raise KeyError(needed)
        return there

    def definition(self, module, dotted, node=None):
        """(module, def) of ``tests/`` that ``dotted`` names, or the bare name ``node`` in ``module`` itself; (None, None) else."""
        if dotted is None:
            return (module, module.defs.get(node.id)) if isinstance(node, ast.Name) else (None, None)
        if outside(dotted) or dotted.partition(".")[0] == "covey":
            return None, None
        parts = dotted.split(".")
        for end in range(len(parts), 0, -1):
            home = self.module(".".join(parts[:end]))
            if home is not None:
                rest = parts[end:]
                if rest and rest[0] in home.names and rest[0] not in home.defs:
                    return self.definition(home, ".".join([home.names[rest[0]], *rest[1:]]))
                return home, home.defs.get(rest[0]) if rest else None
        return None, None

    @staticmethod
    def dotted(node, names):
        """What a name or a chain of attributes stands for (``mock.patch.object`` → unittest.mock.patch.object); None when it is
        no import: a local name, a call's answer."""
        if isinstance(node, ast.Name):
            return names.get(node.id)
        if isinstance(node, ast.Attribute):
            head = Scan.dotted(node.value, names)
            return head and f"{head}.{node.attr}"
        if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant):  # import_module("covey.x")
            func = Scan.dotted(node.func, names)
            return node.args[0].value if func == "importlib.import_module" else None
        return None

    def visit(self, module, scope, node, cls=None):
        """One def, class or statement of ``module``, once: its findings, and what of ``tests/`` it uses."""
        if id(node) in self.seen:
            return
        self.seen.add(id(node))
        names = {**module.names, **imported(walk(node), module.package)}
        inside = [scope]

        def note(at, what):
            self.found.add((module.name, ".".join(inside), what, at.lineno))

        def replaced(at, target, of=""):
            """``target``: the string or the object a patch names; ``of``: the attribute of that object."""
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                dotted = target.value
            else:
                dotted = self.dotted(target, names)
            if outside(dotted):
                return True
            note(at, f"{dotted or ast.unparse(target)}{'.' + of if of else ''}")
            return False

        def written(target):
            """An attribute or an item set: whether it is another's than ``self``'s own."""
            base = target.value
            if isinstance(base, ast.Name) and base.id in ("self", "cls"):
                return
            if isinstance(target, ast.Subscript):
                mine = (isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name) and base.value.id in ("self", "cls"))
                if (mine or isinstance(base, ast.Name) and base.id not in names and base.id not in module.defs) \
                        and not ast.unparse(base).endswith("__dict__"):
                    return  # An item of its own dict or list.
            if not outside(self.dotted(base, names)):
                note(target, ast.unparse(target))

        def look(part, stands_for_outside=False):
            if isinstance(part, ast.Call):
                func = self.dotted(part.func, names) or (part.func.id if isinstance(part.func, ast.Name) else "")
                called = func.rpartition(".")[2] or getattr(part.func, "attr", "")
                target = part.args[0] if part.args else next((k.value for k in part.keywords if k.arg in ("target", "in_dict")), None)
                if (func.startswith(PATCH) or func in ("setattr", "delattr") or called in ("__setattr__", "__delattr__")) and target:
                    whole = func in (PATCH, PATCH + ".dict", PATCH + ".multiple")
                    of = "" if whole or len(part.args) < 2 else str(getattr(part.args[1], "value", ast.unparse(part.args[1])))
                    if isinstance(target, ast.Name) and target.id == "self" and not whole:
                        ours = False
                    else:
                        ours = not replaced(part, target, of)
                    for inner in (*part.args, *(keyword.value for keyword in part.keywords)):
                        look(inner, not ours)
                    return
                if func in MADE_UP and not stands_for_outside:
                    note(part, func.rpartition(".")[2])
            elif isinstance(part, (ast.Attribute, ast.Subscript)) and isinstance(part.ctx, (ast.Store, ast.Del)):
                written(part)
            elif isinstance(part, ast.ClassDef) and any(isinstance(inner, FUNCTIONS) for inner in part.body):
                for base in part.bases:
                    dotted = self.dotted(base, names)
                    if dotted and dotted.partition(".")[0] == "covey":
                        note(part, f"class {part.name}({dotted})")
            elif isinstance(part, (ast.Import, ast.ImportFrom)):
                for dotted in imported([part], module.package).values():
                    self.definition(module, dotted)  # What it does as it is imported.
            if isinstance(part, (ast.Name, ast.Attribute)) and isinstance(part.ctx, ast.Load):
                self.used(module, part, names, cls, note)
                if isinstance(part, ast.Name):
                    return
                if self.dotted(part, names):
                    return  # The whole chain was one name.
            named = isinstance(part, (*FUNCTIONS, ast.ClassDef)) and part is not node
            inside.extend([part.name] if named else [])
            for child in ast.iter_child_nodes(part):
                look(child, stands_for_outside)
            del inside[len(inside) - named:]

        look(node)
        if isinstance(node, ast.ClassDef):
            for base in node.bases:  # What it takes over from a class of tests/ runs too.
                home, parent = self.definition(module, self.dotted(base, names), base)
                if isinstance(parent, ast.ClassDef):
                    self.visit(home, parent.name, parent, parent)

    def used(self, module, node, names, cls, note):
        """A name read: a patch handed on without being called, a skip, or something of ``tests/`` to look into."""
        dotted = self.dotted(node, names)
        if dotted and dotted.startswith(SKIPS):
            return note(node, "skip")
        if dotted in PATCHES:
            return note(node, dotted.partition("mock.")[2])
        if isinstance(node, ast.Attribute):
            if node.attr == "skipTest":
                return note(node, "skip")
            if cls is not None and isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"):
                self.method(module, cls, node.attr)
                return
        home, found = self.definition(module, dotted, node)
        if found is not None:
            self.visit(home, found.name, found, found if isinstance(found, ast.ClassDef) else None)


def stand_ins(tests, source_of) -> dict:
    """``{"<module>::<where in it>::<what is replaced>": the lines}`` of the ``tests`` (``module.Class.method``) together.
    KeyError for a test that is not there."""
    scan = Scan(source_of)
    for name in tests:
        scan.test(name)
    found = {}
    for module, scope, what, line in sorted(scan.found):
        found.setdefault(f"{module}::{scope}::{what}", []).append(line)
    return found
