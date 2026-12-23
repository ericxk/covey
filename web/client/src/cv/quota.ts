/* 「账号与额度」（数据约定 v42，Covey 推的设置条目 quota）：从条目算出表里每一格写什么、颜色、旧不旧，折起来的来源一行写什么，
 * 侧栏胶囊说什么。纯函数，单测在 scripts/quota.test.mjs。时间都是秒；重置、恢复和读数的时刻都按上海时区写几月几号几点几分（11 月 27 日 03:30）。 */
import type {
  QuotaAccount,
  QuotaAccountPayload,
  QuotaAction,
  QuotaData,
  QuotaManual,
  QuotaPool,
  QuotaResponse,
  QuotaSource,
  QuotaSwitch,
  QuotaWindow,
} from '@shared/api.interface';
import { QUOTA_ACTIONS } from '@shared/api.interface';
import { canDo } from './webOps';

/** 设置页里的页签；Covey 有额度来源才有（4 字菜单名，与运行与系统分组对齐） */
export const QUOTA_TAB = { key: 'quota', label: '账号额度' } as const;

/** 剩余不到这个比例就红 */
export const TIGHT = 0.2;
/** 剩余不超过这个比例算用完（agy 的口径：1% 以下） */
export const SPENT = 0.01;
/** 单号按需探测 /usage 的冷却时长（秒，与后端 FRESH_READ = 120 对齐） */
export const PROBE_COOLDOWN_SEC = 120;

/** 这个 Covey 有「账号与额度」：认 quota_refresh 操作，也推过来源 */
export const quotaOn = (ops: readonly string[] | null | undefined, r: QuotaResponse | null | undefined): boolean =>
  canDo(ops, 'quota_refresh') && (r?.data?.sources?.length ?? 0) > 0;

const TZ = 'Asia/Shanghai';
const STAMP = new Intl.DateTimeFormat('en-US', { timeZone: TZ, month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });

/** 一个时刻怎么写：上海时间的几月几号几点几分（11 月 27 日 03:30）。当天、跨天、周窗口一个写法，一眼看清哪天几点
 * （用户 11-27：刷新时刻要写几月几号几点几分）；不看运行它的机器在哪个时区；没有是空串 */
export function whenWords(sec: number): string {
  if (!(sec > 0)) return '';
  const part: Record<string, string> = {};
  for (const p of STAMP.formatToParts(new Date(sec * 1000))) part[p.type] = p.value;
  return `${part.month} 月 ${part.day} 日 ${part.hour}:${part.minute}`;
}

/** “6 小时前”这样的话，悬停说读数多旧 */
export function agoWords(sec: number, now: number): string {
  const s: number = Math.max(0, now - sec);
  if (s < 90) return '刚刚';
  if (s < 5400) return `${Math.round(s / 60)} 分钟前`;
  if (s < 36 * 3600) return `${Math.round(s / 3600)} 小时前`;
  return `${Math.round(s / 86400)} 天前`;
}

/** 距离未来重置或恢复时刻还剩多久（如“剩约 18 分钟”“剩约 2 小时 15 分”）；已过期或未知返回空串 */
export function leftWords(resetAt: number, now: number): string {
  if (!(resetAt > 0) || resetAt <= now) return '';
  const diff: number = Math.round(resetAt - now);
  if (diff < 60) return '剩不到 1 分钟';
  const totalMin: number = Math.round(diff / 60);
  if (totalMin < 60) return `剩约 ${totalMin} 分钟`;
  if (totalMin < 24 * 60) {
    const h: number = Math.floor(totalMin / 60);
    const m: number = totalMin % 60;
    return m > 0 ? `剩约 ${h} 小时 ${m} 分` : `剩约 ${h} 小时`;
  }
  const totalHours: number = Math.round(diff / 3600);
  const d: number = Math.floor(totalHours / 24);
  const h: number = totalHours % 24;
  return h > 0 ? `剩约 ${d} 天 ${h} 小时` : `剩约 ${d} 天`;
}

/** 一格：none 读不到（写“—”、不画条）；out 用完；bar 画条；pct 是剩余百分比（0~100）；at 是时刻或“N 个号平均” */
export interface Cell {
  kind: 'none' | 'out' | 'bar';
  pct: number | null;
  at: string;
  /** 用完或冷却中且恢复时刻在未来时，补充距离恢复的剩余时长（如“剩约 18 分钟”） */
  left?: string;
  /** 窗口携带的金额或用量副标（如预算来源的“已用¥2058”），底行直出避免手机/触屏悬停盲区 */
  detail?: string;
  /** 地区或账号资格冷却中（与纯额度耗尽分色，展示琥珀色“冷却”） */
  cool?: boolean;
  stale: boolean;
  tight: boolean;
  /** 号现在用不了（另一个窗口用完、冷却中）：这一格只是窗口本身的读数，灰色，平均里按 0 算（用户 11-29：用完的号别当 100% 算） */
  off: boolean;
  /** 悬停：这个数怎么来的、读数是什么时候的、为什么写“—” */
  title: string;
}
const NONE = (title = '', at = ''): Cell => ({ kind: 'none', pct: null, at, stale: false, tight: false, off: false, title });

/** 4 档克制水位语义：50%–99% 柔和绿、100% 满额退让、20%–49% 琥珀、<20% 与用完红字红条 */
export type GaugeTone = 'none' | 'cooling' | 'spent' | 'off' | 'critical' | 'warn' | 'ok' | 'full';

export function cellToneOf(c: Cell): GaugeTone {
  if (c.kind === 'none') return 'none';
  if (c.cool) return 'cooling';
  if (c.kind === 'out') return 'spent';
  if (c.off) return 'off';
  const pct: number = c.pct ?? 0;
  if (pct < TIGHT * 100) return 'critical';
  if (pct < 50) return 'warn';
  if (pct >= 100) return 'full';
  return 'ok';
}

const STANDARD_WINDOW_LABELS = new Set<string>(['', '5 小时', '5h', '周', '7d', '7 天', '日', '今日', '日剩余', '剩余', 'other']);

/** 从窗口 label 提取适合底行直出的周期/金额/用量短签（兼容周期窗口的“月度”“加量包”与预算插件的“已用¥2058”等） */
function windowDetailOf(w: QuotaWindow | null, kind: QuotaCol): string {
  const raw: string = (w?.label ?? '').trim();
  if (!raw || STANDARD_WINDOW_LABELS.has(raw)) return '';
  if (kind === 'day' || kind === 'other' || /已用|¥|\$|\/|token/iu.test(raw)) return raw;
  return '';
}

/** 表里的列：一种窗口一列（数据约定 v42 的 kind，与 Python covey/core/quota.py WINDOW_KINDS 对拍） */
export const QUOTA_WINDOW_COLS = ['5h', '7d', 'day', 'other'] as const;
export type QuotaCol = (typeof QUOTA_WINDOW_COLS)[number];
const COLS: readonly QuotaCol[] = QUOTA_WINDOW_COLS;
const KIND_WORDS: Record<QuotaCol, string> = { '5h': '5 小时', '7d': '周', day: '日', other: '周期' };
/** 表头：一列一种窗口 */
export const COL_HEAD: Record<QuotaCol, string> = { '5h': '5 小时剩余', '7d': '周剩余', day: '日剩余', other: '剩余' };
const isCol = (kind: string): kind is QuotaCol => (COLS as readonly string[]).includes(kind);
const pctOf = (left: number): number => Math.round(left * 100);

/** 同一种窗口有几个（网关的“Fable 周”和“周”）取剩得最少的；都读不到取第一个 */
export function pickWindow(pool: QuotaPool, kind: QuotaCol): QuotaWindow | null {
  const of: QuotaWindow[] = pool.windows.filter((w: QuotaWindow) => w.kind === kind);
  const read: QuotaWindow[] = of.filter((w: QuotaWindow) => w.left !== null);
  if (read.length) return read.reduce((a: QuotaWindow, b: QuotaWindow) => ((b.left as number) < (a.left as number) ? b : a));
  return of[0] ?? null;
}

/** 这个池因为 state 用完，该写在哪一列：读数里已经用完的那个窗口，没有就写在它的第一列（只有日窗口的写在日那一列，别的写在 5 小时那一列） */
function outKind(pool: QuotaPool): QuotaCol | null {
  if (pool.state !== 'spent' && pool.state !== 'cooling') return null;
  const spent: QuotaWindow | undefined = pool.windows.find((w: QuotaWindow) => isCol(w.kind) && w.left !== null && w.left <= SPENT);
  return spent ? (spent.kind as QuotaCol) : poolCols(pool)[0] ?? '5h';
}

