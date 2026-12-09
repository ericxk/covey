/* 设置页「能做什么」（只读）：飞书设置卡瘦身以后，卡上点「能做什么」直达这一页（/settings/about）。
 * 数据是设置条目里的 about（同 covey/cards/about_panel.py 的 view），旧 Covey 不推：目录里不列这一类，直接打开写一句还没同步。纯函数，单测在 scripts/about.test.mjs。 */
import type { SettingsAbout, SettingsAboutFeature, SettingsData, SettingsHostingStatus } from '@shared/api.interface';

/** 设置页里的页签：排在最后（「更新」后面） */
export const ABOUT_TAB = { key: 'about', label: '能做什么' } as const;
export const ABOUT_TO = '/settings/about';

const strs = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x: unknown): x is string => typeof x === 'string') : []);
const pairs = (v: unknown): [string, string][] =>
  (Array.isArray(v) ? v.filter((x: unknown): x is [string, string] => Array.isArray(x) && typeof x[0] === 'string' && typeof x[1] === 'string') : []);

/** 设置条目里的 about：缺了、形状不对是 null（旧 Covey），缺的列表当空的 */
export function aboutOf(data: Pick<SettingsData, 'about'> | null | undefined): SettingsAbout | null {
  const a = data?.about as Partial<SettingsAbout> | undefined;
  if (!a || typeof a !== 'object' || !Array.isArray(a.features)) return null;
  const features: SettingsAboutFeature[] = a.features
    .filter((f): f is SettingsAboutFeature => !!f && typeof f === 'object' && typeof f.name === 'string')
    .map((f) => ({ name: f.name, group: String(f.group ?? ''), good: String(f.good ?? ''), on: f.on === true, line: String(f.line ?? ''), switch: String(f.switch ?? '') }));
  const out: SettingsAbout = { host: String(a.host ?? ''), harnesses: strs(a.harnesses), down: pairs(a.down), groups: pairs(a.groups), features, extensions: strs(a.extensions), state_dir: String(a.state_dir ?? '') };
  const hosting = hostingOf(a.hosting);
  return hosting ? { ...out, hosting } : out;
}

/** 运行环境托管那一行：形状不对或没写的不画（旧服务端没有这一项） */
export function hostingOf(raw: unknown): SettingsHostingStatus | null {
  const h = raw as Partial<SettingsHostingStatus> | undefined;
  if (!h || typeof h !== 'object' || typeof h.summary !== 'string' || !h.summary.trim()) return null;
  const status: SettingsHostingStatus['status'] = h.status && h.status in HOSTING_WORD ? h.status : 'unknown';
  return { status, summary: h.summary, next: String(h.next ?? '') };
}

export interface AboutGroup {
  key: string;
  title: string;
  on: number;
  total: number;
  /** 开着的在前，同样开或同样关的照原来的先后 */
  features: SettingsAboutFeature[];
}

/** 按 groups 的先后分组（同卡片）：组不在 groups 里的功能归最后一组；没给 groups 时全在一组“能做的”；一项都没有的组不画 */
export function aboutGroups(a: SettingsAbout): AboutGroup[] {
  const order: [string, string][] = a.groups.length ? a.groups : [['', '能做的']];
  const keys: string[] = order.map(([k]) => k);
  const last: string = keys[keys.length - 1];
  const keyOf = (f: SettingsAboutFeature): string => (keys.includes(f.group) ? f.group : last);
  return order
    .map(([key, title]) => {
      const list = a.features.filter((f) => keyOf(f) === key);
      const features = [...list.filter((f) => f.on), ...list.filter((f) => !f.on)];
      return { key, title, on: list.filter((f) => f.on).length, total: list.length, features };
    })
    .filter((g) => g.total > 0);
}

/** 一行字里的部署参数名（大写下划线，可带 =值）切出来放等宽字；其余照原样 */
export function codeParts(text: string): { code: boolean; text: string }[] {
  const out: { code: boolean; text: string }[] = [];
  const re = /[A-Z][A-Z0-9]*_[A-Z0-9_]+(?:=[^\s、，,。；）)]+)?/g;
  let at = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > at) out.push({ code: false, text: text.slice(at, i) });
    out.push({ code: true, text: m[0] });
    at = i + m[0].length;
  }
  if (at < text.length) out.push({ code: false, text: text.slice(at) });
  return out;
}

/** 运行环境托管那一行的小标签：正常不写字，只在要人管时写 */
export const HOSTING_WORD: Readonly<Record<'ok' | 'warn' | 'fail' | 'unknown', { word: string; tone: string }>> = {
  ok: { word: '正常', tone: 'tone-result' },
  warn: { word: '要留意', tone: 'tone-waiting' },
  fail: { word: '没装好', tone: 'tone-stopped' },
  unknown: { word: '没核实', tone: 'tone-waiting' },
};
