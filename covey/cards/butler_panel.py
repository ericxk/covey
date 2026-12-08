"""The 管家 settings card (app/butler/butler_panel.py), in the bot menu panels' style: the owner changes the butler's
 settings (core/butler_settings.py) on it, on one page, the 设置 card's tab 配置 (cards/settings_hub.py CONFIG; the pages
管家, 新话题 and 模型 it took the place of are retired into it), a section a use (``config_page``): 新话题 (what every
new topic is preselected with, the launch card's and the topics the butler opens alike: line one Harness, 供应商, 模型,
思考预算), 管家 (line one the same four, when to compact; its 私聊顶层的消息 row is retired, MODE_KINDS), titled 管家和负责人
with COVEY_PROJECTS=1: a project's lead runs on the same (app/project/lead_harness.py, T982; the 专项负责人 section of its own is
retired, LEAD_KINDS) and under 更多 子 Agent, which every Claude Code turn the Bridge starts
follows, the butler's too (backends/claude/subagents.py). The Harness, 供应商, 模型 and 思考预算 rows offer what the launch card's do
(core/menu_choice.py tiers, budget_options). There is no 工作区 row, 运行方式 row or 用途 input any more (a new topic starts in the home;
the repositories are the 设置 card's 仓库 tab and the web page's): a click on an old button gets app/card_actions.py
MOVED_CARDS's line. A card of its own
(from before the 设置 card, gen 286) shows the pages one under the other.

No select: a choice is a settings-list row (cards/launch_config.py setting_row) whose options open under it in
the client, two tiles to a line (``tile_lines``, setting_line); a tap records the option and redraws the whole card. Every value says the state it sets, so a click
on an older card or revision still does what it says. The fold IDs take the revision, so a redraw closes the row.
"""
from __future__ import annotations

from covey.cards import ui
from covey.core.text import literal
from covey.cards.elements import (CARD_BYTES, CARD_NODES, collapsible, fits, grey, md, note, panel_header,
                                            section, shown_width, styled_panel, unframed)
from covey.cards.launch_config import (DEFAULT, Setting, tap, harness_setting, known,
                                                setting_line, setting_row, settings_block,
                                                tier_rows)
from covey.core.menu_choice import butler_harnesses, default_entry, entry_of, models_of, tiers
from covey.cards.settings_hub import BUTLER, CONFIG, ICONS, TITLES, WEB_GO, successor
from covey.core.butler_settings import COMPACT_TOKENS, REPLY_DOCS, SUBAGENTS as SUBAGENT_MODES
from covey.core.workspaces import RUN_MODES

ENABLE = 'bridge_main_enable'  # Retired (MODE_KINDS): an older card's 开启/关闭 of the butler and the mode's 确定改.
MODEL = 'bridge_main_model'
EFFORT = 'bridge_main_effort'
PROVIDER = 'bridge_main_provider'
COMPACT = 'bridge_main_compact'
HARNESS = 'bridge_main_harness'  # The butler's own Harness (core/butler_settings.py Settings.harness).
TOPIC_HARNESS = 'bridge_main_topic_harness'
TOPIC_PROVIDER = 'bridge_main_topic_provider'
TOPIC_MODEL = 'bridge_main_topic_model'
TOPIC_EFFORT = 'bridge_main_topic_effort'
SUBAGENTS = 'bridge_main_subagents'
REPLY_DOC = 'bridge_main_reply_doc'  # 长回答 (core/butler_settings.py REPLY_DOCS), bot-wide.
# Web-only personal preferences stored in main-thread.json (not shown on the compact Feishu settings card).
DIGEST_TIMES = 'bridge_main_digest_times'
QUIET_HOURS = 'bridge_main_quiet_hours'
AUTO_UPGRADE = 'bridge_main_auto_upgrade'
# Optional backup scheduler model for butler and project leads (web-only settings rows; default off).
BACKUP_HARNESS = 'bridge_main_backup_harness'
BACKUP_PROVIDER = 'bridge_main_backup_provider'
BACKUP_MODEL = 'bridge_main_backup_model'
BACKUP_EFFORT = 'bridge_main_backup_effort'
BACKUP_RESTORE = 'bridge_main_backup_restore'
BACKUP_OFF = 'off'
BACKUP_OFF_LABEL = '不设（关闭）'
BACKUP_NOTE = ('仅对管家和专项负责人生效：主力模型撞额度耗尽或持续限流且确认命中当前活跃子池时，自动切到这里继续处理；'
               '普通干活话题不会擅自换模型。默认不设，与原体验一致。')