/** 一个池有读数的列，按表头的顺序 */
const poolCols = (pool: QuotaPool): QuotaCol[] => COLS.filter((k: QuotaCol) => pool.windows.some((w: QuotaWindow) => w.kind === k));

/** v62：Harness 自己的账号池（rotates：一个号用完 Harness 自己换下一个，现在是 Antigravity）。
 * compat(v62 之前的 Covey 不推 rotates)：没有这个键时按 kind 为 agy 认；retire when 在用的 Covey 都报到 ≥ v62（版本握手），再预告一个版本后删 */
export const rotatesOf = (source: QuotaSource): boolean => source.rotates ?? source.kind === 'agy';

/** 一个来源画哪几列：它的号有哪几种窗口。Harness 的账号池、网关、已有 5h/7d 或无窗口来源照旧是 5 小时、周；仅有 other 时单列 */
export function colsOf(source: QuotaSource): QuotaCol[] {
  const has: QuotaCol[] = COLS.filter((k: QuotaCol) => source.accounts.some((a: QuotaAccount) => a.pools.some((p: QuotaPool) => p.windows.some((w: QuotaWindow) => w.kind === k))));
  if (rotatesOf(source) || source.kind === 'gateway' || !has.length || has.includes('5h') || has.includes('7d')) return ['5h', '7d'];
  return has;
}

/** 单行/单池实际要画的列：各管各的（pooled: false）若混有 day 和 other，每行只画自己有的那几列，不画多余空横杠 */
export function poolDisplayCols(source: QuotaSource, pool: QuotaPool, sourceCols: readonly QuotaCol[]): QuotaCol[] {
  if (source.pooled !== false || rotatesOf(source) || sourceCols.length <= 1 || sourceCols.includes('5h') || sourceCols.includes('7d')) {
    return [...sourceCols];
  }
  const mine: QuotaCol[] = sourceCols.filter((k: QuotaCol) => pool.windows.some((w: QuotaWindow) => w.kind === k));
  if (mine.length) return mine;
  const out: QuotaCol | null = outKind(pool);
  return out && sourceCols.includes(out) ? [out] : [sourceCols[0]];
}

/** 一张表：几列、哪几个来源 */
export interface QuotaTable {
  cols: QuotaCol[];
  sources: QuotaSource[];
}

/** 来源分到几张表：列一样的放一张，先 5 小时和周那张（原来的表），再日窗口、周期窗口；空的表不画 */
export function tablesOf(sources: readonly QuotaSource[]): QuotaTable[] {
  const tables: QuotaTable[] = [];
  for (const s of sources) {
    const cols: QuotaCol[] = colsOf(s);
    const same: QuotaTable | undefined = tables.find((t: QuotaTable) => t.cols.join() === cols.join());
    if (same) same.sources.push(s);
    else tables.push({ cols, sources: [s] });
  }
  const order = (t: QuotaTable): number => (t.cols.includes('5h') ? 0 : t.cols.includes('day') ? 1 : 2);
  return tables.sort((a: QuotaTable, b: QuotaTable) => order(a) - order(b));
}

/** 号（池）现在能不能用：yes 能用；no 用不了（用完、冷却、暂停、要重新登录、到期），平均里按 0 算；unknown 读不到，不算进平均。
 * 能不能用由来源判断（网关有保留线、保护线），页面不从百分比推 */
export function usableOf(a: QuotaAccount, pool: QuotaPool | undefined): 'yes' | 'no' | 'unknown' {
  if (a.state === 'login_required' || a.state === 'paused' || a.state === 'expired') return 'no';
  const state: string = pool?.state ?? a.state;
  if (state === 'ok') return 'yes';
  return state === 'unknown' ? 'unknown' : 'no';
}

/** 号为什么用不了，一句话：“周用完，12月1日 03:02 恢复”“冷却中，11月29日 02:00 恢复”“要重新登录”；能用是空串 */
export function offWords(a: QuotaAccount, pool: QuotaPool | undefined): string {
  if (a.state === 'login_required') return '要重新登录';
  if (a.state === 'paused') return '已暂停';
  if (a.state === 'expired') return '已到期';
  const state: string = pool?.state ?? a.state;
  const back: number = pool?.available_at ?? a.available_at ?? 0;
  const when: string = back ? `，${whenWords(back)} 恢复` : '';
  if (state === 'spent') {
    const k: QuotaCol | null = pool ? outKind(pool) : null;
    const spentRead: boolean = !!pool && pool.windows.some((w: QuotaWindow) => w.kind === k && w.left !== null && w.left <= SPENT);
    const word: string = spentRead && k ? (k === 'day' ? '今日额度' : k === 'other' ? '周期额度' : KIND_WORDS[k]) : '额度';
    return `${word}用完${when}`;
  }
  if (state === 'cooling') return `冷却中${when}`;
  if (state === 'paused') return '已暂停';
  if (state === 'login_required') return '要重新登录';
  if (state === 'expired') return '已到期';
  return '';
}

/** 悬停里一个窗口一行：“周 剩 9%，11月30日 19:59 重置，用到 99% 停派”；同一种窗口有几个（周、Fable 周）都列出来 */
function windowLines(pool: QuotaPool, kind: QuotaCol): string[] {
  return pool.windows
    .filter((w: QuotaWindow) => w.kind === kind)
    .map((w: QuotaWindow) => {
      const name: string = w.label || KIND_WORDS[kind];
      if (w.left === null) return `${name} 读不到`;
      const parts: string[] = [`${name} 剩 ${pctOf(w.left)}%`];
      if (w.resets_at) parts.push(`${whenWords(w.resets_at)} 重置`);
      else if (w.left >= 0.995) parts.push('尚未开始计时');
      if (w.ceiling !== undefined && w.ceiling > 0 && w.ceiling < 1) parts.push(`用到 ${pctOf(w.ceiling)}% 停派`);
      return parts.join('，');
    });
}

/** 来源的读数比 ttl 的两倍还旧：表里整份写“—”（数字可能早就不对了），组名下一行说停在几点、为什么 */
const isOld = (source: QuotaSource, now: number): boolean => source.collected_at > 0 && now - source.collected_at > 2 * source.ttl;
const OLD = (source: QuotaSource, now: number): Cell => NONE(`读数停在 ${whenWords(source.collected_at)}（${agoWords(source.collected_at, now)}），太旧不显示`);

/** 同一模型池里是否有另一个未重置的窗口已经用完：用于给未耗尽的伴生窗口（如周已用完时的 5 小时 100%）标灰提示受限。 */
function poolOtherSpentWords(pool: QuotaPool, kind: QuotaCol, now: number, checkedFallback: number): string {
  for (const k of poolCols(pool)) {
    if (k === kind) continue;
    const ow: QuotaWindow | null = pickWindow(pool, k);
    if (!ow || ow.left === null || ow.left > SPENT) continue;
    const oChecked: number = ow.checked_at ?? checkedFallback;
    if (ow.resets_at && ow.resets_at <= now && oChecked < ow.resets_at) continue;
    const when: string = ow.resets_at ? `，${whenWords(ow.resets_at)} 恢复` : '';
    return `${k === 'day' ? '今日额度' : k === 'other' ? '周期额度' : KIND_WORDS[k]}用完${when}`;
  }
  return '';
}

