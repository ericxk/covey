"""What the owner adds to a role's rules (我的追加): ``<state>/rules/<role>.md`` for the butler (管家) and the lead
(负责人), said every turn after that role's own rules, which stay as each release has them (they hold the read-only lead,
the deploy batch and the five kinds to ask about, and change with the release). The owner adds, never edits them; taking
the file away (``reset``) is the defaults again. A save keeps the text it replaces (``KEPT`` of them, ``history/``).

The text is in the role's rules at the system level (app/rules_sent.py): a change reaches a session as one OVERRIDE, then
its prefix is still the same each turn. Only the standard library: the web's settings and the bridge both read it.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.core.state import write_private_text

ROLES = ("butler", "lead")
FOLDER = "rules"
HISTORY = "history"
LIMIT = 1500  # Characters of a role's addition: more is refused at a save and cut when read (a file written by hand).
KEPT = 20
HEADS = {"butler": "[主人追加的管家做法]", "lead": "[主人追加的负责人做法]"}
NOTE = "（主人自己加的，每一轮都带；和上面的规则冲突时以上面的为准）"


def path(state_dir, role: str) -> Path:
    if role not in ROLES:
        raise ValueError(f"没有这个角色：{role}")
    return Path(state_dir) / FOLDER / f"{role}.md"


def read(state_dir, role: str) -> str:
    """The owner's addition to ``role``'s rules, stripped and at most LIMIT characters; '' with none, an unknown role or
    a file that cannot be read."""
    try:
        text = path(state_dir, role).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError, ValueError):
        return ""
    return text.strip()[:LIMIT].strip()


def block(state_dir, role: str) -> str:
    """``role``'s addition as its rules end with it: HEADS, NOTE and the text; '' with none."""
    text = read(state_dir, role)
    return f"{HEADS[role]}{NOTE}\n{text}" if text else ""


def with_addition(rules: str, state_dir, role: str) -> str:
    """``rules`` (the role's own) and, after them, the owner's addition (``block``) when there is one."""
    added = block(state_dir, role) if state_dir else ""
    return f"{rules}\n{added}" if added else rules


def save(state_dir, role: str, text: str, *, now: float | None = None) -> dict:
    """``text`` as ``role``'s addition (stripped; '' takes it away, as ``reset``), the text it replaces kept first in
    ``history/``. ValueError past LIMIT. {"changed", "kept"}: whether it changed, the kept copy's name ('' for none)."""
    target = path(state_dir, role)
    text = str(text or "").strip()
    if len(text) > LIMIT:
        raise ValueError(f"追加的做法最多 {LIMIT} 字（现在 {len(text)} 字），没有保存")
    before = read(state_dir, role)
    if text == before:
        return {"changed": False, "kept": ""}
    kept = _keep(state_dir, role, before, time.time() if now is None else now) if before else ""
    if text:
        write_private_text(target, text + "\n")
    else:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
    return {"changed": True, "kept": kept}


def reset(state_dir, role: str, *, now: float | None = None) -> dict:
    """``role`` back to its own rules alone: the addition taken away, kept in ``history/`` first."""
    return save(state_dir, role, "", now=now)


def _keep(state_dir, role: str, text: str, now: float) -> str:
    folder = Path(state_dir) / FOLDER / HISTORY
    name = f"{role}-{time.strftime('%Y%m%d-%H%M%S', time.localtime(now))}.md"
    write_private_text(folder / name, text + "\n")
    copies = sorted(folder.glob(f"{role}-*.md"))
    for old in copies[:-KEPT]:
        try:
            old.unlink()
        except OSError:
            pass
    return name
