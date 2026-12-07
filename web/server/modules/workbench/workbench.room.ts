/**
 * 大厅（GET /api/room）：管家的对话、各负责人的对话、结论发到私聊的话题轮次合成一条时间线，按时刻分页、按游标增量取；
 * 专项页的负责人对话（?project=，T1144）只取这个专项的那部分。
 */
import { sql } from 'drizzle-orm';
import { ROOM_LIMIT_MAX, type CollabView, type OutboxView, type RoomResponse, type SyncTombstone, type TurnView } from '@shared/api.interface';
import { collabOf } from '@shared/collab';
import type { Executes } from './workbench.guard';
import { OUT_PAYLOAD } from './workbench.outbox';
import { dedupeRunningTurns, tombstonesOf, turnView, type PageOptions, type TurnRow } from './workbench.snapshot';
import { asRows, jsonRows, missingColumn, missingTable, str } from './workbench.util';

/** 大厅与专项负责人响应扩展：补充未过滤真实最大序号 last_seq（及大厅各关键话题 last_seqs）与常规分页下界 floor */
export interface ServerRoomResponse extends RoomResponse {
  last_seq?: number;
  last_seqs?: Record<string, number>;
  /** 常规分页窗口内最早一条轮次的时刻（秒），不受首屏保底并入的在跑或等用户轮次影响 */
  floor?: number;
}

/** 负责人话题集合：兼容 topics.kind = 'lead' 与 projects.lead_topic_key 任一先同步落库 */
const LEAD_TOPIC_KEYS: Frag = sql.raw(
  `(select key from topics where data->>'kind' = 'lead' union select data->>'lead_topic_key' as key from projects where coalesce(data->>'lead_topic_key', '') <> '')`,
);

/** K3：大厅只带 before 不带 limit 时一页多少条 */
const ROOM_PAGE = 40;

/** 大厅每类最多取多少轮：管家、每位负责人、发到私聊的话题结论 */
const ROOM_BUTLER = 160;
const ROOM_LEAD = 60;
const ROOM_RELAYED = 80;
/** 发到私聊的话题结论：relayed_at 是数的行（部分索引 idx_turns_relayed 的条件，查询要写成一样的才用得上它），按它排 */
const RELAYED = sql.raw(`jsonb_typeof(u.data->'relayed_at') = 'number'`);
const RELAYED_AT = sql.raw(`((u.data->>'relayed_at')::double precision)`);
/** K3：一行在大厅时间线上的时刻（秒），同页面 room.ts 的 turnAt：发到私聊的按 relayed_at，你说的按开始，回答按结束（在跑的按开始） */
const ROOM_AT = sql.raw(`coalesce(
    case when jsonb_typeof(u.data->'relayed_at') = 'number' and (u.data->>'relayed_at')::double precision <> 0 then (u.data->>'relayed_at')::double precision end,
    case when u.role = 'owner'
      then coalesce(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end,
        case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end)
      else coalesce(nullif(case when jsonb_typeof(u.data->'ended_at') = 'number' then (u.data->>'ended_at')::double precision end, 0),
        nullif(case when jsonb_typeof(u.data->'started_at') = 'number' then (u.data->>'started_at')::double precision end, 0)) end,
    0)`);
type RoomRow = TurnRow & { topic_key: string; at: string | Date };
type Frag = ReturnType<typeof sql>;

/**
 * 专项页的负责人对话（T1144）：大厅里只和一个专项有关的那部分，服务端就只取这部分来分页。以前页面取大厅最近 40 条再自己筛
 * （cv/room.ts 的 onlyLead），专项安静一阵，最近 40 条里没有它的，对话页就只剩“专项建好了”一行，往上翻一页也多半是别人的。
 * lead 是专项的负责人（没有是空串），topics 是专项里的普通话题（同页面 onlyLead 的 mine）。
 */