export function cellOf(source: QuotaSource, pool: QuotaPool, kind: QuotaCol, now: number, account?: QuotaAccount): Cell {
  const w: QuotaWindow | null = pickWindow(pool, kind);
  const out: boolean = outKind(pool) === kind;
  if (isOld(source, now)) return OLD(source, now);
  const back: number = pool.available_at ?? w?.resets_at ?? 0;
  if (!w || w.left === null) {
    if (out) {
      const cool: boolean = pool.state === 'cooling';
      const verb: string = cool && rotatesOf(source) ? '再查' : '恢复';
      const left: string = back ? leftWords(back, now) : '';
      return {
        kind: 'out',
        ...(cool ? { cool: true } : {}),
        pct: 0,
        at: back ? `${whenWords(back)} ${verb}` : '',
        ...(left ? { left } : {}),
        stale: false,
        tight: false,
        off: false,
        title: back && left ? `${whenWords(back)} ${verb}（${left}）` : '',
      };
    }
    return NONE(w ? '读不到' : `没有${KIND_WORDS[kind]}窗口的读数`);
  }
  const checked: number = w.checked_at ?? source.collected_at;
  if (!out && w.resets_at && w.resets_at <= now && checked < w.resets_at) {
    return NONE(`${whenWords(w.resets_at)} 已重置，还没有新读数（重置前剩 ${pctOf(w.left)}%）`, '已重置');
  }
  // v84 stale：这次读取降级或失败，表里是更早一次的读数
  const stale: boolean = source.failing || source.stale === true || (checked > 0 && now - checked > source.stale_after);
  const detail: string = windowDetailOf(w, kind);
  const lines: string[] = windowLines(pool, kind);
  const why: string = source.failing ? '，上次读取失败' : source.stale ? '，最近一次读取降级' : '';
  if (stale) lines.push(checked > 0 ? `${agoWords(checked, now)}的读数（${whenWords(checked)}）${why}` : '上次读取失败');
  if (out || w.left <= SPENT) {
    const cool: boolean = pool.state === 'cooling' && out && w.left > SPENT;
    const verb: string = cool && rotatesOf(source) ? '再查' : '恢复';
    const at: number = pool.available_at ?? w.resets_at ?? 0;
    const left: string = at ? leftWords(at, now) : '';
    if (left) lines.push(`冷却预计 ${whenWords(at)} ${verb}（${left}）`);
    return {
      kind: 'out',
      ...(cool ? { cool: true } : {}),
      pct: 0,
      at: at ? `${whenWords(at)} ${verb}` : '',
      ...(left ? { left } : {}),
      ...(detail ? { detail } : {}),
      stale,
      tight: false,
      off: false,
      title: lines.join('\n'),
    };
  }
  const accountOffWhy: string = account && usableOf(account, pool) === 'no' ? offWords(account, pool) : '';
  const siblingSpentWhy: string = !accountOffWhy && account ? poolOtherSpentWords(pool, kind, now, source.collected_at) : '';
  if (accountOffWhy) {
    lines.unshift(`当前不可用（${accountOffWhy}），仅展示窗口原始读数，均值按 0 计入`);
  } else if (siblingSpentWhy) {
    lines.unshift(`同池${siblingSpentWhy}，当前受限（仅展示本窗口原始读数）`);
  }
  const off: boolean = Boolean(accountOffWhy || siblingSpentWhy);
  return {
    kind: 'bar',
    pct: pctOf(w.left),
    at: w.resets_at ? whenWords(w.resets_at) : w.left >= 0.995 ? '未开始计时' : '',
    ...(detail ? { detail } : {}),
    stale,
    tight: !off && w.left < TIGHT,
    off,
    title: lines.join('\n'),
  };
}

/** 账号的名字：登录的邮箱（完整），读不到才用来源给的名字 */
export const nameOf = (a: QuotaAccount): string => a.login || a.name;

/** 手机上账号默认脱敏：邮箱留 @ 前的头两个字（只有一两个字时留一个）和整个域名，中间换成 ***（er***@gmail.com）；
 * 不是邮箱的名字（“工作号”“账号 2”）不算个人信息，原样。截屏发群、旁边有人时不直接露出完整邮箱，点一下账号行再看全的 */
export function maskEmail(name: string): string {
  const at: number = name.lastIndexOf('@');
  if (at <= 0 || at === name.length - 1) return name;
  const local: string = name.slice(0, at);
  const keep: number = [...local].length > 2 ? 2 : 1;
  return `${[...local].slice(0, keep).join('')}***${name.slice(at)}`;
}

/** 整行的话（要重新登录、暂停、到期）；有读数可画的是空串 */
export function rowNote(a: QuotaAccount): string {
  if (a.state === 'login_required') return '要重新登录';
  if (a.state === 'paused') return '已暂停';
  if (a.state === 'expired') return '已到期';
  return '';
}

/** 号在不在用：agy 只有一个池时，在用的号名字前一个蓝点；两个池时蓝点标在模型名前（poolActive） */
export const accountActive = (a: QuotaAccount): boolean => a.pools.length === 1 && a.pools[0].active;

/** 来源折成一行时某一列的平均（用户 11-29 定的口径）：每个号算它现在还能用的那份——能用的号按这一列的剩余，
 * 用不了的号（用完、冷却、暂停、要重新登录、到期）按 0，读不到的号不算；加起来除以算进去的号数。悬停写出算式和谁按 0 算、谁没算 */
export function avgCell(source: QuotaSource, kind: QuotaCol, now: number): Cell {
  if (isOld(source, now)) return OLD(source, now);
  const parts: number[] = [];
  const zero: string[] = [];
  const skipped: string[] = [];
  let staleAll = true;
  for (const a of source.accounts) {
    const p: QuotaPool | undefined = a.pools[0];
    const usable: 'yes' | 'no' | 'unknown' = usableOf(a, p);
    if (usable === 'no') {
      parts.push(0);
      zero.push(`${nameOf(a)} ${offWords(a, p) || '用不了'}`);
      staleAll = false;
      continue;
    }
    const c: Cell = p && usable === 'yes' ? cellOf(source, p, kind, now, a) : NONE();
    if (c.kind === 'none') {
      skipped.push(`${nameOf(a)}${c.at === '已重置' ? ' 已重置、还没有新读数' : ' 读不到'}`);
      continue;
    }
    parts.push(c.kind === 'out' ? 0 : c.pct ?? 0);
    staleAll = staleAll && c.stale;
  }
  if (!parts.length) return NONE(skipped.length ? `没有读得到的号：${skipped.join('；')}` : '');
  const pct: number = Math.round(parts.reduce((sum: number, n: number) => sum + n, 0) / parts.length);
  const n: number = parts.length;
  const sum: string = n <= 12 ? `（${parts.join('+')}）÷ ${n} ≈ ${pct}%` : `${n} 个号相加除以 ${n} ≈ ${pct}%`;
  const lines: string[] = [`${n} 个号的${KIND_WORDS[kind]}剩余平均：${sum}`];
  if (zero.length) lines.push(`现在用不了、按 0 算：${zero.join('；')}`);
  if (skipped.length) lines.push(`没算进去：${skipped.join('；')}`);
  return { kind: 'bar', pct, at: `${n} 个号平均`, stale: staleAll, tight: pct < TIGHT * 100, off: false, title: lines.join('\n') };
}

/** 一个号有没有事：冷却、用完，或有一格剩不到 20%（红点） */
export function accountWarn(source: QuotaSource, a: QuotaAccount, now: number): boolean {
  if (a.state === 'spent' || a.state === 'cooling') return true;
  return a.pools.some((p: QuotaPool) =>
    poolCols(p).some((k: QuotaCol) => {
      const c: Cell = cellOf(source, p, k, now, a);
      return c.tight || c.kind === 'out';
    }),
  );
}

/** 组名后一行小字：来源读不到时说清楚，免得表里一片“—”却不知道为什么。读数太旧（超过 ttl 的两倍）写“读数停在几点 · 原因”；
 * 只是上次没读到写“上次读取没成功 · 原因（数字是几点的）”；读得好好的是空串 */
export function sourceAlert(source: QuotaSource, now: number): string {
  const why: string = source.why ? ` · ${source.why}` : '';
  if (isOld(source, now)) {
    return `读数停在 ${whenWords(source.collected_at)}（${agoWords(source.collected_at, now)}）${source.failing ? why || ' · 上次读取失败' : ''}`;
  }
  if (!source.failing) return '';
  return source.collected_at > 0 ? `上次读取失败${why}，数据停留在 ${whenWords(source.collected_at)}` : `读取失败${why}`;
}

/** v84：组名下一行灰字，来源自己附带的话（status、warning、stale）：有 warning 写它，降级了又没说什么写“来源暂时降级”；
 * 数是上次留下的（stale）而红字没说读数停在几点时，后面接一句“读数停在几点”。和红字（sourceAlert）重复的不写；没有是空串 */
export function sourceNotice(source: QuotaSource, now: number): string {
  const said: string = (source.warning ?? '').trim();
  const words: string = said || (source.status === 'degraded' ? '来源暂时降级' : '');
  if (!words || (source.failing && said === source.why)) return '';
  const kept: boolean = source.stale === true && source.collected_at > 0 && !source.failing && !isOld(source, now);
  return kept ? `${words} · 读数停在 ${whenWords(source.collected_at)}` : words;
}

