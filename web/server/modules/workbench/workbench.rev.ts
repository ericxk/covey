/**
 * K1（T1082）：快照的数据版本 data_rev。页面带 ?rev= 来问“变了没有”，没变服务端只回 unchanged。
 *
 * 版本串是两段：`<计数>-<最近改动的毫秒>`，整串在 SQL 里算（REV_SQL），快照的单条查询（workbench.query.service.ts 的 snapshotFor）
 * 和回执随带条目后的 readRev 用同一个表达式，两边的写法永远一样。
 * - 计数：sync_state 里 data_rev 一行（{n, base}），Covey 推来的东西让快照变了（写进或删掉专项、话题、轮次、问题、asks）时由
 *   WorkbenchSyncService 加一，写成 `<base>.<n>`（base 不合规矩时只写 n，没有这一行是 0）。删掉的行只能靠它看出来。
 * - 最近改动的毫秒：专项、话题、轮次、问题四张表 _updated_at 的最大值和 asks 那一行的 _updated_at（都有索引或只有几行，各是一次索引取末尾）。
 *   数据写进去了、计数却没加上（加一那条语句排队超时、进程在两条语句之间被杀、Covey 重推同一批全被 rev 跳过）时，它也会变，
 *   带 rev 的页面不会一直拿到 unchanged。
 * T1082 二期：版本串的第二段从 36 进制改成十进制毫秒（整串都在 SQL 里算）；旧页面手里的旧串对不上，只会多取一次，之后照常命中。
 */
import { sql } from 'drizzle-orm';
import { asRows, obj, str } from './workbench.util';

export interface Executes {
  execute(query: ReturnType<typeof sql>): PromiseLike<unknown>;
}

export interface RevNow {
  rev: string;
  syncedAt: string | null;
}

/** 现在的版本串（一个标量子查询，可以放进别的查询里；整条语句同一个快照，和同一条语句取的数据对得上） */
export const REV_SQL = sql.raw(`(select
    (case when jsonb_typeof(d.v->'n') = 'number' then
      case when (d.v->>'n')::numeric >= 1 then
        (case when coalesce(d.v->>'base', '') ~ '^[0-9a-z]{1,16}$' then (d.v->>'base') || '.' else '' end) || floor((d.v->>'n')::numeric)::bigint::text
      else '0' end
    else '0' end)
    || '-' || coalesce(floor(extract(epoch from greatest(
      (select max(_updated_at) from projects),
      (select max(_updated_at) from topics),
      (select max(_updated_at) from turns),
      (select max(_updated_at) from questions),
      (select _updated_at from sync_state where name = 'asks'))) * 1000)::bigint::text, '0')
  from (select (select value from sync_state where name = 'data_rev') as v) d)`);

/** sync_state 里 last_sync 一行的值 → synced_at（ISO 串）；没有是 null */
export function syncedOf(v: unknown): string | null {
  let raw: unknown = v;
  if (typeof v === 'string') {
    try {
      raw = JSON.parse(v);
    } catch {
      raw = null;
    }
  }
  return str(obj(raw).at) || null;
}

/** 现在的 data_rev 和 synced_at：一条查询 */
export async function readRev(db: Executes): Promise<RevNow> {
  const row = asRows<{ rev: string | null; synced: unknown }>(
    await db.execute(sql`select ${REV_SQL} as rev, (select value from sync_state where name = 'last_sync') as synced`),
  )[0];
  return { rev: str(row?.rev) || '0-0', syncedAt: syncedOf(row?.synced) };
}
