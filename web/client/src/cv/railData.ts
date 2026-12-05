/* 看板右栏（T973 第二版，样张 A「交付优先」）每块写什么：最近交付的一行、机器的几个数、额度的每个号、用量一行。
 * 纯函数，单测在 scripts/rail-data.test.mjs。时间都是秒。 */
import type { DeliveryItem, QuotaAccount, QuotaPool, QuotaSource, QuotaWindow, SettingsDeviceRow, SettingsNodeDot, UsageDay, UsageResponse } from '@shared/api.interface';
import { offWords, SPENT, TIGHT, usableOf, type QuotaCol } from './quota';

/** 结论的第一句：去掉 Markdown 记号和“结论”这类小标题，取第一行有字的话，到第一个句号（不超过 max 字） */
export function deliveryHead(raw: string, max = 80): string {
  const text: string = String(raw || '')
    .replace(/```[\s\S]*?(```|$)/g, ' ')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/`([^`]*)`/g, '$1');
  for (let line of text.split('\n')) {
    line = line.replace(/^\s*(#{1,6}\s*|>\s*|[-*+]\s+|\d+[.)]\s+|\|)/, '').replace(/[*_]/g, '').replace(/\|/g, ' ').replace(/\s+/g, ' ').replace(/\s+([，。！？；：、）])/g, '$1').trim();
    line = line.replace(/^(结论|结果|小结|总结)\s*[：:]?\s*/, '').trim();
    if (!line || /^[-:|\s]+$/.test(line)) continue;
    const stop: number = line.search(/[。！？!?]/);
    const one: string = stop >= 0 && stop < max ? line.slice(0, stop + 1) : line;
    return one.length > max ? `${one.slice(0, max - 1)}…` : one;
  }
  return '';
}

type DeliveryState = 'live' | 'merged' | 'files' | 'done';

/** 一行交付的状态词：写了上线是已上线；写了提交是已合主干（带短提交号）；只有产物写几个产物；都没有是做完 */
export function deliveryState(d: Pick<DeliveryItem, 'deployed' | 'commit' | 'artifacts'>): { state: DeliveryState; text: string } {
  if (d.deployed) return { state: 'live', text: '已上线' };
  if (d.commit) return { state: 'merged', text: `已合主干 ${d.commit.slice(0, 7)}` };
  if (d.artifacts > 0) return { state: 'files', text: `${d.artifacts} 个产物` };
  return { state: 'done', text: '做完' };
}

/** 机器一行里的几个数：监控节点那行“CPU 9% · 内存 80% · 盘 51%”拆成格；读不到（?）是 null，不到 0.5% 的“<1%”记成 0.4；80% 及以上算吃紧 */
export interface Meter {
  label: string;
  value: number | null;
  hot: boolean;
}
export function meters(line: string): Meter[] {
  const out: Meter[] = [];
  for (const m of String(line || '').matchAll(/(CPU|GPU|内存|显存|盘)\s*([\d.]+%|<1%|\?)/g)) {
    const value: number | null = m[2] === '?' ? null : m[2] === '<1%' ? 0.4 : Math.round(Number(m[2].replace('%', '')));
    out.push({ label: m[1], value, hot: value !== null && value >= 80 });
  }
  return out;
}

/** 机器一行：名字、点（在线、吃紧、失联、没连过）、几个数；没装监控的写连接状况 */
export interface MachineRow {
  key: string;
  title: string;
  dot: SettingsNodeDot;
  meters: Meter[];
  note: string;
}
export function machineRows(rows: SettingsDeviceRow[] | undefined): MachineRow[] {
  return (rows ?? []).map((r: SettingsDeviceRow): MachineRow => {
    const dot: SettingsNodeDot = r.node ? r.node.dot : r.link?.state === 'ok' ? 'ok' : r.link?.state === 'down' ? 'down' : 'never';
    const ms: Meter[] = meters(r.node?.line ?? '');
    const note: string = ms.length ? '' : r.node ? r.node.line : r.link?.text || (r.local ? '' : '没装监控');
    return { key: r.alias, title: r.title || r.alias, dot, meters: ms, note };
  });
}

/** 额度的一行：一个号（agy 一个号几个池时，每个池一行，名字后带池名）；pct 是周窗口剩余（没有周窗口用 5 小时，两样都没有用日窗口，
 * 与设置页「账号与额度」保持一致：有 5 小时或周窗口的来源不混入日窗口），h5 只在 5 小时偏紧时给 */
export interface QuotaRow {
  key: string;
  name: string;
  account: string;
  pool: string;
  pct: number | null;
  h5: number | null;
  tone: 'ok' | 'tight' | 'off';
  note: string;
}

/** 看板右栏按账号分组后的额度块（单池来源不分组，account 为空串；多池来源按账号轻标题分组，子行只留池名） */
export interface QuotaGroup {
  key: string;
  account: string;
  rows: QuotaRow[];
}

const leftOf = (p: QuotaPool, kind: QuotaCol, source: QuotaSource, now: number): number | null => {
  const lefts: number[] = p.windows
    .filter((w: QuotaWindow) => w.kind === kind && w.left !== null)
    .filter((w: QuotaWindow) => !(w.resets_at && w.resets_at <= now && (w.checked_at ?? source.collected_at) < w.resets_at))
    .map((w: QuotaWindow) => w.left as number);
  return lefts.length ? Math.min(...lefts) : null;
};

export function quotaRows(source: QuotaSource, now: number): QuotaRow[] {
  const keys = new Set<string>(source.accounts.flatMap((a: QuotaAccount) => a.pools.map((p: QuotaPool) => p.key)));
  const out: QuotaRow[] = [];
  for (const a of source.accounts) {
    const pools: (QuotaPool | undefined)[] = a.pools.length ? a.pools : [undefined];
    for (const p of pools) {
      const name: string = keys.size > 1 && p?.label ? `${a.name} · ${p.label}` : a.name;
      const pool: string = p?.label ?? '';
      const usable = usableOf(a, p);
      if (usable === 'no') {
        out.push({ key: `${a.name}|${p?.key ?? ''}`, name, account: a.name, pool, pct: null, h5: null, tone: 'off', note: offWords(a, p) || '用不了' });
        continue;
      }
      const week: number | null = p ? leftOf(p, '7d', source, now) : null;
      const five: number | null = p ? leftOf(p, '5h', source, now) : null;
      const day: number | null = p && week === null && five === null ? leftOf(p, 'day', source, now) : null;
      const main: number | null = week ?? five ?? day;
      const spent: boolean = [week, five, day].some((v: number | null) => v !== null && v <= SPENT);
      const tight: boolean = spent || [week, five, day].some((v: number | null) => v !== null && v < TIGHT);
      const fiveLow: boolean = five !== null && five < TIGHT && week !== null;
      out.push({
        key: `${a.name}|${p?.key ?? ''}`, name, account: a.name, pool, pct: main === null ? null : Math.round(main * 100),
        h5: fiveLow ? Math.round((five as number) * 100) : null, tone: usable === 'unknown' ? 'ok' : tight ? 'tight' : 'ok',
        note: usable === 'unknown' ? '读不到' : '',
      });
    }
  }
  return out;
}

/** 看板右栏紧凑额度分组：当同一来源存在多个池时按账号分组，账号名占轻标题行、子行只显示池名，防止省略号吃掉关键区分词 */
export function quotaGroups(source: QuotaSource, now: number): QuotaGroup[] {
  const rows: QuotaRow[] = quotaRows(source, now);
  if (!rows.length) return [];
  const keys = new Set<string>(source.accounts.flatMap((a: QuotaAccount) => a.pools.map((p: QuotaPool) => p.key)));
  if (keys.size <= 1) return [{ key: source.id, account: '', rows }];
  const groups: QuotaGroup[] = [];
  const by = new Map<string, QuotaGroup>();
  for (const r of rows) {
    let g: QuotaGroup | undefined = by.get(r.account);
    if (!g) {
      g = { key: `${source.id}|${r.account}`, account: r.account, rows: [] };
      by.set(r.account, g);
      groups.push(g);
    }
    g.rows.push({ ...r, name: r.pool || r.name });
  }
  return groups;
}

/** 用量一行：本周（近 7 天）和今天的 token，近 7 天每天一根小柱（相对高度 0~1） */
export function usageLine(u: Pick<UsageResponse, 'days'> | null | undefined): { week: number; today: number; bars: number[] } | null {
  const days: UsageDay[] = u?.days ?? [];
  if (!days.length) return null;
  const last: UsageDay[] = days.slice(-7);
  const top: number = Math.max(1, ...last.map((d: UsageDay) => d.tokens));
  return { week: last.reduce((s: number, d: UsageDay) => s + d.tokens, 0), today: days[days.length - 1].tokens, bars: last.map((d: UsageDay) => d.tokens / top) };
}