/** 账号当前不可用的子池列表（单池沿用原语义，多池逐池核对，避免只看 pools[0] 漏掉 3p 等子池） */
function offEntriesOf(a: QuotaAccount): { label: string; why: string }[] {
  if (a.pools.length <= 1) {
    return usableOf(a, a.pools[0]) === 'no' ? [{ label: '', why: offWords(a, a.pools[0]) || '用不了' }] : [];
  }
  const hits: { label: string; why: string }[] = [];
  for (const p of a.pools) {
    if (usableOf(a, p) === 'no') hits.push({ label: p.label || p.key, why: offWords(a, p) || '用不了' });
  }
  return hits;
}

/** 组名旁“k/n 个能用”的悬停：哪几个号现在用不了、为什么 */
export function usableTitle(source: QuotaSource): string {
  const off: string[] = [];
  for (const a of source.accounts) {
    for (const item of offEntriesOf(a)) {
      off.push(item.label ? `${nameOf(a)} · ${item.label}：${item.why}` : `${nameOf(a)}：${item.why}`);
    }
  }
  return off.length ? `现在用不了的号\n${off.join('\n')}` : '';
}

/** 组名后的红点：有号有事 */
export const sourceWarn = (source: QuotaSource, now: number): boolean => source.accounts.some((a: QuotaAccount) => accountWarn(source, a, now));

/** 来源组行上的补充说明：解释红点原因（尤其全部可用但有号低于 20% 时）以及未计入均值的待读账号。 */
export function sourceInlineHints(
  source: QuotaSource,
  cols: readonly QuotaCol[],
  now: number,
  showAvg: boolean,
): { warnTitle: string; note: string; noteTitle: string } {
  if (isOld(source, now)) return { warnTitle: '', note: '', noteTitle: '' };
  const unavailable: string[] = [];
  const tight: string[] = [];
  for (const a of source.accounts) {
    const offItems = offEntriesOf(a);
    if (offItems.length) {
      for (const item of offItems) {
        unavailable.push(item.label ? `${nameOf(a)} · ${item.label}（${item.why}）` : `${nameOf(a)}（${item.why}）`);
      }
    } else if (accountWarn(source, a, now)) {
      tight.push(nameOf(a));
    }
  }
  const warnParts: string[] = [];
  if (unavailable.length) warnParts.push(`${unavailable.length} 个不可用：${unavailable.join('、')}`);
  if (tight.length) warnParts.push(`${tight.length} 个低于 20%：${tight.join('、')}`);
  const warnTitle: string = warnParts.join('；');

  const notes: string[] = [];
  const noteTitles: string[] = [];
  // 全部可用但仍有红点时，显式交代低额度账号数量，消除“全可用却亮红点”的困惑
  if (tight.length > 0 && unavailable.length === 0) {
    notes.push(`${tight.length} 个低于 20%`);
    noteTitles.push(`低于 20% 的账号：${tight.join('、')}`);
  }
  if (showAvg && source.accounts.length > 0) {
    const skippedSet = new Set<string>();
    const skippedDetails: string[] = [];
    for (const k of cols) {
      for (const a of source.accounts) {
        const p: QuotaPool | undefined = a.pools[0];
        const usable = usableOf(a, p);
        if (usable === 'no') continue;
        const c: Cell = p && usable === 'yes' ? cellOf(source, p, k, now, a) : NONE();
        if (c.kind === 'none') {
          const nm: string = nameOf(a);
          if (!skippedSet.has(nm)) {
            skippedSet.add(nm);
            skippedDetails.push(`${nm}（${KIND_WORDS[k]}${c.at === '已重置' ? '已重置待读' : '暂缺读数'}）`);
          }
        }
      }
    }
    if (skippedSet.size > 0) {
      notes.push(`${skippedSet.size} 个待读未计均值`);
      noteTitles.push(`未计入均值的账号：${skippedDetails.join('、')}`);
    }
  }
  return { warnTitle, note: notes.join(' · '), noteTitle: noteTitles.join('\n') };
}

/** 折起来那一行写不写各列的平均：一池能互相顶替的号才写；各管各的（pooled 为 false）不写，平均没有意义 */
export const sumsOf = (source: QuotaSource): boolean => source.pooled !== false;

/** 展开还是折起：用户点过听用户的，否则 Covey 说展开（expand）就展开 */
export const isOpen = (source: QuotaSource, picked: boolean | undefined): boolean => (picked === undefined ? source.expand : picked);

/** 组名旁的小字：Harness 的账号池（rotatesOf）写“N 个号 · 用完自动切换”；各管各的来源（pooled 为 false，比如每个模型一份额度）写“N 项”；
 * 展开的外接来源写“N 个号”；网关和折起的写“k/n 个能用”（读不到的原因另在 sourceAlert） */
export function groupNote(source: QuotaSource, open: boolean): string {
  const n: number = source.accounts.length;
  if (rotatesOf(source)) {
    if (n <= 1 && (source.mode !== undefined || Array.isArray(source.actions))) return `${n} 个号 · 仅单号运行`;
    if (source.mode === 'locked' && source.only) return `${n} 个号 · 已锁定只用「${source.only}」`;
    if (source.mode === 'manual' || (source.manual && Object.keys(source.manual).length > 0)) return `${n} 个号 · 手动指定（用完仍自动接力）`;
    return `${n} 个号 · 用完自动切换`;
  }
  if (source.pooled === false) return `${n} 项`;
  if (open && source.kind !== 'gateway') return `${n} 个号`;
  return source.total > 0 ? `${source.usable}/${source.total} 个可用` : '';
}

/** 侧栏胶囊：某个来源整体见底，或有号要重新登录；都没有是空串（不画）。点了到这一页。
 * 恢复时刻和表里一样写（几月几号几点几分） */
export function capsuleOf(data: QuotaData | null | undefined): string {
  if (!data) return '';
  const low: QuotaSource | undefined = data.sources.find((s: QuotaSource) => s.low);
  if (low) return `${low.title} 额度见底${low.dry && low.next_available_at ? ` · ${whenWords(low.next_available_at)} 恢复` : ''}`;
  const first = data.relogin[0];
  if (!first) return '';
  const same: number = data.relogin.filter((r: { source: string }) => r.source === first.source).length;
  return `${first.source} 有 ${same} 个号要重新登录`;
}

/** 表上方的红条：哪个来源的哪个号要重新登录；没有是空串 */
/** 手机设置首页的额度概览一行：有来源见底或要重新登录时就说那一件（同侧栏胶囊）；否则每个来源“名字 k/n 可用”，读不到的写读不到。
 * 没有来源是空串（不画这一行） */
export function quotaSummary(data: QuotaData | null | undefined): string {
  if (!data || !data.sources.length) return '';
  const urgent: string = capsuleOf(data);
  if (urgent) return urgent;
  return data.sources
    .map((s: QuotaSource) => (s.failing ? `${s.title} 读不到` : s.total > 0 ? `${s.title} ${s.usable}/${s.total} 可用` : s.title))
    .join(' · ');
}

export const reloginLine = (data: QuotaData): string => data.relogin.map((r: { source: string; name: string }) => `${r.source} · ${r.name} 要重新登录`).join('；');

/** 标题行右边的读数时刻；没有读过是空串 */
export const readWords = (data: QuotaData): string => whenWords(data.read_at);

/* ---------- v109：账号池手动切号、三态模式条、单号探测冷却与反调撤销 ---------- */

const DEFAULT_GROUP_LABELS: Readonly<Record<string, string>> = {
  gemini: 'Gemini',
  '3p': 'Claude / GPT',
};

const VALID_ACTIONS = new Set<string>(QUOTA_ACTIONS);

/** 模型组显示名：优先用快照池名，其次内置标准名，兜底用组 key */
export function groupLabelOf(key: string, label?: string): string {
  const clean: string = (label ?? '').trim();
  if (clean) return clean;
  return DEFAULT_GROUP_LABELS[key] ?? key;
}

/** 该来源当前允许执行的手动控制动作（需同时满足 settings.ops 含 quota_account、来源有 actions 且至少 2 个号） */
export function quotaActionsOf(ops: readonly string[] | null | undefined, source: QuotaSource): QuotaAction[] {
  if (!canDo(ops, 'quota_account') || source.accounts.length < 2 || !source.actions?.length) return [];
  const out: QuotaAction[] = [];
  for (const act of source.actions) {
    if (VALID_ACTIONS.has(act) && !out.includes(act)) out.push(act);
  }
  return out;
}