interface RoomScope {
  lead: string;
  topics: string[];
}
const keyList = (keys: string[]): Frag => sql.join(keys.map((k: string) => sql`${k}`), sql`, `);
/** col in (keys)；一个 key 都没有时是 false（`in ()` 不合法） */
const inKeys = (col: Frag, keys: string[]): Frag => (keys.length ? sql`${col} in (${keyList(keys)})` : sql`false`);
/** 专项相关的发件、协作认的话题：负责人和专项里的话题 */
const scopeKeys = (s: RoomScope): string[] => (s.lead ? [s.lead, ...s.topics] : s.topics);
/** 多路并行的轨号（0 为主轨，1..N 为并行槽位）与轨内顺序号（主轨按 seq，并行槽位按 track_seq） */
const turnTrack = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track') = 'number' then (${a}.data->>'track')::int end, 0)`;
const turnTrackSeq = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track_seq') = 'number' then (${a}.data->>'track_seq')::int end, 0)`;
const turnPos = (a: string): string =>
  `case when ${turnTrack(a)} > 0 then coalesce(case when jsonb_typeof(${a}.data->'track_seq') = 'number' then (${a}.data->>'track_seq')::int end, ${a}.seq) else ${a}.seq end`;

/**
 * 管家交给这位负责人的那几轮，同页面 buildRoom 的配对：你说的那句跟它后面同一轨里第一条不是你说的（回答），回答的 handed 里有这位负责人。
 * 取回答本身和它前面（同一轨上一条回答之后）你说的那几句；并行槽位（track > 0）按 track_seq 比较，避免同 seq 或 0 号槽穿插导致漏配或错配。
 * 先用 MATERIALIZED CTE 把每行的轨号、轨内序号与位置算一次（只解压一次 data），再用窗口函数按轨算上一条回答位置，避免相关子查询按对反复解压大 data。
 */
function butlerToLeadCte(butler: string, lead: string): Frag {
  const handed: Frag = sql`jsonb_build_array(jsonb_build_object('key', ${lead}::text))`;
  const bTrack: Frag = sql.raw(turnTrack('t'));
  const bTrackSeq: Frag = sql.raw(turnTrackSeq('t'));
  const bPos: Frag = sql.raw(turnPos('t'));
  return sql`with b as materialized (
      select t.key, t.role, t._updated_at, t.data->'handed' as handed,
        ${bTrack} as track, ${bTrackSeq} as track_seq, ${bPos} as pos
      from turns t where t.topic_key = ${butler}
    ),
    ans as materialized (
      select a.key, a.track, a.pos, a._updated_at as at, a.prev
      from (
        select p.key, p.track, p.pos, p._updated_at, p.handed,
          max(p.pos) over (partition by p.track order by p.pos::bigint range between unbounded preceding and 1 preceding) as prev
        from b p where p.role <> 'owner'
      ) a where a.handed @> ${handed}
    )`;
}
/** 保留原有轮次别名 u 和回答更新时间 ans.at，先在轻量物化 CTE 上配对再按主键回表取大列 */
const BUTLER_TO_LEAD_FROM: Frag = sql.raw(
  `b ub join ans on (ub.key = ans.key or (ub.role = 'owner' and ub.track = ans.track and ub.pos < ans.pos and ub.pos > coalesce(ans.prev, -1))) join turns u on u.key = ub.key`,
);
/** 协作：汇总方或协助方是这几位之一 */
function collabIn(keys: string[]): Frag {
  if (!keys.length) return sql`false`;
  return sql`(integrator in (${keyList(keys)}) or exists (select 1 from jsonb_array_elements_text(case when jsonb_typeof(data->'helpers') = 'array'
    then data->'helpers' else '[]'::jsonb end) h(k) where h.k in (${keyList(keys)})))`;
}

/** 专项页的负责人对话取哪些行：保留普通对话、负责人调度行（wake）和转交管家回执行（handover，兼容旧库未带 handover 字段的已落盘回执）；
 * 仍过滤掉“派出了”“做完了”等内部事件行 */
const LEAD_ROW: Frag = sql.raw(
  `(u.role <> 'event' or coalesce(jsonb_typeof(u.data->'wake'), '') = 'object' or coalesce(jsonb_typeof(u.data->'handover'), '') = 'object' or u.body like '↩ %' or u.body like '⏳ %' or u.body like '↪ %' or u.body like '⚠️ %' or u.body like '⚠ %')`,
);

