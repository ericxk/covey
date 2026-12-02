"""Old import paths of the modules moved into app/'s subpackages, kept for one release: ``covey.app.<name>`` is the module ``covey.app.<subpackage>.<name>``.

app/ is split into subpackages in waves; ``scripts/move_modules.py`` moves the files, rewrites every reference in a
checkout and records each move in MOVED here. An extension outside the repository may still import a moved module,
or patch a name in it, by its old path. ``install`` puts a meta path finder first on ``sys.meta_path`` that answers an
old path with the moved module itself (the same object, so ``mock.patch`` on the old path patches what the code
uses), and the first import by each old path writes one line to stderr. The Bridge and the task runner install it
before an extension loads (bin/covey_bridge.py, bin/covey_runner.py), the tests in tests/support/__init__.py.

A module named like its subpackage (app/proxy.py, now app/proxy/proxy.py) has no old path: ``covey.app.proxy`` is
the subpackage now. The old paths go in a release after 0.2.0 (CHANGELOG.md 弃用, docs/compat.md 弃用预告).
This module is the one place that names them; scripts/move_modules.py leaves it alone.
"""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys

PACKAGE = "covey.app"
# A moved module's name -> the subpackage of app/ it is in. Written by scripts/move_modules.py, sorted.
MOVED = {
}
SUBPACKAGES = frozenset(MOVED.values())
_told: set[str] = set()


def new_path(old: str) -> str | None:
    """``covey.app.<subpackage>.<name>`` for a moved module's old path ``covey.app.<name>``; None for any other name."""
    if not old.startswith(PACKAGE + "."):
        return None
    name = old[len(PACKAGE) + 1:]
    subpackage = MOVED.get(name)
    if subpackage is None or name in SUBPACKAGES:
        return None
    return f"{PACKAGE}.{subpackage}.{name}"


def _tell(old: str, new: str) -> None:
    if old not in _told:
        _told.add(old)
        print(f"covey: {old} moved to {new}; import the new path (the old one goes in a release after 0.2.0)",
              file=sys.stderr, flush=True)


class _Alias(importlib.abc.Loader):
    """Loads an old path as the moved module object itself."""

    def __init__(self, real):
        self.real, self.spec = real, real.__spec__

    def create_module(self, spec):
        return self.real

    def exec_module(self, module):
        # The import system has just set the old path's spec on the module: put the module's own back.
        module.__spec__, module.__name__, module.__loader__ = self.spec, self.spec.name, self.spec.loader


class Finder(importlib.abc.MetaPathFinder):
    """Answers ``covey.app.<old name>`` with the moved module; every other name goes on to the next finder."""

    def find_spec(self, fullname, path=None, target=None):
        new = new_path(fullname)
        if new is None:
            return None
        real = importlib.import_module(new)
        _tell(fullname, new)
        return importlib.machinery.ModuleSpec(fullname, _Alias(real))


def install() -> None:
    """Put the finder first on sys.meta_path, once per process."""
    if not any(isinstance(finder, Finder) for finder in sys.meta_path):
        sys.meta_path.insert(0, Finder())
