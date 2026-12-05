/* 设置页的搜索（T970，借 AgentDock 的设置中心）：顶上一个搜索框，按设置的名字、说明、当前值和生效时机过滤，跨页签列出命中的；
 * 命中的那一段（分组）整段列出（段名或说明命中），否则只列命中的几项。纯函数，单测 npm run test:settings-search。 */
import type {
  SettingsConfigPage, SettingsData, SettingsError, SettingsGroupItem, SettingsGroupsPage, SettingsHomePage, SettingsNodesPage, SettingsProxyContact, SettingsProxyPage,
  SettingsReposPage, SettingsRow,
} from '@shared/api.interface';
import { ABOUT_TAB, ABOUT_TO, aboutOf } from './about';

/** 一段怎么画：几种格子（同配置页各段的 layout）、一项一行、时间选择行、群、白名单、代答开关 */
type GroupLook = 'topic' | 'main' | 'lead' | 'assist' | 'proxy' | 'line' | 'time' | 'groups' | 'contacts' | 'proxy-switch' | 'links';

export type SearchItem =
  | { kind: 'row'; key: string; row: SettingsRow; hay: string }
  | { kind: 'group'; key: string; group: SettingsGroupItem; hay: string }
  | { kind: 'contact'; key: string; contact: SettingsProxyContact; hay: string }
  | { kind: 'switch'; key: string; on: boolean; hay: string }
  /** 工作空间的一项（B1）：名字、现在的样子，点了去工作空间那一块（to） */
  | { kind: 'link'; key: string; label: string; value: string; to: string; hay: string };

export interface SearchGroup {
  /** 'config:topic'、'groups:list'… */
  id: string;
  tab: string;
  tabLabel: string;
  title: string;
  look: GroupLook;
  /** 这一段的说明（只用来匹配：段名或说明命中，整段列出） */
  note: string;
  /** links 段里每行跳转那一下写什么，缺省“去<分类名>” */
  go?: string;
  items: SearchItem[];
}

/** 小写、空白并成一个空格 */
const norm = (s: string): string => s.toLowerCase().replace(/\s+/gu, ' ').trim();
/** 搜索词按空格拆开，每个都要中 */
const termsOf = (q: string): string[] => norm(q).split(' ').filter((t: string) => t.length > 0);
const has = (hay: string, terms: string[]): boolean => terms.every((t: string) => hay.includes(t));

const isPage = <T>(p: T | SettingsError | undefined): p is T => !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';

/** 一行设置能搜到的字：名字、当前值、生效时机 */
const rowHay = (r: SettingsRow): string => norm([r.label, r.text, r.when ?? ''].join(' '));

const rows = (list: SettingsRow[] | undefined): SearchItem[] =>
  (list ?? []).map((r: SettingsRow) => ({ kind: 'row' as const, key: r.key, row: r, hay: rowHay(r) }));

