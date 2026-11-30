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

/** 查询报“表不存在”（42P01）：新表还没在这个库里建。drizzle 可能把驱动的错包一层（cause） */
export function missingTable(e: unknown): boolean {
  const err = e as { code?: unknown; cause?: { code?: unknown } } | null;
  return err?.code === '42P01' || err?.cause?.code === '42P01';
}

/** K1（T1082）：sync_state 里 data_rev 一行的值（{n, base}）→ 版本串 `<base>.<n>`；没有这一行、形状不对是 '0'。
 *  base 是这一行第一次建时的时刻（36 进制毫秒），库重建以后计数从 1 重来也不会和旧的撞上 */
export function revOf(v: unknown): string {
  let raw: unknown = v;
  if (typeof v === 'string') {
    try {
      raw = JSON.parse(v);
    } catch {
      raw = null;
    }
  }
  const o: Record<string, unknown> = obj(raw);
  const n: number = Number(o.n);
  if (!Number.isFinite(n) || n <= 0) return '0';
  const base: string = typeof o.base === 'string' && /^[0-9a-z]{1,16}$/u.test(o.base) ? o.base : '';
  return base ? `${base}.${Math.floor(n)}` : String(Math.floor(n));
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

/** 同一批里同一类同一个 key 出现几次时只留最后一次（整批 insert ... on conflict 不能在一条语句里改同一行两次），顺序照最后一次出现的位置 */
export function lastOfEach(items: SyncItem[]): SyncItem[] {
  const at = new Map<string, number>();
  items.forEach((it: SyncItem, i: number) => at.set(it.key, i));
  return items.filter((it: SyncItem, i: number) => at.get(it.key) === i);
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
