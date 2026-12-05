import { createHash } from 'crypto';
import type { SyncItem } from '@shared/api.interface';

export function asRows<T>(res: unknown): T[] {
  if (Array.isArray(res)) return res as T[];
  const rows: unknown = (res as { rows?: unknown } | null)?.rows;
  return Array.isArray(rows) ? (rows as T[]) : [];
}

export function str(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : fallback;
}

export function num(v: unknown, fallback = 0): number {
  return typeof v === 'number' && Number.isFinite(v) ? v : fallback;
}

export function arr<T>(v: unknown): T[] {
  return Array.isArray(v) ? (v as T[]) : [];
}

export function obj(v: unknown): Record<string, unknown> {
  return v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : {};
}

/** 是不是普通对象（不是 null、不是数组） */
export const isObj = (v: unknown): boolean => !!v && typeof v === 'object' && !Array.isArray(v);

/** 有限数原样，别的是 undefined */
export const finite = (v: unknown): number | undefined => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

/** 正的有限数（秒、时刻），别的当 0 */
export const seconds = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0);

/** 非负整数（个数），别的当 0。版本与更新（workbench.upgrade.ts）要的是正整数，它另写一个 */
export const count = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0);

/** 截前 n 个 UTF-16 单元（不按字数）。周期任务（workbench.schedules.ts）按字截，它另写一个 */
export const cut = (v: unknown, n: number): string => str(v).slice(0, n);

/** 一条查询里 json_agg 出来的一列 → 行数组（驱动已解析成数组就直接用，是串就解析；别的当空） */
export function jsonRows<T>(v: unknown): T[] {
  const raw: unknown = typeof v === 'string' ? safeJson(v) : v;
  return Array.isArray(raw) ? (raw as T[]) : [];
}

/** JSON.parse，解析不了是 null */
export function safeJson(v: string): unknown {
  try {
    return JSON.parse(v);
  } catch {
    return null;
  }
}

/** 查询报“表不存在”（42P01）：新表还没在这个库里建。drizzle 可能把驱动的错包一层（cause） */
export function missingTable(e: unknown): boolean {
  const err = e as { code?: unknown; cause?: { code?: unknown } } | null;
  return err?.code === '42P01' || err?.cause?.code === '42P01';
}

/** 查询报“列不存在”（42703）：老库还没跑加列迁移。drizzle 可能把驱动的错包一层（cause） */
export function missingColumn(e: unknown): boolean {
  const err = e as { code?: unknown; cause?: { code?: unknown } } | null;
  return err?.code === '42703' || err?.cause?.code === '42703';
}

/** 查询参数里的整数：不是整数、超出 [lo, hi] 就是 null（调用方用默认） */
export function intParam(raw: unknown, lo: number, hi: number): number | null {
  if (raw === undefined || raw === null || raw === '') return null;
  const n: number = Number(raw);
  return Number.isInteger(n) && n >= lo && n <= hi ? n : null;
}

/** 查询参数里的数（秒、seq 这类）：不是有限数就是 null */
export function numParam(raw: unknown): number | null {
  if (raw === undefined || raw === null || raw === '') return null;
  const n: number = Number(raw);
  return Number.isFinite(n) ? n : null;
}

export const MAX_BODY_BYTES = 64 * 1024;

/** 正文单条 ≤64 KB，超了截断并写明 */
export function clipBody(body: string): string {
  const buf: Buffer = Buffer.from(body, 'utf8');
  if (buf.length <= MAX_BODY_BYTES) return body;
  const head: string = buf.subarray(0, MAX_BODY_BYTES).toString('utf8');
  return `${head}\n\n…（正文超过 64 KB，已截断）`;
}

export function oneLine(text: string, max = 120): string {
  const flat: string = text.replace(/\s+/gu, ' ').trim();
  return flat.length > max ? `${flat.slice(0, max)}…` : flat;
}

const ENTITIES: Record<string, string> = { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", '#39': "'", '#x27': "'", '#x2F': '/', '#47': '/' };

/** 步骤说明在 Covey 的执行轨迹里是给飞书卡片转义过的（`&amp;&amp;`、`&lt;&lt;`、`&quot;`），网页按纯文字显示，
 * 要先还原一次，不然页面上看到的是 `cd … &amp;&amp; git fetch`（T550 评审 P1-10）。只还原这几个常见实体，没转义过的原样不动。 */
export function unescapeHtml(s: string): string {
  return s.includes('&') ? s.replace(/&(amp|lt|gt|quot|apos|#39|#x27|#x2F|#47);/giu, (m: string, k: string) => ENTITIES[k] ?? ENTITIES[k.toLowerCase()] ?? m) : s;
}

/** 写进库会让快照变的条目（data_rev 加一）：专项、话题、轮次、问题，和设置条目里的 asks（快照里的“要你处理”） */
export function touchesSnapshot(type: string, key: string): boolean {
  return type === 'project' || type === 'topic' || type === 'turn' || type === 'question' || (type === 'settings' && key === 'asks');
}

/** 单调同步版本号：允许安全整数或数字串（pg bigint 驱动常返回串），非法或缺失一律回 0（兼容旧 Bridge） */
export function verOf(v: unknown): number {
  if (typeof v === 'number') return Number.isSafeInteger(v) && v > 0 ? v : 0;
  if (typeof v === 'string' && /^\d{1,16}$/u.test(v.trim())) {
    const n: number = Number(v.trim());
    return Number.isSafeInteger(n) && n > 0 ? n : 0;
  }
  return 0;
}

/** 同一批里同一类同一个 key 出现几次时保留版本最大的一条（版本相同留后一条，整批 insert ... on conflict 不能在一条语句里改同一行两次） */
export function lastOfEach(items: SyncItem[]): SyncItem[] {
  const best = new Map<string, { idx: number; ver: number }>();
  items.forEach((it: SyncItem, i: number) => {
    const v: number = verOf(it.ver);
    const prev = best.get(it.key);
    if (!prev || v >= prev.ver) best.set(it.key, { idx: i, ver: v });
  });
  return items.filter((it: SyncItem, i: number) => best.get(it.key)?.idx === i);
}

/** K6（T1082）：?skip=1,2,3 → 不重复的非负整数 seq，最多 max 个；认不出的跳过 */
export function parseSkip(raw: unknown, max: number): number[] {
  if (typeof raw !== 'string' || !raw) return [];
  const out: number[] = [];
  for (const part of raw.split(',')) {
    const t: string = part.trim();
    if (!/^\d{1,15}$/u.test(t)) continue;
    const n: number = Number(t);
    if (!out.includes(n)) out.push(n);
    if (out.length >= max) break;
  }
  return out;
}

/** K7（T1082 二期）：一组字符串的集合哈希：按字典序排好、换行连起来，sha256 取前 16 位十六进制（顺序无关，增删一个就变）。
 *  快照的 keys_hash（话题 key）、questions_hash（开着的问题 key:rev:改动毫秒）都用它 */
export function setHash(items: readonly string[]): string {
  return createHash('sha256').update([...items].sort().join('\n')).digest('hex').slice(0, 16);
}
