"""The 设置 card's 仓库 tab (``repos_card``, app/launch/workspace_manager.py), read only: the home, how many repositories the map has,
and the web page's link, or without the page the repositories' names, states and 用途. What is left of the retired 工作区 card,
which no entry sends any more (an older card's buttons say 已下线, app/launch/workspace_manager.py): the shape of its buttons
(``MANAGER_PREFIX``, ``row_key``) and what the web page's old 工作区 page takes (``list_entries``, ``tag_words``, ``tail``)."""
from __future__ import annotations

import hashlib

from covey.core import devices
from covey.cards import ui
from covey.core.text import literal
from covey.cards.elements import md, note, panel_header, styled_panel, tag

# The retired card's buttons: bridge_wsm_<token>:<revision>:<verb>-<key>, the key naming the workspace (row_key).
MANAGER_PREFIX = 'bridge_wsm_'
REPOS_TITLE = '仓库'
STATUS_WORDS = {'active': ('可写', 'green'), 'readonly': ('只读', 'neutral'), 'frozen': ('已冻结', 'red')}  # core/repomap.py STATUSES.
REPOS_LIMIT = 30  # The most repositories the tab names.
REPOS_NOTE = '这一页只读。仓库的用途、状态和清理 worktree 在网页设置里的「工作空间」里管。'
REPOS_NO_WEB = '当前未开启网页工作台，此处仅可查看状态与用途；开启网页工作台后，可在设置 → 工作空间中修改。'
REPOS_EMPTY = '还没有登记仓库：新话题都从主目录开始。'


def row_key(name):
    """A row button's key: the name's hash, so a click acts on its row's workspace however the list
    moved since it was drawn (a task's start reorders it)."""
    return hashlib.sha256(name.encode('utf-8')).hexdigest()[:12]


def ordered_names(config):
    """The launch card's menu order: most recently used first."""
    return sorted(config['workspaces'], key=lambda name: -config.get('recent', {}).get(name, 0))


def list_entries(config, status):
    """The card's order: the default first, then the launch card's."""
    names = sorted(ordered_names(config), key=lambda name: name != config['default'])
    return [{'name': name, 'path': config['workspaces'][name], 'state': status.get(config['workspaces'][name]),
             'used': config.get('recent', {}).get(name),
             # A device's workspace (alias:path) says so; none exist unless devices are on.
             **({'device': config['workspaces'][name].partition(':')[0]}
                if devices.is_device_value(config['workspaces'][name]) else {})} for name in names]


def tail(path, size=120):
    return path if len(path) <= size else '…' + path[-(size - 1):]


def tag_words(entry, default):
    """The row's tags as (text, colour): the card's and the web page's."""
    return ([('兜底', 'neutral')] if entry['name'] == default else []) + (
        [('设备 ' + entry['device'], 'blue')] if entry.get('device') else []) + (
        [('目录不存在', 'red')] if entry['state'] is False else [('未确认', 'neutral')] if entry['state'] is None else [])


def repos_card(token, view, *, home, items, link='', top=()):
    """The 仓库 tab: ``home`` the home's tail, ``items`` the map's repositories ({name, status, note, tail}), ``link`` the web page's
    仓库 page (core/web_sync.py page_url; '' without the page). With the link: the home, the count and the link; without it the
    names, states and 用途 as well, REPOS_LIMIT of them. No button (a tap on the tab row draws it again): ``token`` is the card's
    only for the tab row (``top``)."""
    del token
    elements = list(top)
    if view.get('notice'):
        elements.append(ui.receipt(view['notice']))
    elements.append(md(f"**主目录**　{literal(home)}" if home else '**主目录**　（没有）'))
    elements.append(md(f"**仓库**　{len(items)} 个"))
    if link:
        elements += [md(f"[在网页设置里的「工作空间」看和改]({link})"), note(REPOS_NOTE)]
    else:
        for each in items[:REPOS_LIMIT]:
            word, colour = STATUS_WORDS.get(each.get('status'), ('可写', 'green'))
            extra = f" · {literal(each['note'])}" if each.get('note') else ''
            elements.append(md(f"**{literal(each['name'])}** {tag(word, colour)}{extra}"))
        if len(items) > REPOS_LIMIT:
            elements.append(note(f'……其余 {len(items) - REPOS_LIMIT} 个未列出'))
        if not items:
            elements.append(note(REPOS_EMPTY))
        elements.append(note(REPOS_NO_WEB))
    return styled_panel(panel_header('workspaces', REPOS_TITLE, f'{len(items)} 个仓库'), elements, REPOS_TITLE)