# Retired (docs/legacy.md 直接开工): a click on an older card's button says so (RETIRED_NOTICE) and changes nothing.
START = 'bridge_main_start'
START_ROW = 'bridge_main_start_row'
RETIRED_KINDS = frozenset({START, START_ROW})
# Retired (docs/legacy.md 私聊顶层的消息): the private chat mode's row and its 确定改 (an older card's 开启/关闭 too). A click on an
# older card's says MODE_RETIRED and changes nothing: whether the butler serves the chat is COVEY_BUTLER's alone.
MODE = 'bridge_main_mode'
MODE_KINDS = frozenset({MODE, ENABLE})
SECTION = 'bridge_main_section'  # 配置's 展开 of a closed section (SECTIONS): the view's ``open``, no setting.
# Retired (T982): 专项负责人's own rows. A lead runs on the butler's setting, one for both (app/project/lead_harness.py): a click on an
# older card's row says LEAD_RETIRED, changes nothing and opens the 管家和负责人 section.
LEAD_HARNESS = 'bridge_main_lead_harness'
LEAD_PROVIDER = 'bridge_main_lead_provider'
LEAD_MODEL = 'bridge_main_lead_model'
LEAD_EFFORT = 'bridge_main_lead_effort'
LEAD_KINDS = frozenset({LEAD_HARNESS, LEAD_PROVIDER, LEAD_MODEL, LEAD_EFFORT})
# 辅助模型 (core/butler_settings.py AssistChoice, app/assist.py): which Harness the background model calls go through.
ASSIST = 'bridge_main_assist_harness'
# With a Harness named there, its 供应商, 模型 and 思考预算 as the sections above (T924: one setting for every background call).
ASSIST_PROVIDER = 'bridge_main_assist_provider'
ASSIST_MODEL = 'bridge_main_assist_model'
ASSIST_EFFORT = 'bridge_main_assist_effort'
ASSIST_AUTO, ASSIST_NONE = 'auto', 'none'  # app/assist.py AUTO, NONE: the row's two choices that are not a Harness.
ASSIST_WORDS = {ASSIST_AUTO: '自动（跟随管家）', ASSIST_NONE: '不用模型（只按规则）'}
ROWS = frozenset({ASSIST, HARNESS, MODEL, EFFORT, PROVIDER, COMPACT, TOPIC_HARNESS, TOPIC_PROVIDER, TOPIC_MODEL, TOPIC_EFFORT,
                  SUBAGENTS, REPLY_DOC, ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT})  # Settings-list rows: the value's ``option`` is the choice.
# The 工作区 rows, the 运行方式 row, 保存用途 and 记住的工作区 are not kinds of this card any more (app/card_actions.py
# WORKSPACE_KINDS): a click on an older card's gets MOVED_CARDS's line before any panel.
KINDS = ROWS | RETIRED_KINDS | MODE_KINDS | LEAD_KINDS | {SECTION}
# 配置's sections that open one at a time (the card has room for one's options, CardKit's element budget): the view's
# ``open`` names it, OPEN_FIRST when it names none. A closed one is its heading, 展开 and one grey line of what it holds.
TOPIC_PART, BUTLER_PART, ASSIST_PART = 'topic', 'butler', 'assist'
SECTIONS = {TOPIC_PART: '新话题', BUTLER_PART: '管家', ASSIST_PART: '辅助模型'}
# The 管家 section's title by who runs on it (``section_title``): the butler, the projects' leads, or both (T982).
ROLES, LEAD_ONLY = '管家和负责人', '负责人'

OPEN_FIRST = TOPIC_PART
# The section a row is in: a click on it opens that section (a card drawn before the sections names any row).
PART_OF = {**dict.fromkeys((TOPIC_HARNESS, TOPIC_PROVIDER, TOPIC_MODEL, TOPIC_EFFORT, *RETIRED_KINDS), TOPIC_PART),
           **dict.fromkeys((HARNESS, PROVIDER, MODEL, EFFORT, COMPACT, MODE, ENABLE, *LEAD_KINDS), BUTLER_PART),
           **dict.fromkeys((ASSIST, ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT), ASSIST_PART)}
# The page each button is on: a click on a card drawn before the pages, on one of the retired pages 管家, 新话题 and 模型
# or on the retired 其他 or 工作区 redraws the page of its row now (配置).
PAGE_OF = dict.fromkeys(KINDS, CONFIG)

