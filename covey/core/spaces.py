"""Spaces: the chats the Bridge works in, and what each is for. Standard library only; the decisions stay with
app/access.py (rule 11), which reads these settings.

- ``personal``: only the owner (and the owner's other accounts). A private chat with the bot, and each group listed
  in ``personal_groups`` (a project group of the owner's own).
- ``team``: a group that is open (app/access.py ``active``): colleagues @ the bot and its topic starts at once.
- ``proxy``: the group the proxy made (or a whitelisted one) for the contacts' topics (app/proxy/proxy.py).
- ``''``: not bound to anything (a group the bot is in that no @ opened: the owner is not in it, or never @-ed it there).

Settings come from the ``spaces`` section of harnesses.json (docs/configuration.md); a file without it is read as the
defaults, which behave as before spaces existed. The NAS profile's older keys are read as aliases (``ALIASES``) and
each is noted once at startup; the keys of its features that need the personal-space butler, menu card and
boards (``LATER``) are read and noted: personal groups have them without a switch.

Records (``<state>/spaces/<sha256(chat_id)>.json``): each bound group's ``kind`` and ``title``, written where the Bridge
learns them (app/panels/group_menu.py; the 设置 card's 群聊 tab, taken out by T987, wrote and showed them too), and what the web
page shows of a group (``note_group``: its name when Feishu gave it, its starters' names, whether the bot left it; docs/web.md
数据约定 v61). Decisions never read them.
"""
from __future__ import annotations

import dataclasses
import hashlib
from pathlib import Path

from covey.core import owner_identity
from covey.core.channel_ids import ACTOR_ID, CHAT_ID, FEISHU_OPEN_ID, WEB, parse_channel
from covey.core.locks import resource_lock
from covey.core.state import read_for_write, read_object, utc_now_iso, write_json

PERSONAL, TEAM, PROXY = 'personal', 'team', 'proxy'
OWNER_CHATS_FILE = 'owner-chats.json'
OPEN_ID = FEISHU_OPEN_ID
# old key -> the ``spaces`` field it stands for.
ALIASES = {'owner_only': 'allow_team_spaces', 'owner_aliases': 'owner_accounts', 'home_chat': 'notify_space',
           'agent_groups': 'personal_groups'}
# Read and noted, with no effect of their own: a personal group has its menu card, its boards and the status-line
# heads on answer cards, the butler's besides (app/panels/group_menu.py, app/panels/group_boards.py, app/turns/saved_send.py).
LATER = ('group_menu', 'group_boards', 'owner_headed')


@dataclasses.dataclass(frozen=True)
class Settings:
    owner_accounts: frozenset = frozenset()  # The owner's other open_ids in this app: each is the owner.
    notify_space: str = ''  # The chat notices go to; '' the owner's private chat.
    allow_team_spaces: bool = True  # False: no group is ever active; only personal spaces are served.
    personal_groups: frozenset = frozenset()  # Groups that are the owner's personal spaces.


DEFAULT = Settings()


def _list(value, pattern, what):
    if not isinstance(value, list) or not all(isinstance(v, str) and pattern.fullmatch(v) for v in value):
        kind = 'actor_ids' if pattern is ACTOR_ID else 'open_ids' if pattern is FEISHU_OPEN_ID else 'chat_ids'
        raise ValueError(f'{what} must be a list of {kind}')
    return frozenset(value)


def parse(config) -> tuple[Settings, list[str]]:
    """(the settings, one note per deprecated or not-yet-effective key) of a harnesses.json object. A ``spaces``
    field wins over the old key naming the same thing. A wrong type raises ValueError."""
    config = config if isinstance(config, dict) else {}
    section = config.get('spaces', {})
    if not isinstance(section, dict):
        raise ValueError('spaces must be an object')
    notes, found = [], dict(section)
    for old, new in ALIASES.items():
        if old in config:
            notes.append(f'harnesses.json key {old} is deprecated: write spaces.{new}'
                         + (' (false)' if old == 'owner_only' else ''))
            if new not in found:
                value = config[old]
                if old == 'owner_only':
                    if not isinstance(value, bool):
                        raise ValueError('owner_only must be true or false')
                    value = not value
                found[new] = value
    for key in LATER:
        if key in config:
            notes.append(f'harnesses.json key {key} is deprecated and has no effect of its own: a group in '
                         'spaces.personal_groups has it')
    allow = found.get('allow_team_spaces', True)
    if not isinstance(allow, bool):
        raise ValueError('allow_team_spaces must be true or false')
    notify = found.get('notify_space', '')
    if not isinstance(notify, str) or notify and not CHAT_ID.fullmatch(notify):
        raise ValueError('notify_space must be a chat_id')
    return Settings(owner_accounts=_list(found.get('owner_accounts', []), ACTOR_ID, 'owner_accounts'),
                    notify_space=notify, allow_team_spaces=allow,
                    personal_groups=_list(found.get('personal_groups', []), CHAT_ID, 'personal_groups')), notes