/** 大厅的读：门面类（workbench.query.service.ts）转过来 */
export class RoomReads {
  private readonly db: Executes;
  private noTombstoneTable = false;
  private noVerColumn = false;

  constructor(db: Executes) {
    this.db = db;
  }

  /** 大厅：管家的对话、各负责人的对话、结论发到私聊的话题轮次，一条时间线（前端按时间排）。
   * after 省略 = 各取最近一段；after 是上次的 cursor（行的 _updated_at），只取这之后改过的和在跑的。
   * K3（T1082）：不带 after、带 limit 或 before 时按一条时间线分页（roomPage）：三类合在一起按时刻（同页面 room.ts 的 turnAt）
   * 取最新的 limit 条（只带 before 时 40 条），before（秒）是只取比它早的；响应带 has_more。都不带和以前一样（各类各取一段）。
   * 发到私聊的话题结论只看 relayed_at 是数的行（部分索引 idx_turns_relayed 只收这些，增量取时不再整表扫）。
   * project（T1144）：专项页的负责人对话，只取这个专项的那部分（RoomScope）：管家只取交给这位负责人的那几轮，负责人只取它自己
   * （不带事件行，页面也不画；v68 的负责人调度那一行除外，LEAD_ROW），话题结论只取专项里的话题，发件、协作也只留这几位的；分页和增量都只在这部分里算，没带 limit、before 也按分页取 */
  async room(after: string | null, page: PageOptions = {}, project: string | null = null): Promise<ServerRoomResponse> {
    const since = after && !Number.isNaN(Date.parse(after)) ? new Date(after).toISOString() : null;
    const [butlerRes, scope] = await Promise.all([
      this.db.execute(sql`select key from topics where data->>'kind' = 'butler' order by updated_at desc limit 1`),
      project ? this.roomScope(project) : Promise.resolve(null),
    ]);
    const butler: string | null = asRows<{ key: string }>(butlerRes)[0]?.key ?? null;
    const paged: boolean = !since && (typeof page.limit === 'number' || typeof page.before === 'number' || !!scope);
    if (paged) return this.roomPage(butler, page, scope);
    const fresh = since ? sql`and (u._updated_at > ${since}::timestamptz or u.status = 'running')` : sql``;
    const keys: string[] = scope ? scopeKeys(scope) : [];
    const collabWhere: Frag[] = [...(since ? [sql`_updated_at > ${since}::timestamptz`] : []), ...(scope ? [collabIn(keys)] : [])];
    const delKeys: string[] = scope ? [...(butler ? [butler] : []), ...keys] : [];
    const delWhere: Frag = scope ? sql` and ${inKeys(sql`topic_key`, delKeys)}` : sql``;
    const runQueries = (withVer: boolean): Promise<[unknown, unknown, unknown, unknown, unknown, unknown, unknown]> => {
      const cols = withVer
        ? sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u.ver, u._updated_at as at`
        : sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at`;
      const butlerTurns = (): Promise<unknown> => {
        if (!butler || (scope && !scope.lead)) return Promise.resolve([]);
        const seqOrder: Frag = sql.raw(`u.seq desc, ${turnTrack('u')} desc, ${turnTrackSeq('u')} desc, u.key desc`);
        // 专项：你说的那句没变、它的回答刚交给这位负责人时，你说的那句也要带上（页面靠回答认出它的去向）
        if (scope) {
          return this.db.execute(sql`${butlerToLeadCte(butler, scope.lead)}
            select ${cols} from ${BUTLER_TO_LEAD_FROM}
            ${since ? sql`where (u._updated_at > ${since}::timestamptz or ans.at > ${since}::timestamptz or u.status = 'running')` : sql``}
            order by u.seq desc, ub.track desc, ub.track_seq desc, u.key desc limit ${ROOM_BUTLER}`);
        }
        return this.db.execute(sql`select * from (select ${cols} from turns u where u.topic_key = ${butler} ${fresh} order by ${seqOrder} limit ${ROOM_BUTLER}) x`);
      };
      const filteredEvSql = this.filteredEventsSql(scope, withVer, since);
      return Promise.all([
        butlerTurns(),
        scope
          ? (scope.lead
              ? this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${scope.lead} and ${LEAD_ROW} ${fresh}
                  order by u.seq desc, u.key desc limit ${ROOM_LEAD}`)
              : Promise.resolve([]))
          : this.db.execute(sql`select * from (select ${cols}, row_number() over (partition by u.topic_key order by u.seq desc, u.key desc) as rn
              from turns u where u.topic_key in ${LEAD_TOPIC_KEYS} and u.role <> 'event' ${fresh}) x where x.rn <= ${ROOM_LEAD}`),
        this.db.execute(sql`select ${cols} from turns u
            where ${RELAYED}${scope ? sql` and ${inKeys(sql`u.topic_key`, scope.topics)}` : sql``} ${fresh} order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`),
        this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (payload->>'room' = 'true' or topic_key = ${butler ?? ''})${scope ? sql` and ${inKeys(sql`topic_key`, keys)}` : sql``}
            order by seq desc limit 40`),
        // v31：最近的协作，和轮次一样按 cursor（行的 _updated_at）增量取
        this.db.execute(sql`select key, data, _updated_at as at from collabs${collabWhere.length ? sql` where ${sql.join(collabWhere, sql` and `)}` : sql``}
            order by updated_at desc limit 40`)
          .catch((e: unknown) => { if (missingTable(e)) return []; throw e; }),
        since && !this.noTombstoneTable && withVer
          ? this.db.execute(sql`select entity_type as type, entity_key as key, topic_key, ver, deleted_at as at from sync_tombstones
              where entity_type = 'turn' and deleted_at > ${since}::timestamptz${delWhere}
              order by ver desc, entity_key asc limit 200`)
              .catch((e: unknown) => {
                if (missingTable(e)) {
                  this.noTombstoneTable = true;
                  return [];
                }
                if (missingColumn(e)) {
                  this.noVerColumn = true;
                  return [];
                }
                throw e;
              })
          : Promise.resolve([]),
        filteredEvSql ? this.db.execute(filteredEvSql) : Promise.resolve([]),
      ]);
    };
    let mine: unknown;
    let leads: unknown;
    let relayed: unknown;
    let outRes: unknown;
    let collabRes: unknown;
    let delRes: unknown;
    let filteredRes: unknown;
    const seqPromise = this.readLastSeqs(butler, scope);
    try {
      [mine, leads, relayed, outRes, collabRes, delRes, filteredRes] = await runQueries(!this.noVerColumn);
    } catch (e: unknown) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.noVerColumn = true;
        [mine, leads, relayed, outRes, collabRes, delRes, filteredRes] = await runQueries(false);
      } else {
        throw e;
      }
    }
    const { lastSeq, lastSeqs } = await seqPromise;
    const rows: RoomRow[] = [...asRows<RoomRow>(mine), ...asRows<RoomRow>(leads), ...asRows<RoomRow>(relayed)];
    const { turns, cursor: turnCursor } = this.roomTurns(rows, since);
    let cursor: string | null = turnCursor;
    const collabs: CollabView[] = [];
    for (const r of asRows<{ key: string; data: unknown; at: string | Date }>(collabRes)) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    const delRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(delRes);
    for (const r of delRows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
    }
    const filteredRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(filteredRes);
    for (const r of filteredRows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
    }
    const visibleKeys = new Set<string>(turns.map((t: TurnView) => t.key));
    const deleted: SyncTombstone[] = this.mergeDeleted(tombstonesOf(delRows), tombstonesOf(filteredRows), visibleKeys);
    return {
      butler_key: butler,
      turns,
      outbox: asRows<OutboxView>(outRes),
      cursor,
      ...(collabs.length ? { collabs } : {}),
      ...(deleted.length ? { deleted } : {}),
      ...(lastSeq !== undefined ? { last_seq: lastSeq } : {}),
      ...(Object.keys(lastSeqs).length ? { last_seqs: lastSeqs } : {}),
    };
  }

  /** 查询当前范围内未过滤的真实最大序号，保证遇 member_end 等过滤事件时前端水位依然连续推进 */
  private async readLastSeqs(
    butler: string | null,
    scope: RoomScope | null,
  ): Promise<{ lastSeq?: number; lastSeqs: Record<string, number> }> {
    const turnFilter: Frag = scope
      ? (scope.lead ? sql`topic_key = ${scope.lead}` : sql`false`)
      : sql`(topic_key = ${butler ?? ''} or topic_key in ${LEAD_TOPIC_KEYS})`;
    const topicFilter: Frag = scope
      ? (scope.lead ? sql`key = ${scope.lead}` : sql`false`)
      : sql`(key = ${butler ?? ''} or key in ${LEAD_TOPIC_KEYS})`;
    const [turnRes, topicRes] = await Promise.all([
      this.db.execute(sql`select topic_key, max(seq)::int as max_seq from turns where ${turnFilter} group by topic_key`),
      this.db.execute(sql`select key as topic_key,
          case when jsonb_typeof(data->'last_seq') = 'number' then (data->>'last_seq')::int end as last_seq
        from topics where ${topicFilter}`),
    ]);
    const map: Record<string, number> = {};
    const bump = (tk: string, val: unknown): void => {
      if (!tk) return;
      const n: number = typeof val === 'number' ? val : Number(val);
      if (!Number.isInteger(n) || n < 0) return;
      if (map[tk] === undefined || n > map[tk]) map[tk] = n;
    };
    for (const r of asRows<{ topic_key: string; max_seq: number | string | null }>(turnRes)) bump(str(r.topic_key), r.max_seq);
    for (const r of asRows<{ topic_key: string; last_seq: number | string | null }>(topicRes)) bump(str(r.topic_key), r.last_seq);
    let lastSeq: number | undefined;
    if (scope) {
      if (scope.lead && map[scope.lead] !== undefined) lastSeq = map[scope.lead];
    } else if (butler && map[butler] !== undefined) {
      lastSeq = map[butler];
    } else {
      const vals: number[] = Object.values(map);
      if (vals.length) lastSeq = Math.max(...vals);
    }
    return { ...(lastSeq !== undefined ? { lastSeq } : {}), lastSeqs: map };
  }

  /** 被时间线过滤掉的事件行（如子话题完成回执覆写了旧在跑序号）：用于推进游标并经 deleted 下发清退信号 */
  private filteredEventsSql(scope: RoomScope | null, withVer: boolean, since: string | null): Frag | null {
    const verExpr: Frag = withVer ? sql`u.ver` : sql`0::bigint as ver`;
    const timeWhere: Frag = since
      ? sql` and u._updated_at > ${since}::timestamptz`
      : sql` and u._updated_at > now() - interval '24 hours'`;
    if (scope) {
      if (!scope.lead) return null;
      return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
        where u.topic_key = ${scope.lead} and not coalesce(${LEAD_ROW}, false)${timeWhere}
        order by u._updated_at desc, u.key asc limit 200`;
    }
    return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
      where u.topic_key in ${LEAD_TOPIC_KEYS} and u.role = 'event'${timeWhere}
      order by u._updated_at desc, u.key asc limit 200`;
  }

  /** 合并显式删除墓碑与过滤事件清退信号，跳过本次可见返回键并按 key 保留较大 ver */
  private mergeDeleted(existing: SyncTombstone[], extra: SyncTombstone[], visibleKeys: ReadonlySet<string>): SyncTombstone[] {
    const byKey = new Map<string, SyncTombstone>();
    for (const d of [...existing, ...extra]) {
      if (visibleKeys.has(d.key)) continue;
      const prev: SyncTombstone | undefined = byKey.get(d.key);
      if (!prev || d.ver >= prev.ver) byKey.set(d.key, d);
    }
    return [...byKey.values()];
  }

  /** 大厅的行 → TurnView（带 topic_key），按 key 去重并做单活去重；cursor 是这些行里最晚的 _updated_at（没有行就是 start） */
  private roomTurns(rows: RoomRow[], start: string | null): { turns: TurnView[]; cursor: string | null } {
    let cursor: string | null = start;
    const seen = new Set<string>();
    const turns: (TurnView & { topic_key: string })[] = [];
    for (const r of rows) {
      const at: string = new Date(r.at).toISOString();
      if (!cursor || at > cursor) cursor = at;
      if (seen.has(r.key)) continue;
      seen.add(r.key);
      turns.push({ ...turnView(r), topic_key: r.topic_key });
    }
    return { turns: dedupeRunningTurns(turns), cursor };
  }

  /**
   * K3：大厅按一条时间线分页。先只取 key 和时刻（三类各取 limit+1 条候选，合起来按时刻倒序取 limit+1），再按 key 取这几行的全部列：
   * 不把几百行的正文和执行轨迹读出来再扔掉。第一页（不带 before）保底并入当前在跑或等用户的管家/负责人轮次，同时带最近 40 条发件、40 条协作、
   * 未过滤最大序号 last_seq / last_seqs 与 cursor（这一页与过滤事件里最晚的 _updated_at）；往前翻的页（带 before）只带比 before 早的发件，cursor 是 null。
   * scope（T1144）：专项页的负责人对话，三类都只取这个专项的那部分（见 room），一页 n 条全是它的。
   */
  private async roomPage(butler: string | null, page: PageOptions, scope: RoomScope | null = null): Promise<ServerRoomResponse> {
    const n: number = Math.min(Math.max(Math.floor(page.limit ?? ROOM_PAGE), 1), ROOM_LIMIT_MAX);
    const before: number | null = typeof page.before === 'number' && Number.isFinite(page.before) && page.before >= 0 && page.before < 1e11 ? page.before : null;
    const older = before === null ? sql`` : sql` and ${ROOM_AT} < ${before}`;
    const olderRelayed = before === null ? sql`` : sql` and ${RELAYED_AT} < ${before}`;
    // 三类各自按时刻（不是 seq：一轮回答结束得晚，时刻可能比它后面那一轮还晚）取最新的 n+1 条，合起来的前 n+1 条一定在里面
    const pick = (at: Frag, olderThan: Frag, cap: number): Frag => {
      const parts: Frag[] = [];
      if (!scope) {
        parts.push(sql`(select u.key, ${ROOM_AT} as room_at from turns u where u.topic_key = ${butler ?? ''}${olderThan}${at} order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
        parts.push(sql`(select x.key, x.room_at from (select u.key, ${ROOM_AT} as room_at,
            row_number() over (partition by u.topic_key order by ${ROOM_AT} desc, u.key desc) as rn
          from turns u where u.topic_key in ${LEAD_TOPIC_KEYS} and u.role <> 'event'${olderThan}${at}) x where x.rn <= ${cap})`);
      } else {
        // 管家交给这位负责人的那几轮：你说的那句和回答各按自己的时刻排（往前翻的起点是页面上最早那条的时刻，配对的那句不能比它早还不算进这一页）
        if (butler && scope.lead) {
          parts.push(sql`(${butlerToLeadCte(butler, scope.lead)}
            select u.key, ${ROOM_AT} as room_at from ${BUTLER_TO_LEAD_FROM} where true${olderThan}${at}
            order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        if (scope.lead) {
          parts.push(sql`(select u.key, ${ROOM_AT} as room_at from turns u where u.topic_key = ${scope.lead} and ${LEAD_ROW}${olderThan}${at}
            order by ${ROOM_AT} desc, u.key desc limit ${cap})`);
        }
      }
      const mine: Frag = scope ? sql` and ${inKeys(sql`u.topic_key`, scope.topics)}` : sql``;
      parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u where ${RELAYED}${mine}${olderRelayed}${at} order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
      return sql`select key, room_at from (${sql.join(parts, sql` union all `)}) z order by room_at desc, key desc`;
    };
    const ranked = (rows: { key: string; room_at: number }[]): { key: string; at: number }[] => {
      const seen = new Set<string>();
      const out: { key: string; at: number }[] = [];
      for (const r of rows) {
        if (seen.has(r.key)) continue;
        seen.add(r.key);
        out.push({ key: r.key, at: Number(r.room_at) || 0 });
      }
      return out;
    };
    const cands = ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(pick(sql``, older, n + 1))));
    const hasMore: boolean = cands.length > n;
    let pageCands: { key: string; at: number }[] = cands.slice(0, n);
    if (hasMore) {
      // 页边上同一时刻的几条（时刻按秒，并列常见）要么都在这一页、要么都不在：下一页带 before=<这一页最早的时刻>（严格小于）才不会漏。
      // 整页都是同一时刻时，把这一时刻的全部取齐（最多 ROOM_LIMIT_MAX × 2 条）
      const edge: number = cands[n].at;
      if (cands[n - 1].at === edge) {
        pageCands = cands.slice(0, n).filter((c) => c.at !== edge);
        if (!pageCands.length) {
          const same = sql` and ${ROOM_AT} = ${edge}`;
          pageCands = ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(pick(same, older, ROOM_LIMIT_MAX * 2))));
        }
      }
    }
    const take: string[] = pageCands.map((c) => c.key);
    let pageFloor: number | undefined;
    for (const c of pageCands) {
      if (c.at > 0 && (pageFloor === undefined || c.at < pageFloor)) pageFloor = c.at;
    }
    // 首屏（不带 before）保底并入当前仍在跑或等用户的管家/负责人轮次，避免较早开工的负责人被大厅新消息挤出首屏
    if (before === null) {
      const liveRes = scope
        ? (scope.lead
            ? await this.db.execute(sql`select u.key from turns u
                where u.topic_key = ${scope.lead} and u.role <> 'event' and u.status in ('running', 'waiting')
                order by u.seq desc, u.key desc limit 20`)
            : [])
        : await this.db.execute(sql`select u.key from turns u
            where (u.topic_key = ${butler ?? ''} or u.topic_key in ${LEAD_TOPIC_KEYS})
              and u.role <> 'event' and u.status in ('running', 'waiting')
            order by u.seq desc, u.key desc limit 40`);
      const takeSet = new Set<string>(take);
      for (const r of asRows<{ key: string }>(liveRes)) {
        const k: string = str(r.key);
        if (k && !takeSet.has(k)) {
          takeSet.add(k);
          take.push(k);
        }
      }
    }
    const outOlder = before === null ? sql`` : sql` and _created_at < to_timestamp(${before})`;
    const keys: string[] = scope ? scopeKeys(scope) : [];
    const delKeys: string[] = scope ? [...(butler ? [butler] : []), ...keys] : [];
    const delWhere: Frag = scope ? sql` and ${inKeys(sql`topic_key`, delKeys)}` : sql``;
    const fetchPage = (withVer: boolean): Promise<[unknown, unknown, unknown, unknown, unknown]> => {
      const cols = withVer
        ? sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u.ver, u._updated_at as at`
        : sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at`;
      const filteredEvSql = before === null ? this.filteredEventsSql(scope, withVer, null) : null;
      return Promise.all([
        take.length ? this.db.execute(sql`select ${cols} from turns u where u.key in (${keyList(take)})`) : Promise.resolve([]),
        this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (payload->>'room' = 'true' or topic_key = ${butler ?? ''})${scope ? sql` and ${inKeys(sql`topic_key`, keys)}` : sql``}${outOlder}
            order by seq desc limit ${before === null ? 40 : n}`),
        before === null
          ? this.db.execute(sql`select key, data, _updated_at as at from collabs${scope ? sql` where ${collabIn(keys)}` : sql``} order by updated_at desc limit 40`)
              .catch((e: unknown) => { if (missingTable(e)) return []; throw e; })
          : Promise.resolve([]),
        before === null && !this.noTombstoneTable && withVer
          ? this.db.execute(sql`select entity_type as type, entity_key as key, topic_key, ver, deleted_at as at from sync_tombstones
              where entity_type = 'turn' and deleted_at > now() - interval '24 hours'${delWhere}
              order by ver desc, entity_key asc limit 200`)
              .catch((e: unknown) => {
                if (missingTable(e)) {
                  this.noTombstoneTable = true;
                  return [];
                }
                if (missingColumn(e)) {
                  this.noVerColumn = true;
                  return [];
                }
                throw e;
              })
          : Promise.resolve([]),
        filteredEvSql ? this.db.execute(filteredEvSql) : Promise.resolve([]),
      ]);
    };
    const seqPromise = before === null ? this.readLastSeqs(butler, scope) : Promise.resolve({ lastSeq: undefined, lastSeqs: {} as Record<string, number> });
    let rowRes: unknown;
    let outRes: unknown;
    let collabRes: unknown;
    let delRes: unknown;
    let filteredRes: unknown;
    try {
      [rowRes, outRes, collabRes, delRes, filteredRes] = await fetchPage(!this.noVerColumn);
    } catch (e: unknown) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.noVerColumn = true;
        [rowRes, outRes, collabRes, delRes, filteredRes] = await fetchPage(false);
      } else {
        throw e;
      }
    }
    const { lastSeq, lastSeqs } = await seqPromise;
    const order = new Map<string, number>(take.map((k: string, i: number) => [k, i]));
    const rows: RoomRow[] = asRows<RoomRow>(rowRes).sort((a: RoomRow, b: RoomRow) => (order.get(a.key) ?? 0) - (order.get(b.key) ?? 0));
    const { turns, cursor: turnCursor } = this.roomTurns(rows, null);
    let cursor: string | null = before === null ? turnCursor : null;
    const collabs: CollabView[] = [];
    for (const r of asRows<{ key: string; data: unknown; at: string | Date }>(collabRes)) {
      const at: string = new Date(r.at).toISOString();
      if (before === null && (!cursor || at > cursor)) cursor = at;
      const c: CollabView | null = collabOf(r.key, r.data);
      if (c) collabs.push(c);
    }
    let deleted: SyncTombstone[] = [];
    if (before === null) {
      const delRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(delRes);
      const filteredRows = asRows<{ type: string; key: string; topic_key: string | null; ver: number | string; at: string | Date }>(filteredRes);
      for (const r of [...delRows, ...filteredRows]) {
        const at: string = new Date(r.at).toISOString();
        if (!cursor || at > cursor) cursor = at;
      }
      const visibleKeys = new Set<string>(turns.map((t: TurnView) => t.key));
      deleted = this.mergeDeleted(tombstonesOf(delRows), tombstonesOf(filteredRows), visibleKeys);
    }
    return {
      butler_key: butler,
      turns,
      outbox: asRows<OutboxView>(outRes),
      cursor,
      ...(collabs.length ? { collabs } : {}),
      ...(deleted.length ? { deleted } : {}),
      ...(before === null && lastSeq !== undefined ? { last_seq: lastSeq } : {}),
      ...(before === null && Object.keys(lastSeqs).length ? { last_seqs: lastSeqs } : {}),
      ...(pageFloor !== undefined ? { floor: pageFloor } : {}),
      has_more: hasMore,
    };
  }

  /** T1144：专项页负责人对话的范围：负责人（专项条目的 lead_topic_key）和专项里的普通话题。没有这个专项时两样都空，页面只画快照合成的那几行 */
  private async roomScope(project: string): Promise<RoomScope> {
    const row = asRows<{ lead: string | null; topics: unknown }>(await this.db.execute(sql`select
        (select p.data->>'lead_topic_key' from projects p where p.key = ${project} limit 1) as lead,
        (select json_agg(t.key) from topics t where t.project_key = ${project}
          and coalesce(t.data->>'kind', '') not in ('butler', 'lead')) as topics`))[0];
    return {
      lead: str(row?.lead),
      topics: jsonRows<unknown>(row?.topics).filter((k: unknown): k is string => typeof k === 'string' && k !== ''),
    };
  }
}