TITLE = '管家'  # A card of its own; on the 设置 card each page's title and icon (cards/settings_hub.py TITLES, ICONS).
ICON = 'robot_outlined'
CLAUDE = 'claude'  # Claude Code: the 子 Agent row is its alone (its subagents' model, app/butler/butler_panel.py claude_used).
COMPACT_CHOICES = (0, 100_000, 200_000, 300_000)
SUBAGENT_LABELS = {'light': '轻量（Sonnet，搜索用 Haiku）', 'same': '跟主模型'}  # core/butler_settings.py SUBAGENTS.
FOLLOW = {'last': '跟上次一样', 'bridge': '系统默认'}  # app/butler/butler_topics.py LAST, BRIDGE.
# The 模型 row's: no 默认 beside the catalog's own "Default (recommended)" (ACCEPT-325 问题 2).
MODEL_FOLLOW = FOLLOW
NOTE_LENGTH = 100  # Characters of a workspace's line.
OPTIONS = 12  # The most options a row lists at first; fewer when the card would not fit.
SHORT = 6  # Rows are cut to this many options.
# The 新话题默认 模型 row lists up to this many, the whole list of most catalogs (13 models in one catalog), and is
# cut last: the owner checks it against the launch card's.
MODEL_ROWS = 24
NODES, BYTES = CARD_NODES - 10, CARD_BYTES - 2000  # The header is outside.
NOTE = '只有你能改这张卡；管家按这些设置开话题，自己改不了。'  # A card of its own (gen 286).
# The web page's old 工作区 page's last line (app/web/web_settings.py, for a page that still draws it).
WORKSPACE_NOTE = '管家按用途挑工作区。'
# 新话题's first line: the page preselects every new topic (app/launch/preselection.py, app/butler/butler_topics.py).
TOPIC_NOTE = '你自己开的、管家开的话题都照这些预选；启动卡上还能改。'
# The line under the 子 Agent row: what it is (its label names Claude Code; when it takes effect is the row's own line, app/butler/butler_panel.py
# takes_effect, and the card's receipt).
SUBAGENT_NOTE = '主模型派出去分头搜代码、查资料的子 Agent 用哪个模型；改文件和拿主意仍由主模型做。'
SUBAGENT_LABEL = 'Claude Code 子 Agent'  # Only Claude Code turns have them (backends/claude/subagents.py).
REPLY_DOC_LABEL = '长回答'
REPLY_DOC_LABELS = {'card': '整段显示在卡片上', 'doc': '超过 3000 字转成云文档'}  # core/butler_settings.py REPLY_DOCS.
REPLY_DOC_NOTE = ('长回答：转成云文档时，卡上只留结论和要你定的，最后一行打开全文；群里的文档本群成员能看，'
                  '私聊的只有你能看。建不成文档时照旧整段显示。')
# The line under the 管家和负责人 section's rows with COVEY_PROJECTS=1 (app/project/lead_harness.py follow).
ROLES_NOTE = ('管家和各专项的负责人都用这一套，改了下一轮起生效（换 Harness 等手上那一轮做完、开新会话）；'
              '专项卡上单独「换配置」过的负责人，下次改这里时一起跟上。')
LEAD_RETIRED = '「专项负责人」一段已并进「管家和负责人」：负责人和管家用同一套配置，这次点击没有改设置。'
# 辅助模型's line under its rows (app/assist.py), then what it runs on now (app/assist.py describe).
ASSIST_NOTE = ('分流、整理专项、自动记记忆共用此配置；选“自动”则跟随管家（Harness、模型、思考预算），'
               '手动指定后仅使用所选模型，不可用时不调模型并说明原因。')
RETIRED_NOTICE = '直接开工已下线：管家开的话题一律直接开工，这一项不用再设。'
MODE_RETIRED = '「私聊顶层的消息」这一项已下线：私聊顶层的消息一律交给管家，这次点击没有改设置。'
# The pages' last line where the butler cannot change them (ACCEPT-325 问题 3), once a page.
LOCKED = '这些只有你能改，管家自己改不了。'


def compact_text(tokens):
    return '关' if tokens == 0 else f'{tokens / 10000:g} 万'


def follow_text(parts, names=FOLLOW):
    """What an empty 新话题默认 row resolves to: ``parts`` (text, source) as app/butler/butler_topics.py resolve found them
    with the row and the rows under it empty, each run of one source after its name (``names``), '跟随上次：opus ·
    max' or 'Bridge 默认：sonnet · medium'."""
    shown, head = [], ''
    for text, source in parts:
        name = names.get(source, '')
        shown.append(f'{name}：{text}' if name and name != head else text)
        head = name or head
    return ' · '.join(shown)


