/* 设置页的搜索（T970，借 AgentDock 的设置中心）：顶上一个搜索框，按设置的名字、说明、当前值和生效时机过滤，跨页签列出命中的；
 * 命中的那一段（分组）整段列出（段名或说明命中），否则只列命中的几项。纯函数，单测 npm run test:settings-search。 */
import type { SettingsConfigPage, SettingsData, SettingsError, SettingsGroupItem, SettingsGroupsPage, SettingsProxyContact, SettingsProxyPage, SettingsRow } from '@shared/api.interface';

/** 一段怎么画：几种格子（同配置页各段的 layout）、一项一行、群、白名单、代答开关 */
export type GroupLook = 'topic' | 'main' | 'lead' | 'assist' | 'proxy' | 'line' | 'groups' | 'contacts' | 'proxy-switch';

export type SearchItem =
  | { kind: 'row'; key: string; row: SettingsRow; hay: string }
  | { kind: 'group'; key: string; group: SettingsGroupItem; hay: string }
  | { kind: 'contact'; key: string; contact: SettingsProxyContact; hay: string }
  | { kind: 'switch'; key: string; on: boolean; hay: string };

export interface SearchGroup {
  /** 'config:topic'、'groups:list'… */
  id: string;
  tab: string;
  tabLabel: string;
  title: string;
  look: GroupLook;
  /** 这一段的说明（只用来匹配：段名或说明命中，整段列出） */
  note: string;
  items: SearchItem[];
}

/** 小写、空白并成一个空格 */
export const norm = (s: string): string => s.toLowerCase().replace(/\s+/gu, ' ').trim();
/** 搜索词按空格拆开，每个都要中 */
export const termsOf = (q: string): string[] => norm(q).split(' ').filter((t: string) => t.length > 0);
const has = (hay: string, terms: string[]): boolean => terms.every((t: string) => hay.includes(t));

const isPage = <T>(p: T | SettingsError | undefined): p is T => !!p && typeof p === 'object' && typeof (p as SettingsError).error !== 'string';

/** 一行设置能搜到的字：名字、当前值、生效时机 */
export const rowHay = (r: SettingsRow): string => norm([r.label, r.text, r.when ?? ''].join(' '));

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
    const people: SearchItem[] = p.contacts.map((c: SettingsProxyContact) => ({
      kind: 'contact' as const, key: c.key, contact: c, hay: norm([c.name, c.kind, c.from ?? '', c.paused ? '已暂停' : ''].join(' ')),
    }));
    if (people.length) out.push({ id: 'proxy:contacts', tab: 'proxy', tabLabel: pxLabel, title: '白名单', look: 'contacts', note: '暂停 恢复 移除', items: people });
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
