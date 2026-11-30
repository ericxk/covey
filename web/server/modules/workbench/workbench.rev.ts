/**
 * K1（T1082）：快照的数据版本 data_rev。页面带 ?rev= 来问“变了没有”，没变服务端只回 unchanged。
 *
 * 版本串是两段：`<计数>-<最近改动的时刻>`。
 * - 计数：sync_state 里 data_rev 一行（{n, base}，见 workbench.util.ts 的 revOf），Covey 推来的东西让快照变了（写进或删掉专项、话题、
 *   轮次、问题、asks）时由 WorkbenchSyncService 加一。删掉的行只能靠它看出来。
 * - 最近改动的时刻：专项、话题、轮次、问题四张表 _updated_at 的最大值和 asks 那一行的 _updated_at（都有索引或只有几行，各是一次索引取末尾）。
 *   数据写进去了、计数却没加上（加一那条语句排队超时、进程在两条语句之间被杀、Covey 重推同一批全被 rev 跳过）时，它也会变，
 *   带 rev 的页面不会一直拿到 unchanged。
 */
import { sql } from 'drizzle-orm';
import { asRows, obj, revOf, str } from './workbench.util';

export interface Executes {
  execute(query: ReturnType<typeof sql>): PromiseLike<unknown>;
}

export interface RevNow {
  rev: string;
  syncedAt: string | null;
}

/** 现在的 data_rev 和 synced_at：一条查询 */
export async function readRev(db: Executes): Promise<RevNow> {
  const row = asRows<{ rev: unknown; synced: unknown; touched: string | Date | null }>(
    await db.execute(sql`select
        (select value from sync_state where name = 'data_rev') as rev,
        (select value from sync_state where name = 'last_sync') as synced,
        greatest(
          (select max(_updated_at) from projects),
          (select max(_updated_at) from topics),
          (select max(_updated_at) from turns),
          (select max(_updated_at) from questions),
          (select _updated_at from sync_state where name = 'asks')) as touched`),
  )[0];
  const touched: number = row?.touched ? new Date(row.touched).getTime() : 0;
  const synced: Record<string, unknown> = obj(typeof row?.synced === 'string' ? safeJson(row.synced) : row?.synced);
  return { rev: `${revOf(row?.rev)}-${Number.isFinite(touched) ? touched.toString(36) : '0'}`, syncedAt: str(synced.at) || null };
}

function safeJson(v: string): unknown {
  try {
    return JSON.parse(v);
  } catch {
    return null;
  }
}