def butler_setting_list(settings, choices, limit, workspaces=()):
    """The butler's own rows: its Harness (those that can run it, butler_harnesses; the current one kept), then 供应商, 模型 and 思考预算 as a new topic's of that Harness (tier_rows without
    empty choices: each names what it runs; a model saved before, '', is drawn 未选 and its budgets are
    default_entry's) and 压缩阈值 where the Bridge compacts it. ``workspaces``
    is no row's any more (the 工作区 row is gone; the butler starts in the home); the argument stays for the callers."""
    harness, model = settings.butler_harness, settings.model
    offered = butler_harnesses(choices)
    rows = [Setting('harness', 'Harness', HARNESS, harness,
                    known(list(offered.items()), harness, tiers(choices, harness)[0].get(harness) or harness))]
    entry = entry_of(choices, harness, model) if model else default_entry(choices, harness)
    rows += tier_rows(choices, harness, model, settings.effort, entry, keys=('provider', 'model', 'effort'),
                      kinds=(PROVIDER, MODEL, EFFORT), limit=limit, empty=False)
    compact = settings.compact_tokens
    if compacts(choices, harness):
        rows.append(Setting('compact', '压缩阈值', COMPACT, str(compact),
                            known([(str(t), compact_text(t)) for t in COMPACT_CHOICES], str(compact), compact_text(compact))))
    return rows


def compacts(choices, harness):
    """Whether the Bridge compacts the butler's session on ``harness``: one of its menu entries says so
    (app/launch_models.py ``compaction``, set on every entry of a Harness whose capabilities have it). An entry without
    the field, or a Harness the menu does not list, does not: no Harness is taken to compact by its name."""
    entries = [entry for key, entry in choices.items() if (entry.get('harness') or key.partition(':')[0]) == harness]
    return any(entry.get('compaction') for entry in entries)


def harness_title(choices, harness, titles=None):
    """The title of ``harness``: its menu entries' (core/menu_choice.py tiers), else ``titles``' (name -> the title its
    spec declares, the Bridge's enabled Harnesses: app/butler/butler_panel.py), else its name."""
    return tiers(choices, harness)[0].get(harness) or (titles or {}).get(harness) or harness


def harness_line(settings, choices, titles=None):
    """The butler's Harness, a line of the settings list that opens nothing, on a card of its own (gen 286)."""
    title = harness_title(choices, settings.butler_harness, titles)
    return {**md(f"{grey('Harness')}　{title}"), 'margin': '7px 0px 13px 0px'}


def topic_settings(defaults, choices, workspaces, limit, follows=None, models=None, fallback=None, butler=True):
    """``follows``: {row key: text} of what an empty row resolves to now (follow_text); 默认 without. ``models``: the
    模型 row's own limit (``limit`` without). ``fallback``: the menu entry an empty 模型 row runs now, whose budgets
    the 思考预算 row offers (none without, as with no Harness). ``workspaces`` and ``butler`` are no row's any more (no 工作区 or
    运行方式 row). The Harness row, then, with one chosen, tier_rows."""
    follows = follows or {}
    harness, model = defaults.harness, defaults.model
    rows = [harness_setting('t_harness', TOPIC_HARNESS, harness, choices,
                            first=[('', follows.get('t_harness') or DEFAULT)])]
    if harness:
        rows += tier_rows(choices, harness, model, defaults.effort, entry_of(choices, harness, model) if model else fallback,
                          keys=('t_provider', 't_model', 't_effort'), kinds=(TOPIC_PROVIDER, TOPIC_MODEL, TOPIC_EFFORT),
                          limit=models or limit, follows=follows)
    return rows


def subagent_setting(settings):
    """The 子 Agent row (core/butler_settings.py SUBAGENTS), bot-wide: every Claude Code turn's subagents."""
    return Setting('subagent', SUBAGENT_LABEL, SUBAGENTS, settings.subagents,
                   [(mode, SUBAGENT_LABELS[mode]) for mode in SUBAGENT_MODES])


DIGEST_CHOICES = (('09:30,21:30', '早晚 09:30、21:30（默认）'), ('09:30', '仅早上 09:30'), ('21:30', '仅晚上 21:30'), ('off', '关闭'))
QUIET_CHOICES = (('', '跟随早晚汇总（默认）'), ('22:00-09:00', '22:00–09:00'), ('23:00-08:30', '23:00–08:30'), ('off', '关闭'))
AUTO_UPGRADE_CHOICES = (('', '关闭'), ('04:00', '每天 04:00'), ('05:00', '每天 05:00'), ('06:00', '每天 06:00'))