/** 仅配置 1 个轮换账号池账号（隐藏模式条与菜单，底部展示精简加号指引） */
export const isSingleRotatesSource = (source: QuotaSource): boolean => rotatesOf(source) && source.accounts.length === 1;

export interface QuotaGroupOption {
  key: string;
  label: string;
}

/** 收集来源下所有已知模型组（保持快照顺序并补齐 manual/switched 里的组） */
export function sourceGroupsOf(source: QuotaSource): QuotaGroupOption[] {
  const seen = new Map<string, string>();
  for (const a of source.accounts) {
    for (const p of a.pools) {
      if (!p.key) continue;
      if (!seen.has(p.key)) seen.set(p.key, groupLabelOf(p.key, p.label));
    }
  }
  for (const key of Object.keys(source.manual ?? {})) {
    if (key && !seen.has(key)) seen.set(key, groupLabelOf(key));
  }
  for (const key of Object.keys(source.switched ?? {})) {
    if (key && !seen.has(key)) seen.set(key, groupLabelOf(key));
  }
  return [...seen.entries()].map(([key, label]) => ({ key, label }));
}

export type AccountDotKind = '' | 'dot' | 'amberdot' | 'reddot' | 'greydot';
export type AccountTagKind = '' | 'active' | 'manual' | 'locked' | 'paused' | 'cooling' | 'login';

export interface AccountStatusMeta {
  dot: AccountDotKind;
  tagCls: AccountTagKind;
  tag: string;
  note: string;
  noteSub: string;
  isErr: boolean;
  usableForSwitch: boolean;
  unusableHint: string;
}

/** 账号行状态圆点、短标签、停用/重登整行说明及可否切号/锁定 */
export function accountStatusOf(source: QuotaSource, a: QuotaAccount, now: number): AccountStatusMeta {
  const rotates: boolean = rotatesOf(source);
  if (a.state === 'login_required') {
    return {
      dot: 'reddot',
      tagCls: rotates ? 'login' : '',
      tag: rotates ? '需重登' : '',
      note: '要重新登录',
      noteSub: rotates ? '请在终端运行 agy-as 登录该账号后刷新' : '',
      isErr: true,
      usableForSwitch: false,
      unusableHint: '需先重登',
    };
  }
  if (a.state === 'paused') {
    return {
      dot: rotates ? 'greydot' : '',
      tagCls: rotates ? 'paused' : '',
      tag: rotates ? '已暂停' : '',
      note: rotates ? '已暂停参与轮换' : '已暂停',
      noteSub: rotates ? '不会分配新会话，可在右侧菜单随时恢复' : '',
      isErr: false,
      usableForSwitch: false,
      unusableHint: '需先恢复',
    };
  }
  if (a.state === 'expired') {
    return {
      dot: 'reddot',
      tagCls: rotates ? 'login' : '',
      tag: rotates ? '已到期' : '',
      note: '已到期',
      noteSub: '',
      isErr: true,
      usableForSwitch: false,
      unusableHint: '已到期',
    };
  }
  if (!rotates) {
    const red: boolean = accountWarn(source, a, now);
    const active: boolean = accountActive(a);
    return {
      dot: red ? 'reddot' : active ? 'dot' : '',
      tagCls: '',
      tag: '',
      note: '',
      noteSub: '',
      isErr: false,
      usableForSwitch: false,
      unusableHint: '',
    };
  }
  if (a.state === 'cooling') {
    return {
      dot: 'amberdot',
      tagCls: 'cooling',
      tag: '冷却中',
      note: '',
      noteSub: '',
      isErr: false,
      usableForSwitch: false,
      unusableHint: '冷却中',
    };
  }
  if (source.mode === 'locked' && source.only === a.name) {
    return {
      dot: 'amberdot',
      tagCls: 'locked',
      tag: '只用锁定',
      note: '',
      noteSub: '',
      isErr: false,
      usableForSwitch: true,
      unusableHint: '',
    };
  }
  const pinned: boolean =
    a.pinned === true
    || a.pools.some((p: QuotaPool) => p.pinned === true)
    || Object.values(source.manual ?? {}).some((m: QuotaManual) => m.to === a.name);
  if (pinned) {
    return {
      dot: 'dot',
      tagCls: 'manual',
      tag: '手动指定',
      note: '',
      noteSub: '',
      isErr: false,
      usableForSwitch: true,
      unusableHint: '',
    };
  }
  if (a.pools.some((p: QuotaPool) => p.active)) {
    return {
      dot: 'dot',
      tagCls: 'active',
      tag: '在用',
      note: '',
      noteSub: '',
      isErr: false,
      usableForSwitch: true,
      unusableHint: '',
    };
  }
  return {
    dot: '',
    tagCls: '',
    tag: '',
    note: '',
    noteSub: '',
    isErr: false,
    usableForSwitch: true,
    unusableHint: '',
  };
}

/** 模型池名旁的点与短标（锁定 / 手动） */
export function poolBadgeOf(source: QuotaSource, a: QuotaAccount, p: QuotaPool): { dotMode: '' | 'active' | 'locked'; tag: '' | '锁定' | '手动' } {
  const lockedHere: boolean = source.mode === 'locked' && source.only === a.name;
  if (lockedHere) return { dotMode: 'locked', tag: '锁定' };
  const manualHere: boolean = p.pinned === true || source.manual?.[p.key]?.to === a.name;
  if (manualHere) return { dotMode: p.active ? 'active' : '', tag: '手动' };
  return { dotMode: p.active ? 'active' : '', tag: '' };
}

export interface AccountTopicsInfo {
  count: number;
  text: string;
  title: string;
}

/** 活跃话题统计口径说明（账号行悬停与切号确认弹窗共用） */
export const ACTIVE_TOPICS_SCOPE = '仅统计在做、排队、等你、回看、长命令，或近 3 天有对话的未退役话题';

/** 账号当前的活跃话题数（仅在后端推送 topics 且大于 0 时返回；为 0、只读网关与旧版本返回 null） */
export function accountTopicsOf(a: QuotaAccount): AccountTopicsInfo | null {
  const poolHas: boolean = a.pools.some((p: QuotaPool) => typeof p.topics === 'number' && Number.isFinite(p.topics) && p.topics >= 0);
  const acctHas: boolean = typeof a.topics === 'number' && Number.isFinite(a.topics) && a.topics >= 0;
  if (!acctHas && !poolHas) return null;
  const count: number = acctHas
    ? Math.max(0, Math.floor(a.topics as number))
    : a.pools.reduce((sum: number, p: QuotaPool) => sum + (typeof p.topics === 'number' && Number.isFinite(p.topics) && p.topics > 0 ? Math.floor(p.topics) : 0), 0);
  if (count <= 0) return null;
  const poolParts: string[] = a.pools
    .filter((p: QuotaPool) => Boolean(p.label || p.key) && typeof p.topics === 'number' && Number.isFinite(p.topics) && Math.floor(p.topics) > 0)
    .map((p: QuotaPool) => `${groupLabelOf(p.key, p.label)} ${Math.floor(p.topics as number)} 个活跃话题`);
  const head: string = poolParts.length ? poolParts.join(' · ') : `当前共 ${count} 个活跃话题`;
  return {
    count,
    text: `${count} 个活跃话题`,
    title: `${head}\n${ACTIVE_TOPICS_SCOPE}`,
  };
}

/** 账号行内读数更新时间（优先各窗口最新 checked_at，其次 probed_at，最后 source.collected_at） */
export function accountUpdatedOf(source: QuotaSource, a: QuotaAccount, now: number): { text: string; stale: boolean } {
  let latest = 0;
  for (const p of a.pools) {
    for (const w of p.windows) {
      if (typeof w.checked_at === 'number' && w.checked_at > latest) latest = w.checked_at;
    }
  }
  if (typeof a.probed_at === 'number' && a.probed_at > latest) latest = a.probed_at;
  if (latest <= 0 && rotatesOf(source) && source.collected_at > 0 && a.state !== 'paused' && a.state !== 'login_required' && a.state !== 'expired') {
    latest = source.collected_at;
  }
  if (latest <= 0) return { text: '', stale: false };
  const ago: string = agoWords(latest, now);
  const stale: boolean = source.failing || source.stale === true || (source.stale_after > 0 && now - latest > source.stale_after);
  return { text: `${ago}更新`, stale };
}

