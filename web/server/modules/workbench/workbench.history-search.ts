/**
 * v105：搜更早的对话（发件 history_search）在网页服务端要多做的几件事，其余照发件箱的老路走（workbench.outbox.ts、workbench.sync.service.ts），
 * 不另建表：
 * - 取件心跳：Covey 每次来 /openapi/sync/inbox 记一下时刻（这个进程里，noteInbox）。页面发搜索时，它和库里的 last_sync（Covey 推数据的时刻，
 *   换了进程也有）都超过 HISTORY_SEARCH_OFFLINE_MS，就当 Covey 不在线：这一单当场记成没搜成（offline），不让页面白等 15 秒（offlineNow）。
 * - 取件只给发出不到 HISTORY_SEARCH_EXPIRE_MS 的（INBOX_FRESH）：Covey 断线一阵再回来，不会补跑早就没人等的搜索；给出去时记下 _picked_at（markPicked）。
 * - 页面问结果时（stopOf、stopRow）：还没取走而过了 15 秒的记成 expired（Covey 那时也不在线就记 offline），取走以后过了 HISTORY_SEARCH_RUN_MS
 *   还没回执的记成 timeout，都带 HistorySearchStopped；搜到了的，网页库里已有的轮次标上 seq、有完整条目的话题标上 on_page（annotate）。
 * - 回执带的 data 先过 historySearchResultOf，形状不对的回执记成 failed（workbench.sync.service.ts ack）。
 */
import { sql } from 'drizzle-orm';
import {
  HISTORY_SEARCH_ARCHIVE,
  HISTORY_SEARCH_EXPIRE_MS,
  HISTORY_SEARCH_HITS_SHOWN,
  HISTORY_SEARCH_LIMIT_MOST,
  HISTORY_SEARCH_OFFLINE_MS,
  HISTORY_SEARCH_RUN_MS,
  HISTORY_SEARCH_STOPS,
  type HistorySearchArchive,
  type HistorySearchGroup,
  type HistorySearchHit,
  type HistorySearchResult,
  type HistorySearchStop,
  type HistorySearchStopped,
} from '@shared/api.interface';
import { SEARCH_TERM_CHARS, SEARCH_TERMS_MOST } from '@shared/search';
import type { Executes } from './workbench.guard';
import { asRows, isObj, obj, str } from './workbench.util';

/** 回执里几样字的上限：标题、命中的字段名、片段（Covey 截到 120 字再加两个“…”）、没搜老轮次的原因、任务编号 */
const TITLE_CHARS = 200;
const WHERE_CHARS = 40;
const SNIPPET_CHARS = 200;
const NOTE_CHARS = 300;
/** 任务编号（同网页库里 Agent 那一轮的 data.job_id）；没有像样编号的老记录 Covey 给空串，照收、不对网页库 */
const JOB_ID_RE = /^\d{1,20}$/u;
const TOPIC_KEY_RE = /^[\w-]{1,128}$/u;

/** 这个进程里 Covey 最近一次来取件的时刻（毫秒，0 是没来过） */
let inboxAt = 0;

/** Covey 来取件了（/openapi/sync/inbox，不管有没有取到） */
export function noteInbox(): void {
  inboxAt = Date.now();
}

/** 提炼支线超过 90 秒页面已超时放弃，Covey 断线重连后不再补跑过期的 branch_distill */
const BRANCH_DISTILL_EXPIRE_S = 90;

/** 取件只给仍在等待窗口里的搜索与支线提炼：过了的没人等了，Covey 回来也不补跑 */
export const INBOX_FRESH = sql` and not ((kind = 'history_search' and _created_at <= now() - make_interval(secs => ${HISTORY_SEARCH_EXPIRE_MS / 1000})) or (kind = 'branch_distill' and _created_at <= now() - make_interval(secs => ${BRANCH_DISTILL_EXPIRE_S})))`;