def reply_doc_setting(settings):
    """The 长回答 row (core/butler_settings.py REPLY_DOCS), bot-wide: how every long reply goes out (app/turns/reply_docs.py)."""
    return Setting('reply_doc', REPLY_DOC_LABEL, REPLY_DOC, settings.reply_doc,
                   [(mode, REPLY_DOC_LABELS[mode]) for mode in REPLY_DOCS])


def digest_times_setting(settings):
    """早晚汇总 schedule row for web settings, keeping any custom migrated time."""
    current = settings.digest_times
    label = f"自定义（{current.replace(',', '、')}）" if current != 'off' else '关闭'
    return Setting('digest_times', '早晚汇总', DIGEST_TIMES, current, known(list(DIGEST_CHOICES), current, label))


def quiet_hours_setting(settings):
    """夜间免打扰 window row for web settings, keeping any custom migrated window."""
    current = settings.quiet_hours
    label = f"自定义（{current.replace('-', '–')}）" if current not in ('', 'off') else current
    return Setting('quiet_hours', '夜间免打扰', QUIET_HOURS, current, known(list(QUIET_CHOICES), current, label))


def auto_upgrade_setting(settings):
    """定时自动升级 daily time row for web settings, keeping any custom migrated time."""
    current = settings.auto_upgrade
    label = f"每天 {current}" if current else '关闭'
    return Setting('auto_upgrade', '定时自动升级', AUTO_UPGRADE, current, known(list(AUTO_UPGRADE_CHOICES), current, label))


def assist_setting(assist):
    """辅助模型's Harness row (app/assist.py offered, current): 自动（跟随管家）, each Harness that answers one question by
    itself, 不用模型."""
    options = list(assist.get('options') or ())
    current = str(assist.get('current') or ASSIST_AUTO)
    return Setting('assist', 'Harness', ASSIST, current, known(options, current, ASSIST_WORDS.get(current, current)))


def assist_setting_list(settings, choices, limit, assist):
    """辅助模型's rows (core/butler_settings.py AssistChoice): its Harness row (``assist_setting``), and with a Harness named
    its 供应商, 模型 and 思考预算 as 专项负责人's (tier_rows without empty choices: each names what it runs)."""
    rows = [assist_setting(assist)]
    choice = settings.assist
    if choice.harness and not choice.off:
        entry = entry_of(choices, choice.harness, choice.model) if choice.model else default_entry(choices, choice.harness)
        rows += tier_rows(choices, choice.harness, choice.model, choice.effort, entry,
                          keys=('a_provider', 'a_model', 'a_effort'), kinds=(ASSIST_PROVIDER, ASSIST_MODEL, ASSIST_EFFORT),
                          limit=limit, empty=False)
    return rows


def backup_setting_list(settings, choices, limit):
    """Backup scheduler model rows for butler and project leads (default off; shows tier rows once a Harness is picked)."""
    choice = settings.fallback
    offered = butler_harnesses(choices)
    current = choice.harness if choice.harness else BACKUP_OFF
    options = [(BACKUP_OFF, BACKUP_OFF_LABEL), *offered.items()]
    fallback_label = tiers(choices, choice.harness)[0].get(choice.harness) or choice.harness if choice.harness else BACKUP_OFF_LABEL
    rows = [Setting('b_harness', 'Harness', BACKUP_HARNESS, current, known(options, current, fallback_label))]
    if choice.harness:
        entry = entry_of(choices, choice.harness, choice.model) if choice.model else default_entry(choices, choice.harness)
        rows += tier_rows(choices, choice.harness, choice.model, choice.effort, entry,
                          keys=('b_provider', 'b_model', 'b_effort'),
                          kinds=(BACKUP_PROVIDER, BACKUP_MODEL, BACKUP_EFFORT),
                          limit=limit, empty=False)
    return rows


def assist_note(assist):
    """The line under 辅助模型's row: ASSIST_NOTE, then what it runs on now."""
    words = str(assist.get('words') or '')
    return note(ASSIST_NOTE + (words if words else ''))


# The rows of a section in the order the owner set, two tiles to a line (``tile_lines``): Harness, 供应商 / 模型, 思考预算 / then
# the rest (管家: 压缩阈值). A choice whose words are long
# (``wide``) takes a line of its own, as wide as the card.
MODEL_KEYS = frozenset({'harness', 'provider', 'model', 'effort', 't_harness', 't_provider', 't_model', 't_effort',
                        'b_harness', 'b_provider', 'b_model', 'b_effort',
                        'assist', 'a_provider', 'a_model', 'a_effort'})
WIDE = 16  # Display width (a CJK character is two) of a choice past which its tile is a line of its own.


def shown_value(setting):
    """What a settings row shows as chosen, as setting_row draws it closed."""
    return dict(setting.options).get(setting.current, setting.current or '未选')