/** 单号探测本地乐观时间戳（记录发起前服务端已有的 probed_at，避免覆盖已有冷却或新版真实读数） */
export interface LocalProbeMark {
  at: number;
  prevServerProbedAt: number;
}

/** 识别后端 probe_one 回执是否命中已有 2 分钟冷却（命中时服务端不更新 probed_at，前端绝不重锁满 120 秒） */
export function isProbeCooldownHit(message: string): boolean {
  return /(?:刚查过|冷却中|请\s*\d+\s*秒后再试)/u.test(message);
}

/** 单号按需探测剩余冷却秒数（0 表示当前可探测；不覆盖服务端仍在进行的已有冷却或更新后的真实 probed_at） */
export function probeCooldownLeft(
  a: QuotaAccount,
  now: number,
  localProbed: number | LocalProbeMark = 0,
): number {
  const serverAt: number = typeof a.probed_at === 'number' && Number.isFinite(a.probed_at) && a.probed_at > 0
    ? a.probed_at
    : 0;
  const serverActive: boolean = serverAt > 0 && now - serverAt >= -30 && now - serverAt < PROBE_COOLDOWN_SEC;
  let localAt = 0;
  if (typeof localProbed === 'number') {
    localAt = !serverActive && localProbed > 0 ? localProbed : 0;
  } else if (localProbed && localProbed.at > 0) {
    const serverUpdated: boolean = serverAt > localProbed.prevServerProbedAt;
    localAt = !serverUpdated && !serverActive ? localProbed.at : 0;
  }
  const last: number = Math.max(serverAt, localAt);
  if (!(last > 0)) return 0;
  const elapsed: number = now - last;
  if (elapsed < 0) return elapsed >= -30 ? PROBE_COOLDOWN_SEC : 0;
  if (elapsed >= PROBE_COOLDOWN_SEC) return 0;
  return Math.max(1, Math.ceil(PROBE_COOLDOWN_SEC - elapsed));
}

export interface GroupQuotaBrief {
  text: string;
  /** 是否属于偏低、冷却或用完等需醒目标红的组 */
  tight: boolean;
  /** 仍可切但低于 20% 的低额度预警（区别于不可切的 spent / cooling） */
  low: boolean;
  spent: boolean;
  /** 目标组已用完或冷却中：后端 use 会直接拒收，前端应明示原因并禁用确认按钮 */
  blocked: boolean;
  blockReason: '' | 'spent' | 'cooling';
  /** 不可切组的预计恢复或再查时刻（上海时间），未知为空串 */
  recoverAt: string;
}

/** 设为在用浮层内：目标号在指定模型组的实时剩余摘要、低额度预警与不可切判定 */
export function groupQuotaBrief(source: QuotaSource, a: QuotaAccount, groupKey: string, now: number): GroupQuotaBrief {
  const p: QuotaPool | undefined = a.pools.find((x: QuotaPool) => x.key === groupKey);
  if (!p) {
    return { text: '还没有读数', tight: false, low: false, spent: false, blocked: false, blockReason: '', recoverAt: '' };
  }
  const poolRecover = (): string => {
    if (p.available_at && p.available_at > now) return whenWords(p.available_at);
    const outWin: QuotaWindow | undefined = p.windows.find((w: QuotaWindow) => w.left !== null && w.left <= 0 && Boolean(w.resets_at));
    if (outWin?.resets_at && outWin.resets_at > now) return whenWords(outWin.resets_at);
    return p.available_at ? whenWords(p.available_at) : '';
  };
  if (p.state === 'cooling') {
    return { text: '冷却中', tight: true, low: false, spent: false, blocked: true, blockReason: 'cooling', recoverAt: poolRecover() };
  }
  if (p.state === 'spent') {
    return { text: '已用完', tight: true, low: false, spent: true, blocked: true, blockReason: 'spent', recoverAt: poolRecover() };
  }
  const c5: Cell = cellOf(source, p, '5h', now, a);
  const c7: Cell = cellOf(source, p, '7d', now, a);
  if (c5.kind === 'none' && c7.kind === 'none') {
    return { text: '读数待更新', tight: false, low: false, spent: false, blocked: false, blockReason: '', recoverAt: '' };
  }
  if (c5.kind === 'out' || c7.kind === 'out') {
    const isCool: boolean = Boolean(c5.cool || c7.cool);
    return {
      text: isCool ? '冷却中' : '已用完',
      tight: true,
      low: false,
      spent: !isCool,
      blocked: true,
      blockReason: isCool ? 'cooling' : 'spent',
      recoverAt: poolRecover(),
    };
  }
  const p5: string = c5.kind === 'bar' && c5.pct !== null ? `${c5.pct}%` : '—';
  const p7: string = c7.kind === 'bar' && c7.pct !== null ? `${c7.pct}%` : '—';
  const low: boolean = c5.tight || c7.tight || (c5.pct !== null && c5.pct < TIGHT * 100) || (c7.pct !== null && c7.pct < TIGHT * 100);
  return { text: `5h ${p5} · 周 ${p7}`, tight: low, low, spent: false, blocked: false, blockReason: '', recoverAt: '' };
}

/** 打开「设为在用」浮层时的默认模型组：优先未在用且可切的组，其次任意可切组，避免默认落到已用完或冷却组 */
export function pickDefaultSwitchGroup(
  source: QuotaSource,
  account: QuotaAccount,
  groups: readonly QuotaGroupOption[],
  now: number,
): string {
  if (!groups.length) return '';
  const isActive = (key: string): boolean => account.pools.some((p: QuotaPool) => p.key === key && p.active);
  const isUsable = (key: string): boolean => !groupQuotaBrief(source, account, key, now).blocked;
  return (
    groups.find((g: QuotaGroupOption) => !isActive(g.key) && isUsable(g.key))?.key
    ?? groups.find((g: QuotaGroupOption) => isUsable(g.key))?.key
    ?? groups.find((g: QuotaGroupOption) => !isActive(g.key))?.key
    ?? groups[0].key
  );
}

export interface AffectedSwitchTopics {
  count: number;
  groups: string[];
  fromNames: string[];
  fromLabel: string;
}

/** 按所选模型组汇总其他账号上当前的活跃话题数（用于交接强切影响预估与主钮文案） */
export function affectedTopicsForSwitch(
  source: QuotaSource,
  targetName: string,
  groupKeys: readonly string[],
): AffectedSwitchTopics {
  const groups: string[] = [...new Set(groupKeys.filter(Boolean))];
  const groupSet = new Set<string>(groups);
  let count = 0;
  const fromNames: string[] = [];
  for (const a of source.accounts) {
    if (a.name === targetName) continue;
    let mine = 0;
    for (const p of a.pools) {
      if (!groupSet.has(p.key)) continue;
      if (typeof p.topics === 'number' && Number.isFinite(p.topics) && p.topics > 0) {
        mine += Math.floor(p.topics);
      }
    }
    if (mine > 0) {
      count += mine;
      fromNames.push(a.name);
    }
  }
  return {
    count,
    groups,
    fromNames,
    fromLabel: fromNames.length ? fromNames.join('、') : '其他号',
  };
}

export interface ModeBarManualLine {
  groupKey: string;
  groupLabel: string;
  to: string;
  atText: string;
  tierText: string;
  isAutoFollow: false;
}

export interface ModeBarAutoFollowLine {
  groupKey: string;
  groupLabel: string;
  activeName: string;
  isAutoFollow: true;
}

export type ModeBarModel =
  | {
      mode: 'locked';
      badge: string;
      only: string;
      canBackAuto: boolean;
    }
  | {
      mode: 'manual';
      badge: string;
      lines: (ModeBarManualLine | ModeBarAutoFollowLine)[];
      canBackAuto: boolean;
    }
  | {
      mode: 'auto';
      badge: string;
      switched: { atText: string; from: string; to: string; why: string } | null;
      ruleText: string;
      canBackAuto: false;
    };