def space_of(settings: Settings, chat_id, *, private=False, proxy=False, active=False) -> str:
    """The kind of chat ``chat_id`` (KINDS, '' when unbound). ``private``: it is the owner's direct chat with the bot;
    ``proxy``: the proxy uses it; ``active``: it is an active group. Settings first, so a listed group is personal
    whatever else is true of it."""
    if chat_id and chat_id in settings.personal_groups:
        return PERSONAL
    if proxy:
        return PROXY
    if private:
        return PERSONAL
    return TEAM if active and settings.allow_team_spaces else ''


def is_agent_chat(settings: Settings, chat_id: str, private_chats, group=None) -> bool:
    """Whether ``chat_id`` is an owner agent space (personal group or owner private chat).

    ``group`` None: either; True: only a personal group; False: only a private chat.
    Shared by app/access.py ``Access.agent_chat`` and core/handoff_gate.py CLI checks.
    """
    chat = str(chat_id or '')
    if not chat:
        return False
    if chat in settings.personal_groups:
        return group is not False
    return group is not True and chat in private_chats


def config_path_from_argv(argv) -> Path | None:
    """Extract the last ``--harness-config`` path from a runner ``argv`` list, or None when absent."""
    if not isinstance(argv, (list, tuple)):
        return None
    found: Path | None = None
    items = list(argv)
    idx = 0
    while idx < len(items):
        raw = str(items[idx] or '')
        if raw == '--harness-config' and idx + 1 < len(items):
            value = str(items[idx + 1] or '').strip()
            if value:
                found = Path(value)
            idx += 2
            continue
        if raw.startswith('--harness-config='):
            value = raw.partition('=')[2].strip()
            if value:
                found = Path(value)
        idx += 1
    return found


def load_settings(config_path) -> tuple[Settings, bool]:
    """Read and parse ``spaces`` settings from ``config_path`` (harnesses.json).

    Returns ``(settings, True)`` when a readable JSON config was parsed, else ``(DEFAULT, False)``.
    """
    if not config_path:
        return DEFAULT, False
    path = Path(config_path)
    if not path.is_file():
        return DEFAULT, False
    try:
        raw = read_object(path)
        parsed, _ = parse(raw)
        return parsed, True
    except (OSError, ValueError):
        return DEFAULT, False


def owner_private_chats(state_dir, settings: Settings | None = None, owner: str = '') -> frozenset:
    """Owner private chats recorded in ``state_dir`` across primary space, channel chats, legacy chat and alt accounts.

    When ``settings`` is provided (parsed from harnesses.json), ``owner-chats.json`` honors ``settings.owner_accounts``
    exactly as app/access.py ``account_chats`` does; when ``settings`` is None, any valid saved account chat matching
    the owner is included (matching core/attention_scan.py ``owner_chats``).
    """
    if not state_dir:
        return frozenset()
    base = Path(state_dir)
    identity = owner_identity.read_identity(base)
    chats: set[str] = set()
    known_owners: set[str] = set()
    if owner:
        known_owners.add(str(owner).strip())
    if identity is not None:
        if identity.primary_space:
            chats.add(identity.primary_space)
        for _ch, ch_chat in identity.channel_chats:
            if ch_chat:
                chats.add(ch_chat)
        known_owners.update(identity.all_actors())
    saved_chat = read_object(base / owner_identity.OWNER_CHAT_FILE)
    chat_val = saved_chat.get('chat_id')
    saved_owner = str(saved_chat.get('owner') or '').strip()
    if isinstance(chat_val, str) and CHAT_ID.fullmatch(chat_val) and parse_channel(chat_val) != WEB:
        if not known_owners or not saved_owner or saved_owner in known_owners:
            chats.add(chat_val)
    saved_accounts = read_object(base / OWNER_CHATS_FILE)
    acct_map = saved_accounts.get('chats')
    acct_owner = str(saved_accounts.get('owner') or '').strip()
    owner_ok = not known_owners or not acct_owner or acct_owner in known_owners
    if isinstance(acct_map, dict) and owner_ok:
        for user, acct_chat in acct_map.items():
            if settings is not None and user not in settings.owner_accounts:
                continue
            if isinstance(acct_chat, str) and CHAT_ID.fullmatch(acct_chat):
                chats.add(acct_chat)
    return frozenset(c for c in chats if isinstance(c, str) and CHAT_ID.fullmatch(c))