/** 设置条目里能搜的各段，按页签和页面上的顺序；只看 tabs 里有的页签（下线的、搬走的页不搜） */
export function searchGroups(data: SettingsData, tabs: ReadonlyArray<{ key: string; label: string }>): SearchGroup[] {
  const label = (key: string): string | null => tabs.find((t) => t.key === key)?.label ?? null;
  const out: SearchGroup[] = [];
  const cfgLabel: string | null = label('config');
  if (cfgLabel && isPage<SettingsConfigPage>(data.config)) {
    const c: SettingsConfigPage = data.config;
    const add = (id: string, title: string, look: GroupLook, note: string, items: SearchItem[]): void => {
      if (items.length) out.push({ id: `config:${id}`, tab: 'config', tabLabel: cfgLabel, title, look, note, items });
    };
    add('topic', c.topic.title, 'topic', c.topic.note ?? '', rows(c.topic.rows));
    if (c.main) add('main', c.main.title, 'main', c.main.note ?? '', rows(c.main.rows));
    if (c.lead) add('lead', c.lead.title, 'lead', c.lead.note ?? '', rows(c.lead.rows));
    if (c.assist) add('assist', c.assist.title, 'assist', [c.assist.note ?? '', c.assist.words].join(' '), rows(c.assist.rows));
    add('more', '子 Agent', 'line', c.more_note ?? '', rows(c.more)); // Claude Code 子 Agent（配置页里排在“用哪个模型”一段）
    if (c.reminders?.length) add('reminders', '提醒与汇总', 'time', '早晚汇总 夜间免打扰 安静时段 提醒', rows(c.reminders));
  }
  const wsLabel: string | null = label('workspace');
  if (wsLabel && !(isPage(data.workspace) && !data.repos)) {  // 旧 Covey 的「工作区」页（没推 repos）不是这一页
    const items: SearchItem[] = workspaceItems(data);
    if (items.length) out.push({ id: 'workspace:all', tab: 'workspace', tabLabel: wsLabel, title: '工作空间', look: 'links', note: '主目录 产物目录 缓存和临时文件 AGENTS.md 角色规则 搜索排除 技能 常用路径 设备', items });
  }
  const grpLabel: string | null = label('groups');
  if (grpLabel && isPage<SettingsGroupsPage>(data.groups)) {
    const items: SearchItem[] = data.groups.items.map((g: SettingsGroupItem) => ({
      kind: 'group' as const, key: g.key, group: g,
      hay: norm([g.name, g.space, g.state?.text ?? '', g.free ? `免@ ${g.free}` : '', g.when ?? ''].join(' ')),
    }));
    if (items.length) out.push({ id: 'groups:list', tab: 'groups', tabLabel: grpLabel, title: '群', look: 'groups', note: '停用 启用 免@', items });
  }
  const pxLabel: string | null = label('proxy');
  if (pxLabel && isPage<SettingsProxyPage>(data.proxy)) {
    const p: SettingsProxyPage = data.proxy;
    out.push({ id: 'proxy:switch', tab: 'proxy', tabLabel: pxLabel, title: '开关', look: 'proxy-switch', note: '开启 关闭',
      items: [{ kind: 'switch', key: 'proxy', on: p.enabled, hay: norm(`代答 ${p.enabled ? '开着 开启' : '关着 关闭'}`) }] });
    if (p.rows.length) out.push({ id: 'proxy:model', tab: 'proxy', tabLabel: pxLabel, title: '代答话题的模型', look: 'proxy', note: '', items: rows(p.rows) });
    if (p.reply_check) out.push({ id: 'proxy:reply_check', tab: 'proxy', tabLabel: pxLabel, title: '发前检查', look: 'line', note: '代答 发前检查 拦截 仅记录', items: rows([p.reply_check]) });
    const people: SearchItem[] = p.contacts.map((c: SettingsProxyContact) => ({
      kind: 'contact' as const, key: c.key, contact: c, hay: norm([c.name, c.kind, c.from ?? '', c.paused ? '已暂停' : ''].join(' ')),
    }));
    if (people.length) out.push({ id: 'proxy:contacts', tab: 'proxy', tabLabel: pxLabel, title: '白名单', look: 'contacts', note: '暂停 恢复 移除', items: people });
  }
  const upLabel: string | null = label('upgrade');
  if (upLabel && isPage<SettingsConfigPage>(data.config) && data.config.auto_upgrade) {
    out.push({ id: 'upgrade:auto_upgrade', tab: 'upgrade', tabLabel: upLabel, title: '定时自动升级', look: 'time', note: '定时自动升级 每天 自动更新', items: rows([data.config.auto_upgrade]) });
  }
  // 「能做什么」（只读）：Harness、用不了的、每项功能、扩展各一行，点了去那一页；搜“能做什么”“扩展”“Harness”整段列出
  const aboutLabel: string | null = label(ABOUT_TAB.key);
  const about = aboutOf(data);
  if (aboutLabel && about) {
    const items: SearchItem[] = [];
    const add = (key: string, lab: string, value: string): void => {
      items.push({ kind: 'link', key: `about:${key}`, label: lab, value, to: ABOUT_TO, hay: norm([lab, value].join(' ')) });
    };
    add('harnesses', '能用的 Harness', about.harnesses.join('、'));
    for (const [name, why] of about.down) add(`down:${name}`, name, `用不了：${why}`);
    for (const f of about.features) add(`f:${f.name}`, f.name, `${f.on ? '开着' : '没开'}${f.good ? ` · ${f.good}` : ''}`);
    if (about.extensions.length) add('extensions', '扩展', about.extensions.join('、'));
    out.push({ id: 'about:all', tab: ABOUT_TAB.key, tabLabel: aboutLabel, title: 'Harness、功能和扩展', look: 'links', go: '看详情', note: '能做什么 功能 能力 扩展 Harness 这台机器', items });
  }
  return out;
}