/**
 * 给出去的发件里有搜索时记下取走的时刻（_picked_at）：页面据此知道 Covey 在搜，过了 HISTORY_SEARCH_RUN_MS 还没回执才算超时。
 * 只记第一次：Covey 重启后再取走同一单，页面已经等了的时间照算
 */
export async function markPicked(db: Executes, rows: ReadonlyArray<{ op_id: string; kind: string }>): Promise<void> {
  const ids: string[] = rows.filter((r) => r.kind === 'history_search').map((r) => r.op_id);
  if (!ids.length) return;
  await db.execute(sql`update outbox set payload = payload || jsonb_build_object('_picked_at', now()), _updated_at = now()
    where kind = 'history_search' and state = 'new' and not (payload ? '_picked_at')
      and op_id in (${sql.join(ids.map((x: string) => sql`${x}`), sql`, `)})`);
}

/** Covey 最近一次露面的时刻（毫秒）：这个进程见过的取件，和库里 last_sync（它推数据时写）里晚的那个；都没有是 null */
async function lastSeenMs(db: Executes): Promise<number | null> {
  const row = asRows<{ at: string | null }>(await db.execute(sql`select value->>'at' as at from sync_state where name = 'last_sync'`))[0];
  const synced: number = row?.at ? Date.parse(row.at) : Number.NaN;
  const seen: number = Math.max(inboxAt, Number.isFinite(synced) ? synced : 0);
  return seen > 0 ? seen : null;
}

/** 多久没见，写成人话 */
function ago(ms: number): string {
  const minutes: number = Math.max(1, Math.round(ms / 60_000));
  if (minutes < 120) return `${minutes} 分钟`;
  const hours: number = Math.round(minutes / 60);
  return hours < 48 ? `${hours} 小时` : `${Math.round(hours / 24)} 天`;
}

/** 没搜成时给人看的一句 */
export function stopWords(stop: HistorySearchStop, lastSeen: number | null, now: number): string {
  if (stop === 'offline') {
    return lastSeen === null
      ? '电脑上的 Covey 还没连上网页，连上以后再搜更早的对话'
      : `电脑上的 Covey 已经 ${ago(now - lastSeen)}没连上网页（机器可能关了或断了网），连上以后再搜更早的对话`;
  }
  if (stop === 'expired') return `Covey ${HISTORY_SEARCH_EXPIRE_MS / 1000} 秒内没接这次搜索（可能正忙，或刚断线），稍后再搜一次`;
  return `Covey 接了这次搜索，${HISTORY_SEARCH_RUN_MS / 1000} 秒还没搜完，稍后再搜一次`;
}

/** 页面发搜索时 Covey 在不在线：在线是 null；不在线回这一单该记的 HistorySearchStopped 和给人看的一句 */
export async function offlineNow(db: Executes): Promise<{ data: HistorySearchStopped; message: string } | null> {
  const now: number = Date.now();
  if (inboxAt && now - inboxAt < HISTORY_SEARCH_OFFLINE_MS) return null;
  const seen: number | null = await lastSeenMs(db);
  if (seen !== null && now - seen < HISTORY_SEARCH_OFFLINE_MS) return null;
  return { data: { stopped: 'offline', last_seen: seen === null ? null : Math.floor(seen / 1000) }, message: stopWords('offline', seen, now) };
}

/** 一单还是 new 的搜索该不该停、为什么：取走了看取走多久（ranMs），没取走看发出多久（ageMs）；不该停是 null */
export function stopOf(ageMs: number | null, ranMs: number | null): 'expired' | 'timeout' | null {
  if (ranMs !== null) return ranMs > HISTORY_SEARCH_RUN_MS ? 'timeout' : null;
  return ageMs !== null && ageMs > HISTORY_SEARCH_EXPIRE_MS ? 'expired' : null;
}

