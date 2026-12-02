"""Where a bot's upgrader is (docs/deploy.md 定时自动升级): ``upgrade.json``, ``{"by", "status": [argv], "run": [argv]}``, how the
page's 版本与更新 and the daily COVEY_AUTO_UPGRADE check and upgrade one bot. app/panels/self_upgrade.py reads it; the installer that can
upgrade the bot writes it (service/installer.py and scripts/upgrade.sh for a core checkout, an extension's own installer for a
release).

One data home can hold several bots, each with a state directory of its own under one service root. A bot's upgrader is
``<its state dir>/upgrade.json``; ``<data home>/upgrade.json`` is the one from before (read by a Bridge whose state directory has
none, and by a Bridge of an older release). An installer writes the bot's own every time and the data home's only while that bot
is the only one of its service root: upgrading one bot of several never turns how another checks and upgrades itself into its
own (T1091). Stdlib and core/state.py only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from covey.core.state import atomic_write_bytes

NAME = "upgrade.json"
# What a bot's upgrades leave in its state directory, under FOLDER: the last check (app/panels/self_upgrade.py ``check``), the last
# upgrade from the page (``start``) and the day's attempt of the daily automatic upgrade (app/panels/auto_upgrade.py, AUTO_ENV).
FOLDER, STATUS, RUN, AUTO = "upgrade", "status.json", "run.json", "auto.json"
AUTO_ENV = "COVEY_AUTO_UPGRADE"


def places(home, state_dir=None) -> list:
    """Where the Bridge of ``state_dir`` looks for its upgrader, in order: the first of them that exists is it."""
    return ([Path(state_dir) / NAME] if state_dir else []) + [Path(home) / NAME]


def used(home, state_dir=None) -> Path | None:
    """The upgrader the Bridge of ``state_dir`` goes by (``places``: the first that exists); None when there is none."""
    return next((path for path in places(home, state_dir) if path.exists()), None)


def only_one(service_root, state_dir) -> bool:
    """Whether the service root registers no bot but the one of ``state_dir`` (``services/*.json`` with a ``state_dir``)."""
    mine = os.path.realpath(str(state_dir))
    for path in Path(service_root).joinpath("services").glob("*.json"):
        try:
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and found.get("state_dir") and os.path.realpath(str(found["state_dir"])) != mine:
            return False
    return True


def write(home, state_dir, record, *, alone, keep=lambda found: False) -> list:
    """``record`` as the upgrader of the bot of ``state_dir``, and as the data home's when the bot is ``alone`` in it. Nothing when
    the one the bot uses now (its own, else the data home's while it is alone there) is one ``keep(found)`` (its JSON object) says
    to leave, another installer's; never over such a file either. The paths written; OSError when one cannot be."""
    own = Path(state_dir) / NAME if state_dir else None
    shared = Path(home) / NAME

    def kept(path):
        try:
            found = json.loads(path.read_text())
        except (OSError, ValueError):
            return False
        return isinstance(found, dict) and bool(keep(found))

    used = own if own is not None and own.exists() else shared if alone else None
    if used is not None and kept(used):
        return []
    written = []
    for path in ([own] if own is not None else []) + ([shared] if alone else []):
        if kept(path):
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        # Not write_private_text: the data home's folder keeps its mode. No store note: not a record.
        atomic_write_bytes(path, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), notify=False)
        written.append(path)
    return written