/** 组上方三态模式条视图模型；单号或只读不可控来源返回 null */
export function modeBarOf(source: QuotaSource, ops: readonly string[] | null | undefined): ModeBarModel | null {
  const actions: QuotaAction[] = quotaActionsOf(ops, source);
  if (!actions.length) return null;
  const canBackAuto: boolean = actions.includes('auto');
  const groups: QuotaGroupOption[] = sourceGroupsOf(source);
  const labelMap = new Map<string, string>(groups.map((g: QuotaGroupOption) => [g.key, g.label]));

  if (source.mode === 'locked' && source.only) {
    return {
      mode: 'locked',
      badge: '锁定只用',
      only: source.only,
      canBackAuto,
    };
  }

  const manualEntries: [string, QuotaManual][] = Object.entries(source.manual ?? {}).filter(([, m]) => Boolean(m?.to));
  if (source.mode === 'manual' || manualEntries.length > 0) {
    const lines: (ModeBarManualLine | ModeBarAutoFollowLine)[] = [];
    const manualKeys = new Set<string>();
    const orderedKeys: string[] = [
      ...groups.map((g: QuotaGroupOption) => g.key).filter((k: string) => Boolean(source.manual?.[k]?.to)),
      ...manualEntries.map(([k]) => k).filter((k: string) => !labelMap.has(k)),
    ];
    for (const key of orderedKeys) {
      const m: QuotaManual | undefined = source.manual?.[key];
      if (!m?.to) continue;
      manualKeys.add(key);
      lines.push({
        groupKey: key,
        groupLabel: labelMap.get(key) ?? groupLabelOf(key),
        to: m.to,
        atText: m.at > 0 ? whenWords(m.at) : '',
        tierText: m.move ? '交接强切' : '平滑切换',
        isAutoFollow: false,
      });
    }
    for (const g of groups) {
      if (manualKeys.has(g.key)) continue;
      const activeAcc: QuotaAccount | undefined = source.accounts.find((a: QuotaAccount) =>
        a.pools.some((p: QuotaPool) => p.key === g.key && p.active),
      );
      lines.push({
        groupKey: g.key,
        groupLabel: g.label,
        activeName: activeAcc?.name ?? '',
        isAutoFollow: true,
      });
    }
    return {
      mode: 'manual',
      badge: '手动指定',
      lines,
      canBackAuto,
    };
  }

  let latestSwitch: QuotaSwitch | null = null;
  for (const sw of Object.values(source.switched ?? {})) {
    if (sw && sw.at > 0 && (!latestSwitch || sw.at > latestSwitch.at)) latestSwitch = sw;
  }
  const ruleText: string = source.switch_rule === 'order'
    ? '按名单顺序自动选号，用完自动切换 · 还没有近期换号记录'
    : '用完自动切到重置时间最近的可用号 · 还没有近期换号记录';
  return {
    mode: 'auto',
    badge: '自动模式',
    switched: latestSwitch
      ? {
          atText: whenWords(latestSwitch.at),
          from: latestSwitch.from,
          to: latestSwitch.to,
          why: latestSwitch.why,
        }
      : null,
    ruleText,
    canBackAuto: false,
  };
}

/** 构造操作成功后的行内「撤销」反调载荷（基于操作前快照；无法精确反调或只读探测返回 null） */
/** 按操作前来源快照推导反调撤销载荷；仅当单条请求可无损恢复全部组状态且目标确有变化时返回，否则返回 null */
export function undoPayloadFor(
  before: QuotaSource,
  req: QuotaAccountPayload,
  allowedActions: readonly QuotaAction[],
): QuotaAccountPayload | null {
  const can = (act: QuotaAction): boolean => allowedActions.includes(act);
  if (req.action === 'probe') return null;
  if (req.action === 'pause' && req.name && can('resume')) {
    const acc: QuotaAccount | undefined = before.accounts.find((a: QuotaAccount) => a.name === req.name);
    if (acc?.state === 'paused') return null;
    return { source: before.id, action: 'resume', name: req.name };
  }
  if (req.action === 'resume' && req.name && can('pause')) {
    const acc: QuotaAccount | undefined = before.accounts.find((a: QuotaAccount) => a.name === req.name);
    if (acc && acc.state !== 'paused') return null;
    return { source: before.id, action: 'pause', name: req.name };
  }
  const prevManuals: [string, QuotaManual][] = Object.entries(before.manual ?? {}).filter(([, m]) => Boolean(m?.to));
  const singleManualUndo = (entries: [string, QuotaManual][], groups?: string[]): QuotaAccountPayload | null => {
    if (!entries.length || !can('use')) return null;
    const targets = new Set(entries.map(([, m]) => m.to));
    const moves = new Set(entries.map(([, m]) => Boolean(m.move)));
    if (targets.size !== 1 || moves.size !== 1) return null;
    return {
      source: before.id,
      action: 'use',
      name: entries[0][1].to,
      groups: groups ? [...groups] : entries.map(([g]) => g),
      move: Boolean(entries[0][1].move),
    };
  };
  if (req.action === 'only') {
    if (before.mode === 'locked' && before.only) {
      if (before.only === req.name) return null;
      return can('only') ? { source: before.id, action: 'only', name: before.only } : null;
    }
    if (prevManuals.length > 0) return singleManualUndo(prevManuals);
    return can('auto') ? { source: before.id, action: 'auto' } : null;
  }
  if (req.action === 'use') {
    if (before.mode === 'locked' && before.only) {
      return can('only') ? { source: before.id, action: 'only', name: before.only } : null;
    }
    const allGroupKeys: string[] = sourceGroupsOf(before).map((g: QuotaGroupOption) => g.key);
    const reqGroups: string[] = [...new Set((req.groups?.length ? req.groups : allGroupKeys).filter(Boolean))];
    if (!reqGroups.length) return null;
    if (prevManuals.length === 0) {
      return can('auto') ? { source: before.id, action: 'auto' } : null;
    }
    const reqMove: boolean = Boolean(req.move);
    const prevOnReq: [string, QuotaManual][] = reqGroups
      .map((g: string): [string, QuotaManual] | null => (before.manual?.[g]?.to ? [g, before.manual[g]] : null))
      .filter((x): x is [string, QuotaManual] => x !== null);
    if (prevOnReq.length !== reqGroups.length) return null;
    if (prevOnReq.every(([, m]) => m.to === req.name && Boolean(m.move) === reqMove)) return null;
    return singleManualUndo(prevOnReq, reqGroups);
  }
  if (req.action === 'auto') {
    if (before.mode === 'locked' && before.only) {
      return can('only') ? { source: before.id, action: 'only', name: before.only } : null;
    }
    if (prevManuals.length > 0) return singleManualUndo(prevManuals);
    return null;
  }
  return null;
}

/** 同步在途防连点锁：点击瞬间同步占锁，杜绝同帧双击连发多条 quota_account */
export interface InFlightLock {
  locked: () => boolean;
  run: <T>(task: () => Promise<T>) => Promise<T | null>;
}

export function createInFlightLock(): InFlightLock {
  let busy = false;
  return {
    locked: () => busy,
    run: async <T>(task: () => Promise<T>): Promise<T | null> => {
      if (busy) return null;
      busy = true;
      try {
        return await task();
      } finally {
        busy = false;
      }
    },
  };
}

/* ---------- 方案 A 平铺节奏仪表条列：新旧预算文案兼容、共享重置时刻、通用满额收敛与 3 秒巡检 ---------- */

export interface AccountDisplayName {
  name: string;
  money: string;
  isMoney: boolean;
}

/** 兼容新旧两种预算型账号名（如新版“个人 剩¥2859/¥5000”或旧版“个人日额（¥5000）”），拆分主名与金额副标 */
export function parseAccountDisplay(alias: string): AccountDisplayName {
  const raw: string = alias.trim();
  const mNew = /^(.+?)\s+((?:剩|余|已用)?[¥$][^\s]+)$/u.exec(raw);
  if (mNew) return { name: mNew[1].trim(), money: mNew[2].trim(), isMoney: true };
  const mOld = /^(.+?)[（(]([¥$][^）)]+)[）)]$/u.exec(raw);
  if (mOld) return { name: mOld[1].trim(), money: `总额 ${mOld[2].trim()}`, isMoney: true };
  return { name: raw, money: '', isMoney: false };
}

/** 单窗口、恰好 2 项均含金额预算且无整行异常的独立来源（如个人/团队双预算池，支持 day/other）：桌面双列同栅格并排 */
export function isBudgetPairSource(source: QuotaSource, cols: readonly QuotaCol[]): boolean {
  return (
    source.pooled === false
    && !rotatesOf(source)
    && !cols.includes('5h')
    && !cols.includes('7d')
    && source.accounts.length === 2
    && source.accounts.every((a: QuotaAccount) =>
      !rowNote(a)
      && a.pools.length <= 1
      && parseAccountDisplay(a.name).isMoney
      && (!a.pools[0] || poolDisplayCols(source, a.pools[0], cols).length === 1),
    )
  );
}