/** 把一单还在 new 的搜索记成没搜成（expired 时 Covey 也不在线就记 offline）；它刚被回执了（不再是 new）就什么都不改，回 null */
export async function stopRow(
  db: Executes,
  opId: string,
  why: 'expired' | 'timeout',
): Promise<{ state: 'failed'; message: string; data: HistorySearchStopped } | null> {
  const now: number = Date.now();
  const seen: number | null = await lastSeenMs(db);
  const stop: HistorySearchStop = why === 'expired' && (seen === null || now - seen >= HISTORY_SEARCH_OFFLINE_MS) ? 'offline' : why;
  const data: HistorySearchStopped = { stopped: stop, last_seen: seen === null ? null : Math.floor(seen / 1000) };
  const message: string = stopWords(stop, seen, now);
  const done = asRows<{ op_id: string }>(await db.execute(sql`update outbox set state = 'failed', message = ${message}, acked_at = now(),
      _updated_at = now(), payload = payload || jsonb_build_object('_data', ${JSON.stringify(data)}::jsonb)
    where op_id = ${opId} and kind = 'history_search' and state = 'new' returning op_id`));
  return done.length ? { state: 'failed', message, data } : null;
}

/** 回执 data 里的一轮；形状不对是 undefined */
function hitOf(v: unknown): HistorySearchHit | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  const jobId: string = str(o.job_id);
  if ((jobId !== '' && !JOB_ID_RE.test(jobId)) || !Number.isInteger(o.turn) || (o.turn as number) < 0) return undefined;
  if (o.role !== 'owner' && o.role !== 'agent') return undefined;
  if (typeof o.where !== 'string' || typeof o.snippet !== 'string' || typeof o.archived !== 'boolean') return undefined;
  if (typeof o.at !== 'number' || !Number.isFinite(o.at) || o.at < 0) return undefined;
  return {
    job_id: jobId,
    turn: o.turn as number,
    role: o.role,
    where: Array.from(o.where).slice(0, WHERE_CHARS).join(''),
    snippet: Array.from(o.snippet).slice(0, SNIPPET_CHARS).join(''),
    at: o.at,
    archived: o.archived,
  };
}

/** 回执 data 里的一个话题；形状不对是 undefined */
function groupOf(v: unknown): HistorySearchGroup | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (!TOPIC_KEY_RE.test(str(o.topic_key)) || (o.kind !== 'topic' && o.kind !== 'lead' && o.kind !== 'butler')) return undefined;
  if (o.number !== null && !(Number.isInteger(o.number) && (o.number as number) > 0)) return undefined;
  if (o.project_key !== null && typeof o.project_key !== 'string') return undefined;
  if (typeof o.title !== 'string' || typeof o.chat !== 'string' || !Number.isInteger(o.count) || (o.count as number) < 1) return undefined;
  if (typeof o.at !== 'number' || !Number.isFinite(o.at) || !Array.isArray(o.hits) || !o.hits.length) return undefined;
  if (o.hits.length > HISTORY_SEARCH_HITS_SHOWN) return undefined;
  const hits: Array<HistorySearchHit | undefined> = o.hits.map(hitOf);
  if (hits.some((h) => h === undefined)) return undefined;
  return {
    topic_key: str(o.topic_key),
    number: o.number as number | null,
    title: Array.from(o.title).slice(0, TITLE_CHARS).join(''),
    kind: o.kind,
    project_key: o.project_key as string | null,
    chat: str(o.chat).slice(0, 64),
    count: o.count as number,
    at: o.at,
    hits: hits as HistorySearchHit[],
  };
}