def wide(setting):
    """Whether ``setting``'s choice is too long for half a card (a workspace's name, 子 Agent's words)."""
    return shown_width(shown_value(setting)) > WIDE


def lines(settings_):
    """``settings_`` as two lines, the web page's (app/web/web_settings.py rows_of): the model's rows, the others."""
    found = [[s for s in settings_ if s.key in MODEL_KEYS], [s for s in settings_ if s.key not in MODEL_KEYS]]
    return [line for line in found if line]


def tile_lines(settings_):
    """``settings_`` as the lines of tiles 配置 draws, (rows, full) each: the model's rows (MODEL_KEYS) first and the rest
    after them, each group two to a line in the order given; a ``wide`` row alone and full; a last row alone keeps its half."""
    found = []
    for group in ([s for s in settings_ if s.key in MODEL_KEYS], [s for s in settings_ if s.key not in MODEL_KEYS]):
        pending = []
        for setting in group:
            if wide(setting):
                found += [(pending, False)] if pending else []
                pending = []
                found.append(([setting], True))
                continue
            pending.append(setting)
            if len(pending) == 2:
                found.append((pending, False))
                pending = []
        found += [(pending, False)] if pending else []
    return found


# What a closed section's line leaves out: the choices that are the usual ones (the open section shows them).
USUAL = {'compact': str(COMPACT_TOKENS)}


def summary(settings_):
    """A closed section's grey line, short: the chosen values in order, '·' between, no labels (the values say what they
    are: the Harness, the model, 思考预算 as 'xhigh'); no 供应商 (the model says it); a choice that is the usual one
    (USUAL: compaction at its default) left out, one that
    is not named by its label where the value alone would not say it (压缩): 'Antigravity · Gemini 4 Neon · xhigh'."""
    parts = []
    for s in settings_:
        if s.label == '供应商' or USUAL.get(s.key) == s.current:
            continue
        shown = literal(str(shown_value(s)))
        parts.append(f"{'压缩' if s.label == '压缩阈值' else s.label} {shown}" if s.label == '压缩阈值' else shown)
    return ' · '.join(parts)


# The rows nobody changed in 30 days (U4, docs/ui.md 13 U15), each at the end of its open section in a fold of its own,
# 更多, closed (``view['more']`` opens it: the click was on one of them, MORE_KINDS).
FOLDED = frozenset({'provider', 't_provider'})
MORE_KINDS = frozenset({PROVIDER, TOPIC_PROVIDER})


def folded(setting):
    """Whether ``setting``'s row goes in its section's 更多: one of FOLDED, at its usual choice where it has one (USUAL)."""
    return setting.key in FOLDED and USUAL.get(setting.key, setting.current) == setting.current


def more_fold(part, settings_, rows, expanded=False, stamp=''):
    """A section's 更多: a closed fold titled with what it holds, '更多：供应商', its rows inside (``rows`` draws them);
    its ID takes the revision (``stamp``) as the rows' do, so a redraw draws it as ``expanded`` says."""
    return collapsible(f'more_{part}_{stamp}' if stamp else f'more_{part}', '更多：' + '、'.join(dict.fromkeys(s.label for s in settings_)), unframed(rows(settings_)),
                       expanded=expanded, quiet=True)


def heading(title):
    """A section's heading in 配置, a little space above it to part it from the section before."""
    return {**section(title), 'margin': '6px 0px 0px 0px'}


def section_title(part, butler_on=True, lead_on=False):
    """A section's heading: SECTIONS', but the 管家 section's says who runs on it, 管家和负责人 with the butler and projects
    on, 负责人 with projects alone (COVEY_BUTLER=0)."""
    if part == BUTLER_PART and lead_on:
        return ROLES if butler_on else LEAD_ONLY
    return SECTIONS[part]


def closed_section(part, line, click, title=''):
    """A section that is not open: its heading (``title``, else SECTIONS') with 展开 beside it and ``line`` (``summary``)
    under, one tappable frame (a tap calls back ``click``, SECTION)."""
    return tap(click, [md(f"**{title or SECTIONS[part]}**　<font color='blue'>展开</font>"), note(line)], '8px 10px 8px 10px',
               border=True)


# With the web page (``web``, cards/settings_hub.py web_url) 配置 keeps two rows, the ones changed in passing, and sends the rest there (U39).
WEB_KEYS = ('model', 'effort')
WEB_NOTE = '新话题、辅助模型、供应商、子 Agent 等其余设置，在网页里改。'