/* ---------- 工作空间（B1）：主目录、产物目录、缓存和临时文件、AGENTS.md、搜索排除、技能、常用路径、本机与设备，一项一行，点了去那一块 ---------- */
const WS_TO = '/settings/workspace';
const at = (where: string): string => `${WS_TO}?at=${where}`;
/** 工作空间能搜的几行：主目录块（v52 home）有才有主目录那几项，常用路径、设备推了才有；每项另带几个别的叫法，“缓存”“tmpdir”“.ignore”也能搜到 */
export function workspaceItems(data: Pick<SettingsData, 'home' | 'repos' | 'nodes'>): SearchItem[] {
  const out: SearchItem[] = [];
  const add = (key: string, label: string, value: string, to: string, also: string): void => {
    out.push({ kind: 'link', key: `workspace:${key}`, label, value, to, hay: norm([label, value, also].join(' ')) });
  };
  const home: SettingsHomePage | null = isPage<SettingsHomePage>(data.home) ? data.home : null;
  const repos: SettingsReposPage | null = isPage<SettingsReposPage>(data.repos) && Array.isArray(data.repos.items) ? data.repos : null;
  const nodes: SettingsNodesPage | null = isPage<SettingsNodesPage>(data.nodes) && Array.isArray(data.nodes.items) ? data.nodes : null;
  const homePath: string = home?.path || (repos?.home?.tail ? `…/${repos.home.tail.replace(/^(?:…|\.\.\.)?\/*/u, '')}` : '');
  if (homePath) add('home', '主目录', [homePath, home ? (home.kind === 'seeded' ? 'Covey 新建' : '已有目录') : ''].filter(Boolean).join(' · '), at('home'), 'home 工作目录 workdir 开工 接管');
  if (home) {
    const c = home.config;
    add('runs', '产物目录', c.configured ? c.runs_template : '未设置，话题的输出放在 Covey 的状态目录里', at('home'), 'runs 输出 产物 模板 脚本目录 sessions');
    add('cache', '缓存和临时文件', c.cache_env ? '放在产物目录' : '系统默认', at('home'), 'cache tmp tmpdir 临时 缓存 pip npm uv');
    const a = home.agents;
    add('agents', 'AGENTS.md', a ? (a.rules ? `Covey 标准段第 ${a.rules.version} 版 + 自己的约定 ${a.own_lines} 行` : '整份由你维护') : '还没有', at('agents'),
      'claude.md 打理规范 标准段 自己的约定 环境 规范');
    add('rules', '角色规则', '管家、负责人的默认规则（只读）和我的追加；这一轮带多少字', at('rules'),
      '规则 规矩 我的追加 追加 管家 负责人 默认规则 恢复默认 提示词 prompt 字数 这一轮');
    add('ignore', '搜索排除', home.ignore ? `.ignore · ${home.ignore.lines} 行` : '没有 .ignore', at('skills'), '.ignore ignore rg 忽略 排除');
    add('skills', '技能', home.skills.length ? `.skills/ · ${home.skills.length} 项` : '没有 .skills/', at('skills'), 'skills skill .skills 技能');
  }
  if (repos) add('paths', '常用路径', `${repos.items.length} 条`, WS_TO, '仓库 目录 repos 路径 worktree');
  if (nodes) {
    const n: number = Array.isArray(nodes.rows) ? nodes.rows.length : nodes.items.length;
    add('devices', '本机与设备', `${n} 台`, at('devices'), '设备 机器 节点 监控 ssh devices nodes');
  }
  return out;
}

/**
 * 按搜索词过滤：一项要中所有词，词可以落在页签名、段名或这一项自己的字上（“管家 模型”找到管家那段的模型）；段名中了整段列出
 * （命中的分组展开）。一项都没中时再看各段的说明，说明中了的段整段列出（说明长、词又常见，“管家 模型”不该把提到管家的几段都拉进来）。
 * 没有词时什么都不列。
 */
export function filterGroups(groups: SearchGroup[], q: string): SearchGroup[] {
  const terms: string[] = termsOf(q);
  if (!terms.length) return [];
  const head = (g: SearchGroup): string => norm(`${g.tabLabel} ${g.title}`);
  const out: SearchGroup[] = [];
  for (const g of groups) {
    const items: SearchItem[] = g.items.filter((it: SearchItem) => has(`${head(g)} ${it.hay}`, terms));
    if (items.length) out.push({ ...g, items });
  }
  if (out.length) return out;
  return groups.filter((g: SearchGroup) => has(`${head(g)} ${norm(g.note)}`, terms));
}

/** 每个页签命中几项（页签上的小数字） */
export function countByTab(found: SearchGroup[]): Record<string, number> {
  const n: Record<string, number> = {};
  for (const g of found) n[g.tab] = (n[g.tab] ?? 0) + g.items.length;
  return n;
}

/** 一组设置的生效时机：都一样写一句；不一样时最多的那句在前，其余写“哪几项：什么时候” */
export function whenLine(list: SettingsRow[]): string {
  const by = new Map<string, string[]>();
  for (const r of list) {
    const w: string = (r.when ?? '').trim();
    if (!w) continue;
    by.set(w, [...(by.get(w) ?? []), r.label]);
  }
  if (!by.size) return '';
  const ordered: [string, string[]][] = [...by.entries()].sort((a, b) => b[1].length - a[1].length);
  if (ordered.length === 1) return ordered[0][0];
  return [ordered[0][0], ...ordered.slice(1).map(([w, labels]: [string, string[]]) => `${labels.join('、')}：${w}`)].join('；');
}

/** 群、白名单这类一列一样的：去重后的生效时机 */
export const sameWhen = (list: ReadonlyArray<{ when?: string }>): string =>
  [...new Set(list.map((x) => (x.when ?? '').trim()).filter((w: string) => w.length > 0))].join('；');