/** history_search 回执 data（Covey 的 app/web/web_history_search.py search）；形状不对（缺字段、超上限、哪一组哪一轮不对）整份是 undefined */
export function historySearchResultOf(v: unknown): HistorySearchResult | undefined {
  if (!isObj(v)) return undefined;
  const o: Record<string, unknown> = obj(v);
  if (!Array.isArray(o.terms) || o.terms.length > SEARCH_TERMS_MOST) return undefined;
  if (o.terms.some((t: unknown) => typeof t !== 'string' || !t || Array.from(t).length > SEARCH_TERM_CHARS)) return undefined;
  if (!Array.isArray(o.groups) || o.groups.length > HISTORY_SEARCH_LIMIT_MOST) return undefined;
  if (!Number.isInteger(o.total) || (o.total as number) < 0 || typeof o.more !== 'boolean') return undefined;
  if (!(HISTORY_SEARCH_ARCHIVE as readonly unknown[]).includes(o.archive) || typeof o.archive_note !== 'string') return undefined;
  if (!Number.isInteger(o.ms) || (o.ms as number) < 0) return undefined;
  if (o.offset !== undefined && (!Number.isInteger(o.offset) || (o.offset as number) < 0)) return undefined;
  if (o.truncated !== undefined && typeof o.truncated !== 'boolean') return undefined;
  const groups: Array<HistorySearchGroup | undefined> = o.groups.map(groupOf);
  if (groups.some((g) => g === undefined)) return undefined;
  return {
    terms: o.terms as string[],
    groups: groups as HistorySearchGroup[],
    total: o.total as number,
    more: o.more,
    archive: o.archive as HistorySearchArchive,
    archive_note: Array.from(o.archive_note).slice(0, NOTE_CHARS).join(''),
    ms: o.ms as number,
    ...(typeof o.offset === 'number' && o.offset > 0 ? { offset: o.offset } : {}),
    ...(o.truncated === true ? { truncated: true } : {}),
  };
}

/** 库里存的 history_search 的 _data：搜到的结果，或网页服务端记的没搜成；都不是是 undefined */
export function historySearchDataOf(v: unknown): HistorySearchResult | HistorySearchStopped | undefined {
  const o: Record<string, unknown> = obj(v);
  if ((HISTORY_SEARCH_STOPS as readonly unknown[]).includes(o.stopped)) {
    const seen: unknown = o.last_seen;
    return { stopped: o.stopped as HistorySearchStop, last_seen: typeof seen === 'number' && Number.isFinite(seen) ? seen : null };
  }
  return historySearchResultOf(v);
}

/**
 * 搜到的结果对上网页库：Agent 那一轮（同 topic_key、data.job_id）库里有的标上它的 seq，页面拿它去掉和近期结果重复的、点开直接跳过去；
 * topics 表里有的话题标上 on_page（近期快照里有它，没有的点开照更早的话题自动载入）。一次查两条，只按命中的话题（至多 50 个）查
 */
export async function annotate(db: Executes, result: HistorySearchResult): Promise<HistorySearchResult> {
  const keys: string[] = [...new Set(result.groups.map((g) => g.topic_key))];
  if (!keys.length) return result;
  const inKeys = sql.join(keys.map((k: string) => sql`${k}`), sql`, `);
  // 没有任务编号的老记录（job_id 是空串）对不上网页库里的轮次，不拿去查；一条都没有就不查 turns
  const jobs: string[] = [...new Set(result.groups.flatMap((g) => g.hits.map((h) => h.job_id)).filter(Boolean))];
  const turns = jobs.length
    ? asRows<{ topic_key: string; job_id: string; seq: number }>(await db.execute(sql`select topic_key, data->>'job_id' as job_id,
        max(seq)::int as seq from turns
      where topic_key in (${inKeys}) and role = 'agent' and data->>'job_id' in (${sql.join(jobs.map((j: string) => sql`${j}`), sql`, `)})
      group by topic_key, data->>'job_id'`))
    : [];
  const topics = new Set<string>(asRows<{ key: string }>(await db.execute(sql`select key from topics where key in (${inKeys})`)).map((r) => r.key));
  const seqs = new Map<string, number>(turns.map((t): [string, number] => [`${t.topic_key}\n${t.job_id}`, Number(t.seq)]));
  return {
    ...result,
    groups: result.groups.map((g: HistorySearchGroup) => ({
      ...g,
      on_page: topics.has(g.topic_key),
      hits: g.hits.map((h: HistorySearchHit) => {
        const seq: number | undefined = h.job_id ? seqs.get(`${g.topic_key}\n${h.job_id}`) : undefined;
        return seq === undefined ? h : { ...h, seq };
      }),
    })),
  };
}
