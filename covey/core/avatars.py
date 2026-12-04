"""The avatars of the private chat's cards (docs/ui.md 5.3): which picture a speaker has, and the image keys Feishu gave them.

The pictures are in covey/assets/avatars/: ``butler.png`` for the butler (replace the file to change it) and ``POOL``
for the project leads; a topic has no picture, its T number is its badge (cards/ui.py topic_badge). A lead's picture is picked once from its project id and kept in
``<state>/avatars.json`` (``leads``: {chat: {project id: name}}): the id's stable hash picks one of the 20, a name another
project of the same chat has is passed over for the next free one, a project that no longer exists frees its name. The
same file holds the image keys (``keys``: {profile: {sha256 of the file: image_key}}), so a picture uploaded once is
used again, and one whose file changed is uploaded again (feishu/avatars.py). Nothing here does network."""
from __future__ import annotations

import hashlib
from pathlib import Path

from covey.core import projects
from covey.core.locks import shared_file_lock
from covey.core.state import read_for_write, read_object, write_json

BUTLER = "butler"
# DiceBear Moods (G), DiceBear Clay (M), the sea set: the names of the files without ".png".
POOL = ("G-1", "G-2", "G-3", "G-6", "G-7", "G-9",
        "M-2", "M-3", "M-5", "M-9", "M-11", "M-12",
        "sea-crab", "sea-jellyfish", "sea-octopus", "sea-puffer", "sea-sponge", "sea-starfish", "sea-turtle", "sea-whale")
ASSETS = Path(__file__).resolve().parents[1] / "assets" / "avatars"
FILE = "avatars.json"


def asset(name) -> Path | None:
    """The picture file of ``name`` (BUTLER or one of POOL); None for any other name or a missing file."""
    if name not in (BUTLER, *POOL):
        return None
    path = ASSETS / f"{name}.png"
    return path if path.is_file() else None


def digest(name) -> str:
    """The SHA-256 of ``name``'s picture file; '' without one."""
    path = asset(name)
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path else ""
    except OSError:
        return ""


def pick(project_id, taken=(), active_counts=None) -> str:
    """The name of POOL for ``project_id``: its hash's place, else the next one not in ``taken``. When every name in
    POOL has been taken (e.g. >20 historical projects) and ``active_counts`` ({name: count among active/paused
    projects}) is given, prefer an avatar unused by active projects, else the least-used active avatar in ring order."""
    start = int(hashlib.sha256(str(project_id).encode()).hexdigest(), 16) % len(POOL)
    ring = [POOL[(start + step) % len(POOL)] for step in range(len(POOL))]
    free = next((name for name in ring if name not in taken), None)
    if free is not None:
        return free
    if isinstance(active_counts, dict):
        unused_active = next((name for name in ring if active_counts.get(name, 0) == 0), None)
        if unused_active is not None:
            return unused_active
        return min(ring, key=lambda name: active_counts.get(name, 0))
    return POOL[start]


def _active_counts(state_dir, leads, exclude_pid=None) -> dict:
    """Counts of avatars currently used by ACTIVE/PAUSED projects in ``leads``."""
    counts = {}
    for pid, name in leads.items():
        if pid == exclude_pid or name not in POOL:
            continue
        rec = projects.read_record(state_dir, pid)
        if rec and projects.state_of(rec) in (projects.ACTIVE, projects.PAUSED):
            counts[name] = counts.get(name, 0) + 1
    return counts


def lead_name(state_dir, chat_id, project_id) -> str:
    """The name of the picture the lead of ``project_id`` has in ``chat_id`` (``pick`` the first time, then the one
    kept in <state>/avatars.json); '' when it cannot be kept (no state directory, a file that cannot be written)."""
    if not state_dir or not chat_id or not project_id:
        return ""
    path = Path(state_dir) / FILE
    try:
        with shared_file_lock(path):
            data = read_object(path)
            chats = data["leads"] if isinstance(data.get("leads"), dict) else {}
            leads = chats.get(chat_id) if isinstance(chats.get(chat_id), dict) else {}
            if leads.get(project_id) in POOL:
                return leads[project_id]
            # A project that is gone (no record) lets go of its picture.
            leads = {pid: name for pid, name in leads.items() if name in POOL and pid != project_id
                     and projects.read_record(state_dir, pid)}
            active_counts = _active_counts(state_dir, leads, project_id)
            name = pick(project_id, set(leads.values()), active_counts=active_counts)
            write_json(path, {**data, "leads": {**chats, chat_id: {**leads, project_id: name}}},
                       ensure_ascii=False, indent=1)
            return name
    except OSError:
        return ""


def set_lead_name(state_dir, chat_id, project_id, name) -> tuple[bool, str]:
    """Manually assign a picture from ``POOL`` to ``project_id`` in ``chat_id`` (v66); returns ``(changed, name)``."""
    if name not in POOL:
        raise ValueError("这个头像不在候选里")
    if not state_dir or not chat_id or not project_id:
        raise ValueError("缺少专项或会话信息")
    path = Path(state_dir) / FILE
    with shared_file_lock(path):
        data = read_for_write(path)
        chats = data["leads"] if isinstance(data.get("leads"), dict) else {}
        leads = chats.get(chat_id) if isinstance(chats.get(chat_id), dict) else {}
        if leads.get(project_id) == name:
            return False, name
        cleaned = {pid: pic for pid, pic in leads.items() if pic in POOL and pid != project_id
                   and projects.read_record(state_dir, pid)}
        cleaned[project_id] = name
        write_json(path, {**data, "leads": {**chats, chat_id: cleaned}}, ensure_ascii=False, indent=1)
        return True, name


def cached_key(state_dir, profile, name) -> str:
    """The image key Feishu gave ``profile`` for the current file of ``name``; '' when there is none."""
    found = digest(name)
    keys = read_object(Path(state_dir) / FILE).get("keys") if state_dir else None
    per = keys.get(str(profile or "")) if isinstance(keys, dict) else None
    key = per.get(found) if found and isinstance(per, dict) else ""
    return key if isinstance(key, str) else ""


def remember_key(state_dir, profile, name, key) -> None:
    """Keep ``key`` as the image key of the current file of ``name`` for ``profile``. Never raises."""
    found = digest(name)
    if not state_dir or not found or not key:
        return
    path = Path(state_dir) / FILE
    try:
        with shared_file_lock(path):
            data = read_object(path)
            keys = data["keys"] if isinstance(data.get("keys"), dict) else {}
            per = keys.get(str(profile or "")) if isinstance(keys.get(str(profile or "")), dict) else {}
            write_json(path, {**data, "keys": {**keys, str(profile or ""): {**per, found: key}}},
                       ensure_ascii=False, indent=1)
    except OSError:
        pass