/** 提取单窗口来源内全部正常项完全一致的重置时刻，提到组头避免每行重复抄写（双窗口来源各窗口重置时刻不同，不提组头防误导） */
export function sharedResetOf(source: QuotaSource, cols: readonly QuotaCol[], now: number): string {
  if (cols.length !== 1 || isOld(source, now)) return '';
  const resets = new Set<string>();
  let count = 0;
  for (const a of source.accounts) {
    if (rowNote(a)) continue;
    for (const p of a.pools) {
      for (const k of cols) {
        const c: Cell = cellOf(source, p, k, now, a);
        if (c.kind !== 'bar') continue;
        if (!c.at || c.at === '未开始计时' || c.at === '已重置') continue;
        resets.add(c.at);
        count += 1;
      }
    }
  }
  return count >= 2 && resets.size === 1 ? [...resets][0] : '';
}

/** 所有 pooled: false 独立分项来源共用的满额收敛阈值：100% 满额健康项超过 3 项自动收成一行 */
export const FULL_FOLD_THRESHOLD = 3;

export interface FlatAccountPartition {
  visible: QuotaAccount[];
  foldedFull: QuotaAccount[];
}

/** 通用满额收敛规则（覆盖全部 pooled: false 独立分项来源，无单源特判）：
 * 有消耗/偏紧/用完/异常项始终外露；100% 满额健康项超过 3 项时自动收成可原地展开的一行 */
export function partitionFlatAccounts(
  source: QuotaSource,
  cols: readonly QuotaCol[],
  now: number,
): FlatAccountPartition {
  if (source.pooled !== false || rotatesOf(source) || isOld(source, now)) {
    return { visible: source.accounts, foldedFull: [] };
  }
  const active: QuotaAccount[] = [];
  const full: QuotaAccount[] = [];
  for (const a of source.accounts) {
    if (a.state !== 'ok' || !a.pools.length) {
      active.push(a);
      continue;
    }
    let hasBar = false;
    let allFullHealthy = true;
    for (const p of a.pools) {
      if (p.state !== 'ok') {
        allFullHealthy = false;
        break;
      }
      for (const k of poolDisplayCols(source, p, cols)) {
        const c: Cell = cellOf(source, p, k, now, a);
        if (c.kind === 'none') continue;
        if (c.kind === 'bar' && (c.pct ?? 0) >= 100 && !c.off && !c.stale) {
          hasBar = true;
        } else {
          allFullHealthy = false;
          break;
        }
      }
      if (!allFullHealthy) break;
    }
    if (hasBar && allFullHealthy) full.push(a);
    else active.push(a);
  }
  if (full.length > FULL_FOLD_THRESHOLD) {
    return { visible: active, foldedFull: full };
  }
  return { visible: [...active, ...full], foldedFull: [] };
}

export type SourceHealthLevel = 'error' | 'critical' | 'warn' | 'ok';

export interface SourceHealth {
  level: SourceHealthLevel;
  minPct: number | null;
  badge: string;
}

/** 来源整体健康度：供顶部 3 秒巡检条直达与分节头状态短标共用 */
export function sourceHealthOf(source: QuotaSource, cols: readonly QuotaCol[], now: number): SourceHealth {
  if (isOld(source, now)) return { level: 'error', minPct: null, badge: '读数过旧' };
  if (source.failing) return { level: 'error', minPct: null, badge: '读取失败' };
  let minPct = 101;
  let hasOut = false;
  let hasCool = false;
  let hasLogin = false;
  let hasExpired = false;
  for (const a of source.accounts) {
    if (a.state === 'login_required') { hasLogin = true; continue; }
    if (a.state === 'expired') { hasExpired = true; continue; }
    if (a.state === 'paused') continue;
    if (a.state === 'cooling') hasCool = true;
    for (const p of a.pools) {
      if (p.state === 'cooling') hasCool = true;
      for (const k of poolDisplayCols(source, p, cols)) {
        const c: Cell = cellOf(source, p, k, now, a);
        if (c.kind === 'out') {
          if (c.cool) hasCool = true;
          else { hasOut = true; minPct = 0; }
        } else if (c.kind === 'bar' && !c.off && c.pct !== null && c.pct < minPct) {
          minPct = c.pct;
        }
      }
    }
  }
  const pctVal: number | null = minPct <= 100 ? minPct : null;
  if (hasLogin) return { level: 'critical', minPct: pctVal, badge: '需重登' };
  if (hasExpired) return { level: 'critical', minPct: pctVal, badge: '已到期' };
  if (hasOut) return { level: 'critical', minPct: 0, badge: '已用完' };
  if (minPct < TIGHT * 100) return { level: 'critical', minPct, badge: '低于 20%' };
  if (hasCool) return { level: 'warn', minPct: pctVal, badge: '冷却中' };
  if (minPct < 50) return { level: 'warn', minPct, badge: `剩 ${minPct}%` };
  return { level: 'ok', minPct: pctVal, badge: '充裕' };
}

export interface InspectionAlert {
  sourceId: string;
  title: string;
  level: 'error' | 'critical' | 'warn';
  badge: string;
}

export interface InspectionSummary {
  tone: 'alert' | 'warn' | 'ok';
  alerts: InspectionAlert[];
  activeSummary: string;
  budgetSummary: string;
}

/** 顶部 3 秒巡检条默认外露的直达芯片上限；超出部分通过显式「+N 项」展开按钮呈现，绝不静默截尾 */
export const STRIP_ALERT_PREVIEW = 2;

export interface StripAlertSlice {
  shown: readonly InspectionAlert[];
  hidden: readonly InspectionAlert[];
  expandable: boolean;
}

export function sliceStripAlerts(
  alerts: readonly InspectionAlert[],
  expanded: boolean,
  limit = STRIP_ALERT_PREVIEW,
): StripAlertSlice {
  const cap: number = Math.max(1, limit);
  if (alerts.length <= cap) {
    return { shown: alerts, hidden: [], expandable: false };
  }
  if (expanded) {
    return { shown: alerts, hidden: [], expandable: true };
  }
  return {
    shown: alerts.slice(0, cap),
    hidden: alerts.slice(cap),
    expandable: true,
  };
}

/** 顶部 3 秒巡检条摘要：优先提炼红警/失败来源，次选偏紧/冷却，并附在用轮换账号与预算余额快览 */
export function inspectionOf(data: QuotaData, now: number): InspectionSummary {
  const urgent: InspectionAlert[] = [];
  const warns: InspectionAlert[] = [];
  let activeSummary = '';
  let budgetSummary = '';

  for (const s of data.sources) {
    const cols: QuotaCol[] = colsOf(s);
    const h: SourceHealth = sourceHealthOf(s, cols, now);
    if (h.level === 'critical' || h.level === 'error') {
      urgent.push({ sourceId: s.id, title: s.title, level: h.level, badge: h.badge });
    } else if (h.level === 'warn') {
      warns.push({ sourceId: s.id, title: s.title, level: 'warn', badge: h.badge });
    }
    if (!activeSummary && rotatesOf(s)) {
      const actives: QuotaAccount[] = s.accounts.filter((a: QuotaAccount) => a.pools.some((p: QuotaPool) => p.active));
      if (actives.length === 1) {
        const topics: AccountTopicsInfo | null = accountTopicsOf(actives[0]);
        activeSummary = `在用 ${actives[0].name}${topics ? ` · ${topics.count} 话题` : ''}`;
      } else if (actives.length > 1) {
        activeSummary = `在用 ${actives.map((a: QuotaAccount) => a.name).join(' / ')}`;
      }
    }
    if (!budgetSummary && s.pooled === false && s.accounts.length > 0) {
      const firstMoney = parseAccountDisplay(s.accounts[0].name);
      if (firstMoney.isMoney && firstMoney.money) {
        const shortTitle: string = s.title.split(/\s+/u)[0] || s.title;
        budgetSummary = `${shortTitle} ${firstMoney.money}`;
      }
    }
  }

  if (urgent.length > 0) {
    return { tone: 'alert', alerts: urgent, activeSummary, budgetSummary };
  }
  if (warns.length > 0) {
    return { tone: 'warn', alerts: warns, activeSummary, budgetSummary };
  }
  return { tone: 'ok', alerts: [], activeSummary, budgetSummary };
}