SPACES_DIR = 'spaces'


def space_path(state_dir, chat_id):
    return state_dir / SPACES_DIR / (hashlib.sha256(chat_id.encode()).hexdigest() + '.json')


def read_space(state_dir, chat_id) -> dict:
    """The record of ``chat_id`` (``chat_id``, ``kind``, ``title``, ``noted_at``); {} when none."""
    if not chat_id or state_dir is None:
        return {}
    record = read_object(space_path(state_dir, str(chat_id)))
    return record if record.get('chat_id') == chat_id else {}


def save_space(state_dir, chat_id, kind, title='') -> dict:
    """``chat_id`` noted as a ``kind`` space (a ``title`` '' keeps the one noted); written only when it changed, under the
    record's lock. The record as it is now."""
    path = space_path(state_dir, chat_id)
    with resource_lock('space', str(path)):
        record = read_space(state_dir, chat_id)
        # The fields ``note_group`` keeps (the web page's) stay as they are.
        new = {**record, 'chat_id': chat_id, 'kind': kind, 'title': title or record.get('title', ''),
               'noted_at': record.get('noted_at') or utc_now_iso()}
        if (new['kind'], new['title']) != (record.get('kind'), record.get('title')):
            write_json(path, new, ensure_ascii=False, indent=2)
            return new
        return record


NAMES_KEPT = 200  # The people whose names a group's record keeps (``note_group``): the newest.


def note_group(state_dir, chat_id, *, kind='', title=None, names=None, roster=False, left=None, dismissed=None) -> dict:
    """What the web page shows of group ``chat_id`` (docs/web.md 数据约定 v61), noted where the Bridge learns it: its
    ``title`` (Feishu's name for it; ``title_at`` when Feishu last said it), ``names`` (open_id -> name of the people who
    speak or start topics there, merged in, the newest NAMES_KEPT kept; ``roster``: they are Feishu's member list of it,
    and ``names_at`` notes when, for app/access.py learn_name to read it again after a while) and ``left`` (Feishu says the bot is not in it; False takes
    it off) and ``dismissed`` (topic id -> {group, at, by}: the owner's 不管了 on the web page for a topic of the group, merged
    in, the newest NAMES_KEPT kept; a group keeps no board record of its own). None leaves a field as it is; ``kind`` '' keeps
    the noted one (a new record is ``team``). Written only when
    something changed, under the record's lock; no decision reads it. The record as it is now; a file there that cannot be
    read is left as it is (core/state.py Unreadable, raised)."""
    path = space_path(state_dir, chat_id)
    with resource_lock('space', str(path)):
        record = read_for_write(path)
        record = record if record.get('chat_id') == chat_id else {}
        new = {**record, 'chat_id': chat_id, 'kind': kind or record.get('kind') or TEAM,
               'title': record.get('title', ''), 'noted_at': record.get('noted_at') or utc_now_iso()}
        if title is not None and str(title).strip():
            new.update(title=str(title).strip()[:100], title_at=utc_now_iso())
        if names:
            kept = dict(record.get('names')) if isinstance(record.get('names'), dict) else {}
            for who, name in names.items():
                if ACTOR_ID.fullmatch(str(who or '')) and str(name or '').strip():
                    kept.pop(who, None)
                    kept[who] = str(name).strip()[:40]
            new['names'] = dict(list(kept.items())[-NAMES_KEPT:])
            if roster:
                new['names_at'] = utc_now_iso()
        if dismissed:
            kept = dict(record.get('dismissed')) if isinstance(record.get('dismissed'), dict) else {}
            for topic, value in dismissed.items():
                if isinstance(value, dict) and str(topic or '').strip():
                    kept.pop(topic, None)
                    kept[str(topic)] = dict(value)
            new['dismissed'] = dict(list(kept.items())[-NAMES_KEPT:])
        if left is True:
            new['left'] = True
        elif left is False:
            new.pop('left', None)
        if new != record:
            write_json(path, new, ensure_ascii=False, indent=2)
            return new
        return record
