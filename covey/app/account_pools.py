"""Several accounts of one Harness and their quotas (core/gates.py ACCOUNT_POOL: Antigravity's Google accounts): the one
way the app reaches them, through the backend that declares the pool (``backend.account_pool()``), never by importing a
backend. The quota watch, the web's 账号与额度, the 额度恢复 line and the 辅助模型's readiness read them here.

A pool is what its backend gives: ``configured(environ=None)``, ``snapshots(state_dir, environ=None)`` (the panel's
snapshots, one a model group, core/quota.py), ``probe_accounts(state_dir, command, environ, which)`` (asks each account),
``label_of(group)``, ``GROUP_ID``, ``GROUPS`` and ``GROUP_LABELS`` (backends/agy/accounts.py has them).
"""
from __future__ import annotations

import threading

from covey.app.harnesses import backend_of, declared, title_of
from covey.core import gates
from covey.core.roster import NAMES

_LOCK = threading.Lock()
_BACKENDS: dict = {}


def pooled() -> tuple:
    """The Harnesses that declare a pool of accounts, in the roster's order."""
    found = declared(gates.ACCOUNT_POOL)
    return tuple(name for name in NAMES if name in found)


def _backend(name):
    with _LOCK:
        backend = _BACKENDS.get(name)
        if backend is None:
            backend = _BACKENDS[name] = backend_of(name)
        return backend


def pool(name=None):
    """The pool of the Harness ``name`` (None: the first that has one), or None when it has none."""
    names = pooled()
    found = name if name is not None else (names[0] if names else None)
    return _backend(found).account_pool() if found in names else None


def title(name) -> str:
    """The name the owner reads for the pool of the Harness ``name``: the Harness's title (its spec's)."""
    return title_of(name)


def pools() -> list:
    """(Harness name, its pool) of each Harness that has one."""
    return [(name, _backend(name).account_pool()) for name in pooled()]