def web_page(settings, choices, rows, *, butler_on, lead_on, web):
    """配置 with the web page: the butler's (and the leads') 模型 and 思考预算 rows, a grey line saying where the rest is
    and the button there. Without the butler and projects there is no row to keep: the line and the button alone. The sections
    and 更多 it does not draw are the web page's 模型 (their rows' clicks on an older card still act, ROWS)."""
    elements = []
    if butler_on or lead_on:
        kept = [s for s in butler_setting_list(settings, choices, OPTIONS) if s.key in WEB_KEYS]
        elements += [heading(section_title(BUTLER_PART, butler_on, lead_on)), *rows(kept)]
    return elements + [note(WEB_NOTE), ui.link_button(WEB_GO, web)]


def config_page(settings, choices, workspaces, limit, follows, models, fallback, rows, value, *,
                butler_on, open_=OPEN_FIRST, lead_on=False, assist=None, more=False, stamp='', subagents=True, web=''):
    """配置's body, a section a use (``rows`` draws a section's rows, ``value`` a button's value): 新话题 (topic_settings);
    管家 while ``butler_on`` (the deployment allows the butler, COVEY_BUTLER not 0) or ``lead_on`` (COVEY_PROJECTS=1, a
    project's lead runs on the same): its own rows (butler_setting_list), titled by ``section_title``; 辅助模型 (``assist``: app/assist.py's row
    data; with the butler off too: the background calls run without it); under 更多 子 Agent and 长回答. Only the section
    ``open_`` (SECTIONS) shows its rows, those nobody changes (``folded``) in its 更多 at the end (``more_fold``, open with
    ``more``); each other is its heading with 展开 (SECTION) and a grey line of what it holds (``summary``). With ``web`` (the web
    page's address) none of that: ``web_page``."""
    if web:
        return web_page(settings, choices, rows, butler_on=butler_on, lead_on=lead_on, web=web)
    parts = {TOPIC_PART: topic_settings(settings.topic_defaults, choices, workspaces, limit, follows, models, fallback,
                                        butler=butler_on)}
    if butler_on or lead_on:
        parts[BUTLER_PART] = butler_setting_list(settings, choices, limit, workspaces)
    if assist:
        parts[ASSIST_PART] = assist_setting_list(settings, choices, limit, assist)
    open_ = open_ if open_ in parts else OPEN_FIRST
    elements = []
    for part, settings_ in parts.items():
        title = section_title(part, butler_on, lead_on)
        if part != open_:
            elements.append(closed_section(part, summary(settings_), value(SECTION, open=part), title))
            continue
        rare = [s for s in settings_ if folded(s)]
        elements += [heading(title), *rows([s for s in settings_ if not folded(s)])]
        if rare:
            elements.append(more_fold(part, rare, rows, expanded=bool(more), stamp=stamp))
        if part == TOPIC_PART:
            elements.append(note(TOPIC_NOTE))
        elif part == BUTLER_PART and lead_on:
            elements.append(note(ROLES_NOTE))
        elif part == ASSIST_PART:
            elements.append(assist_note(assist))
    # 子 Agent only while a default role runs on Claude Code (app/butler/butler_panel.py claude_used, T1001); 长回答 always.
    elements += [heading('更多'), *rows([*([subagent_setting(settings)] if subagents else []), reply_doc_setting(settings)]),
                 note('\n'.join([*([SUBAGENT_NOTE] if subagents else []), REPLY_DOC_NOTE]))]
    if butler_on:
        elements.append(note(LOCKED))
    return elements


def butler_panel_card(token, view, settings, choices, workspaces, top=(), follows=None, page=None,
                           fallback=None, butler_on=True, lead_on=False, assist=None, subagents=True, titles=None, web=''):
    """The whole card for ``view`` (revision, notice) over ``settings`` (core/butler_settings.py Settings),
    ``choices`` (app/launch_models.py available_models) and ``workspaces``, the saved workspace names: ``page``
    (cards/settings_hub.py BUTLER_PAGES, a retired one as 配置) on the 设置 card, a card of its own (None, gen 286) as it
    was. ``top``: elements above the body (the 设置 card's tab row), within the same budget; ``follows`` and
    ``fallback`` as topic_settings. ``butler_on``: whether the deployment has the butler (COVEY_BUTLER not 0): without it
    配置 has no 管家 section unless ``lead_on``: whether projects are on (COVEY_PROJECTS=1), whose leads run on it too;
    ``assist``: 辅助模型's row (app/assist.py: options, current, words), None without it. ``subagents``: whether 配置 has the
    子 Agent row (only while a default role runs on Claude Code). ``titles``: name -> title of the Bridge's Harnesses, for a
    Harness the menu does not list (``harness_title``). ``web``: the web page's 模型 address (cards/settings_hub.py web_url) on
    配置: the slim card (``web_page``), '' as it was.
    ``view['open']`` the section of 配置 that shows its rows (SECTIONS), ``view['more']`` its 更多 open. 整理专项 is not
    here: the 看板's alone (cards/board.py)."""
    page = successor(page) if page else None
    revision = view['revision']
    stamp = f'r{revision % 10000}'

    def value(kind, **more):
        return {'kind': kind, 'token': token, 'revision': revision, **more}

    def rows(settings_):
        return [setting_line(line, token=token, stamp=stamp, full=full) for line, full in tile_lines(settings_)]

    def draw(limit, models):
        elements = list(top) + ([ui.receipt(view['notice'])] if view.get('notice') else [])
        if page is None:  # A card of its own (gen 286): as it was, but for its retired mode (MODE_KINDS).
            # As it was: the Harness a line that opens nothing, no 工作区 row (the 设置 card's 管家 tab has both).
            elements += [section('管家用的模型'), settings_block([harness_line(settings, choices, titles)] + [
                setting_row(s, token=token, stamp=stamp) for s in butler_setting_list(settings, choices, limit)
                if s.key not in ('harness', 'space')])]
            elements += [section('新话题默认'), settings_block(rows(topic_settings(settings.topic_defaults, choices, workspaces, limit,
                                                                    follows, models, fallback)))]
            elements.append(note(NOTE))
            return elements
        return elements + config_page(settings, choices, workspaces, limit, follows, models, fallback, rows, value,
                                      butler_on=butler_on, open_=view.get('open') or OPEN_FIRST, lead_on=lead_on,
                                      assist=assist, more=view.get('more'), stamp=stamp, subagents=subagents, web=web)

    # Too much for one card: fewer options a row down to SHORT; then the new topic's model list down to SHORT, then fewer options.
    def tries():
        yield from ((limit, MODEL_ROWS) for limit in range(OPTIONS, SHORT - 1, -1))
        yield from ((SHORT, models) for models in range(MODEL_ROWS - 1, SHORT - 1, -1))
        yield from ((limit, limit) for limit in range(SHORT - 1, 0, -1))

    for limit, models in tries():
        elements = draw(limit, models)
        if fits(elements, NODES, BYTES):
            break
    title = TITLE if page is None else TITLES[page]
    line = (config_subtitle(settings, choices, butler_on, lead_on) if page == CONFIG
            else subtitle(settings, choices, page, titles))
    return styled_panel(panel_header(ICON if page is None else ICONS[page], title, line),
                        elements, title + ' · 设置')


def config_subtitle(settings, choices, butler_on, lead_on=False):
    """配置's title bar: each use's model in a word, '新话题 Claude Code · 管家和负责人 Opus' (the 管家 section's title,
    ``section_title``; none with COVEY_BUTLER=0 and projects off)."""
    def named(harness, model, empty):
        if model:
            return models_of(choices, harness).get(model, model)
        return tiers(choices, harness)[0].get(harness) or harness if harness else empty
    defaults = settings.topic_defaults
    parts = [f"新话题 {named(defaults.harness, defaults.model, FOLLOW['last'])}"]
    if butler_on or lead_on:
        parts.append(f"{section_title(BUTLER_PART, butler_on, lead_on)} {named(settings.butler_harness, settings.model, '')}".strip())
    return ' · '.join(parts)


def subtitle(settings, choices, page, titles=None):
    """The title bar's line: compaction and the new topics' Harness on a card of its own; the state of the retired page
    管家 (BUTLER) or 新话题 (any other), as the web page's 新话题 and 管家 still say it (app/web/web_settings.py)."""
    defaults = settings.topic_defaults
    if page is None:
        harness = tiers(choices, defaults.harness)[0].get(defaults.harness, defaults.harness or DEFAULT)
        return ' · '.join([f'压缩 {compact_text(settings.compact_tokens)}', f'新话题 {harness}'])
    if page == BUTLER:
        harness = settings.butler_harness
        title = harness_title(choices, harness, titles)
        model = models_of(choices, harness).get(settings.model, settings.model) if settings.model else '模型未选'
        return ' · '.join([title, model])
    harness = tiers(choices, defaults.harness)[0].get(defaults.harness, defaults.harness or FOLLOW['last'])
    model = models_of(choices, defaults.harness).get(defaults.model, defaults.model) if defaults.model else ''
    return ' · '.join([harness] + ([model] if model else []) + [RUN_MODES[defaults.run_mode]])
