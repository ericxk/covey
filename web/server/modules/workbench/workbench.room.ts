/**
 * 房间时间线查询（GET /api/room，数据约定 v83）：
 * 按 scope 拆为三路独立口径并彻底删除旧 butlerToLeadCte：
 * - scope=butler：纯管家自身 + 独立话题回显（feed_scopes ? 'butler'），绝不查负责人与专项子话题；
 * - scope=lead&project=P：负责人自身（LEAD_ROW，含负责人自己的 via='butler' 经管家转交原话）+ 本专项子话题回显；
 * - scope=activity：全部动态单路查 feed_scopes ? 'activity'（支持 role 过滤与 unread_only 原房已读扣除），
 *   过渡期对无 feed_scopes 的旧行保留兼容兜底（# compat(v83)）。
 */
import { sql } from 'drizzle-orm';
import {
  ROOM_LIMIT_MAX,
  type CollabView,
  type OutboxView,
  type RoomReadMark,
  type RoomResponse,
  type RoomRoleFilter,
  type RoomScopeKind,
  type SyncTombstone,
  type TurnView,
} from '@shared/api.interface';
import { collabOf } from '@shared/collab';
import type { Executes } from './workbench.guard';
import { OUT_PAYLOAD } from './workbench.outbox';
import {
  EFF_ROOM_AT,
  INDEPENDENT_TOPIC_KEYS_SQL,
  LEAD_TOPIC_KEYS_SQL,
  RELAYED_SQL,
  RoomReadStore,
  effectiveHomeRoomSql,
} from './workbench.room-read';
import { dedupeRunningTurns, tombstonesOf, turnView, type PageOptions, type TurnRow } from './workbench.snapshot';
import { asRows, jsonRows, missingColumn, missingTable, str } from './workbench.util';

/** 大厅与分房响应扩展：补充未过滤真实最大序号 last_seq（及多话题 last_seqs）与常规分页下界 floor */
export interface ServerRoomResponse extends RoomResponse {
  last_seq?: number;
  last_seqs?: Record<string, number>;
  /** 常规分页窗口内最早一条轮次的时刻（秒），不受首屏保底并入的在跑或等用户轮次影响 */
  floor?: number;
}

export interface RoomQueryOptions {
  scope?: RoomScopeKind;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

/** 分页默认条数 */
const ROOM_PAGE = 40;
/** 增量或非分页初读各路条数上限 */
const ROOM_BUTLER = 160;
const ROOM_LEAD = 60;
const ROOM_RELAYED = 80;
const ROOM_ACTIVITY = 160;

/** 发到私聊的话题结论：relayed_at 是数的行（部分索引 idx_turns_relayed 的条件，查询要写成一样的才用得上它） */
const RELAYED = sql.raw(`jsonb_typeof(u.data->'relayed_at') = 'number'`);
const RELAYED_AT = sql.raw(`((u.data->>'relayed_at')::double precision)`);
/** v83 新行：feed_scopes 是数组且 room_at 是数（匹配部分索引 idx_turns_feed_scopes 与 idx_turns_room_at） */
const HAS_FEED_SCOPES = sql.raw(`jsonb_typeof(u.data->'feed_scopes') = 'array'`);
const LEGACY_NO_FEED_SCOPES = sql.raw(`u.data->'feed_scopes' is null`);
const HAS_ROOM_AT = sql.raw(`jsonb_typeof(u.data->'room_at') = 'number'`);
const DIRECT_ROOM_AT = sql.raw(`((u.data->>'room_at')::double precision)`);

type RoomRow = TurnRow & { topic_key: string; at: string | Date };
type Frag = ReturnType<typeof sql>;

interface LeadScope {
  project: string;
  lead: string;
  topics: string[];
}

const keyList = (keys: string[]): Frag => sql.join(keys.map((k: string) => sql`${k}`), sql`, `);
/** col in (keys)；一个 key 都没有时是 false（`in ()` 不合法） */
const inKeys = (col: Frag, keys: string[]): Frag => (keys.length ? sql`${col} in (${keyList(keys)})` : sql`false`);
const leadScopeKeys = (s: LeadScope): string[] => (s.lead ? [s.lead, ...s.topics] : s.topics);

/** 多路并行的轨号（0 为主轨，1..N 为并行槽位）与轨内顺序号 */
const turnTrack = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track') = 'number' then (${a}.data->>'track')::int end, 0)`;
const turnTrackSeq = (a: string): string =>
  `coalesce(case when jsonb_typeof(${a}.data->'track_seq') = 'number' then (${a}.data->>'track_seq')::int end, 0)`;

/** 协作的协助方（data.helpers，不是数组时当空） */
const HELPER_KEYS: Frag = sql`jsonb_array_elements_text(case when jsonb_typeof(data->'helpers') = 'array' then data->'helpers' else '[]'::jsonb end) h(k)`;

/** 协作：汇总方或协助方是这几位之一 */
function collabIn(keys: string[]): Frag {
  if (!keys.length) return sql`false`;
  return sql`(integrator in (${keyList(keys)}) or exists (select 1 from ${HELPER_KEYS} where h.k in (${keyList(keys)})))`;
}

/**
 * 某个房间取哪些协作：负责人房是负责人和专项子话题参与的；纯管家房是管家参与的，再加上汇总方、协助方全是管家或直管独立话题的
 * （纯管家页 @ 几个独立话题直接发起的协作，各方的回话本来就在这一页，协作卡和“回复这次协作”要跟着出来）；全部动态不筛
 */
function collabsOfRoom(scopeKind: RoomScopeKind, keys: string[], butler: string | null): Frag | null {
  if (scopeKind === 'lead') return collabIn(keys);
  if (scopeKind !== 'butler') return null;
  const own: string = butler ?? '';
  return sql`(${collabIn(keys)} or (integrator in ${INDEPENDENT_TOPIC_KEYS_SQL}
    and not exists (select 1 from ${HELPER_KEYS} where h.k <> ${own} and h.k not in ${INDEPENDENT_TOPIC_KEYS_SQL})))`;
}

/** 专项页的负责人对话取哪些行：保留普通对话、负责人调度行（wake）和转交管家回执行（handover，兼容旧库未带 handover 字段的已落盘回执）；
 * 仍过滤掉“派出了”“做完了”等内部事件行 */
const LEAD_ROW: Frag = sql.raw(
  `(u.role <> 'event' or coalesce(jsonb_typeof(u.data->'wake'), '') = 'object' or coalesce(jsonb_typeof(u.data->'handover'), '') = 'object' or u.body like '↩ %' or u.body like '⏳ %' or u.body like '↪ %' or u.body like '⚠️ %' or u.body like '⚠ %')`,
);

/** 解析房间 scope，兼容未传 scope 的旧客户端（# compat(v83)） */
function resolveScopeKind(project: string | null, opts: RoomQueryOptions): RoomScopeKind {
  if (opts.scope === 'butler' || opts.scope === 'lead' || opts.scope === 'activity') return opts.scope;
  // # compat(v83): 未传 scope 且带 project → lead；未传 scope 且无 project → activity
  return project ? 'lead' : 'activity';
}

/** 按全部动态的 role 过滤 v83 行的 home_room */
function activityRoleFilter(role: RoomRoleFilter): Frag {
  if (role === 'butler') return sql` and u.data->>'home_room' = 'butler'`;
  if (role === 'lead') return sql` and u.data->>'home_room' like 'lead:%'`;
  if (role === 'topic') return sql` and u.data->>'home_room' like 'topic:%'`;
  return sql``;
}

/** 房间的读：门面类（workbench.query.service.ts）转过来 */
export class RoomReads {
  private readonly db: Executes;
  private readonly readStore: RoomReadStore;
  private noTombstoneTable = false;
  private noVerColumn = false;

  constructor(db: Executes, readStore?: RoomReadStore) {
    this.db = db;
    this.readStore = readStore ?? new RoomReadStore(db);
  }

  async room(
    after: string | null,
    page: PageOptions = {},
    project: string | null = null,
    opts: RoomQueryOptions = {},
  ): Promise<ServerRoomResponse> {
    const scopeKind: RoomScopeKind = resolveScopeKind(project, opts);
    const roleFilter: RoomRoleFilter = opts.role ?? 'all';
    const unreadOnly: boolean = opts.unreadOnly === true;
    const since = after && !Number.isNaN(Date.parse(after)) ? new Date(after).toISOString() : null;
    const roomKey: string = scopeKind === 'lead' && project ? `lead:${project}` : scopeKind;

    const [butlerRes, leadScope, roomRead] = await Promise.all([
      this.db.execute(sql`select key from topics where data->>'kind' = 'butler' order by updated_at desc limit 1`),
      scopeKind === 'lead' && project ? this.leadScope(project) : Promise.resolve(null),
      this.readStore.readOne(roomKey),
    ]);
    const butler: string | null = asRows<{ key: string }>(butlerRes)[0]?.key ?? null;
    const paged: boolean = !since && (
      typeof page.limit === 'number'
      || typeof page.before === 'number'
      || scopeKind === 'lead'
      || scopeKind === 'butler'
      || roleFilter !== 'all'
      || unreadOnly
    );
    if (paged) {
      return this.roomPage(scopeKind, butler, page, leadScope, roleFilter, unreadOnly, roomRead);
    }
    return this.roomDelta(scopeKind, butler, since, leadScope, roleFilter, unreadOnly, roomRead);
  }

  /** 增量拉取（带 after）或全部动态无分页初读（兼容旧调用方） */
  private async roomDelta(
    scopeKind: RoomScopeKind,
    butler: string | null,
    since: string | null,
    leadScope: LeadScope | null,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
    roomRead: RoomReadMark | undefined,
  ): Promise<ServerRoomResponse> {
    const fresh = since ? sql`and (u._updated_at > ${since}::timestamptz or u.status = 'running')` : sql``;
    const keys: string[] = scopeKind === 'lead' && leadScope
      ? leadScopeKeys(leadScope)
      : scopeKind === 'butler' && butler
        ? [butler]
        : [];
    const collabScope: Frag | null = collabsOfRoom(scopeKind, keys, butler);
    const collabWhere: Frag[] = [
      ...(since ? [sql`_updated_at > ${since}::timestamptz`] : []),
      ...(collabScope ? [collabScope] : []),
    ];
    const delWhere: Frag = scopeKind === 'lead' || scopeKind === 'butler'
      ? sql` and ${inKeys(sql`topic_key`, keys)}`
      : sql``;
    const outboxSql = this.outboxWhereSql(scopeKind, butler, leadScope);
    const activityUnreadAt: number = roomRead?.at ?? 0;

    const runQueries = (withVer: boolean): Promise<[unknown, unknown, unknown, unknown, unknown, unknown]> => {
      const cols = withVer
        ? sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u.ver, u._updated_at as at`
        : sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at`;
      const filteredEvSql = this.filteredEventsSql(scopeKind, leadScope, withVer, since);
      return Promise.all([
        this.deltaTurnsQuery(scopeKind, butler, leadScope, roleFilter, unreadOnly, activityUnreadAt, cols, fresh),
        this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (${outboxSql})
            order by seq desc limit 40`),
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
        this.readLastSeqs(scopeKind, butler, leadScope),
      ]);
    };

    let turnRes: unknown;
    let outRes: unknown;
    let collabRes: unknown;
    let delRes: unknown;
    let filteredRes: unknown;
    let seqRes: unknown;
    try {
      [turnRes, outRes, collabRes, delRes, filteredRes, seqRes] = await runQueries(!this.noVerColumn);
    } catch (e: unknown) {
      if (!this.noVerColumn && missingColumn(e)) {
        this.noVerColumn = true;
        [turnRes, outRes, collabRes, delRes, filteredRes, seqRes] = await runQueries(false);
      } else {
        throw e;
      }
    }
    const { lastSeq, lastSeqs } = seqRes as { lastSeq?: number; lastSeqs: Record<string, number> };
    const rows: RoomRow[] = asRows<RoomRow>(turnRes);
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
      room_read: roomRead ?? null,
    };
  }

  private async deltaTurnsQuery(
    scopeKind: RoomScopeKind,
    butler: string | null,
    leadScope: LeadScope | null,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
    activityReadAt: number,
    cols: Frag,
    fresh: Frag,
  ): Promise<RoomRow[]> {
    const parts: Promise<unknown>[] = [];
    if (scopeKind === 'butler') {
      const seqOrder: Frag = sql.raw(`u.seq desc, ${turnTrack('u')} desc, ${turnTrackSeq('u')} desc, u.key desc`);
      if (butler) {
        parts.push(this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${butler} ${fresh}
            order by ${seqOrder} limit ${ROOM_BUTLER}`));
      }
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'butler' and u.topic_key <> ${butler ?? ''} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      // # compat(v83): 老无 feed_scopes 的独立话题回带轮次兜底
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and u.topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL} ${fresh}
          order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
    } else if (scopeKind === 'lead') {
      if (!leadScope) return [];
      const leadScopeKey = `lead:${leadScope.project}`;
      if (leadScope.lead) {
        parts.push(this.db.execute(sql`select ${cols} from turns u where u.topic_key = ${leadScope.lead} and ${LEAD_ROW} ${fresh}
            order by u.seq desc, u.key desc limit ${ROOM_LEAD}`));
      }
      parts.push(this.db.execute(sql`select ${cols} from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? ${leadScopeKey} and u.topic_key <> ${leadScope.lead} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      // # compat(v83): 老无 feed_scopes 的本专项子话题回带兜底
      if (leadScope.topics.length) {
        parts.push(this.db.execute(sql`select ${cols} from turns u
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and ${inKeys(sql`u.topic_key`, leadScope.topics)} ${fresh}
            order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      }
    } else {
      const roleSql = activityRoleFilter(roleFilter);
      const unreadGuard = this.activityUnreadWhere(unreadOnly, activityReadAt, butler);
      parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity'${roleSql}${unreadGuard.where} ${fresh}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_ACTIVITY}`));
      // # compat(v83): 过渡期对无 feed_scopes 的老行保留兜底支路
      if (roleFilter === 'all' || roleFilter === 'butler') {
        if (butler) {
          parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
              where ${LEGACY_NO_FEED_SCOPES} and u.topic_key = ${butler}${unreadGuard.where} ${fresh}
              order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_BUTLER}`));
        }
      }
      if (roleFilter === 'all' || roleFilter === 'lead') {
        parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role <> 'event'${unreadGuard.where} ${fresh}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${ROOM_LEAD}`));
      }
      if (roleFilter === 'all' || roleFilter === 'topic') {
        parts.push(this.db.execute(sql`select ${cols} from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED}${unreadGuard.where} ${fresh}
            order by ${RELAYED_AT} desc, u.key desc limit ${ROOM_RELAYED}`));
      }
    }
    const results = await Promise.all(parts);
    return results.flatMap((res) => asRows<RoomRow>(res));
  }

  /** 按 scope 过滤 outbox 待发消息 */
  private outboxWhereSql(scopeKind: RoomScopeKind, butler: string | null, leadScope: LeadScope | null): Frag {
    if (scopeKind === 'butler') {
      return sql`payload->>'target_room' = 'butler'
        or (payload->>'target_room' is null and topic_key = ${butler ?? ''})
        or (payload->>'room' = 'true' and coalesce(payload->>'from_activity', '') <> 'true' and topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL})`;
    }
    if (scopeKind === 'lead' && leadScope) {
      const target = `lead:${leadScope.project}`;
      const keys = leadScopeKeys(leadScope);
      return sql`payload->>'target_room' = ${target} or (payload->>'target_room' is null and ${inKeys(sql`topic_key`, keys)})`;
    }
    return sql`payload->>'from_activity' = 'true' or payload->>'room' = 'true'`;
  }

  /** 全部动态 unread_only=1 过滤（排除 owner/event、弱于 activity 水位及原房已读条目） */
  private activityUnreadWhere(unreadOnly: boolean, activityReadAt: number, butler: string | null): { join: Frag; where: Frag } {
    if (!unreadOnly) return { join: sql``, where: sql`` };
    if (this.readStore.missing) {
      return {
        join: sql``,
        where: sql` and u.role not in ('owner', 'event') and ${EFF_ROOM_AT} > ${activityReadAt}`,
      };
    }
    const homeExpr: Frag = effectiveHomeRoomSql(butler);
    return {
      join: sql` left join topics t on t.key = u.topic_key left join room_read_state hr on hr.room_key = (${homeExpr})`,
      where: sql` and u.role not in ('owner', 'event') and ${EFF_ROOM_AT} > ${activityReadAt} and ${EFF_ROOM_AT} > coalesce(hr.read_at, 0)`,
    };
  }

  /** 查询当前范围内未过滤的真实最大序号，保证遇过滤事件时前端水位依然连续推进 */
  private async readLastSeqs(
    scopeKind: RoomScopeKind,
    butler: string | null,
    leadScope: LeadScope | null,
  ): Promise<{ lastSeq?: number; lastSeqs: Record<string, number> }> {
    let turnFilter: Frag;
    let topicFilter: Frag;
    if (scopeKind === 'butler') {
      turnFilter = butler ? sql`topic_key = ${butler}` : sql`false`;
      topicFilter = butler ? sql`key = ${butler}` : sql`false`;
    } else if (scopeKind === 'lead') {
      turnFilter = leadScope?.lead ? sql`topic_key = ${leadScope.lead}` : sql`false`;
      topicFilter = leadScope?.lead ? sql`key = ${leadScope.lead}` : sql`false`;
    } else {
      turnFilter = sql`(topic_key = ${butler ?? ''} or topic_key in ${LEAD_TOPIC_KEYS_SQL})`;
      topicFilter = sql`(key = ${butler ?? ''} or key in ${LEAD_TOPIC_KEYS_SQL})`;
    }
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
    if (scopeKind === 'lead') {
      if (leadScope?.lead && map[leadScope.lead] !== undefined) lastSeq = map[leadScope.lead];
    } else if (butler && map[butler] !== undefined) {
      lastSeq = map[butler];
    } else {
      const vals: number[] = Object.values(map);
      if (vals.length) lastSeq = Math.max(...vals);
    }
    return { ...(lastSeq !== undefined ? { lastSeq } : {}), lastSeqs: map };
  }

  /** 被时间线过滤掉的事件行：用于推进游标并经 deleted 下发清退信号 */
  private filteredEventsSql(scopeKind: RoomScopeKind, leadScope: LeadScope | null, withVer: boolean, since: string | null): Frag | null {
    if (scopeKind === 'butler') return null;
    const verExpr: Frag = withVer ? sql`u.ver` : sql`0::bigint as ver`;
    const timeWhere: Frag = since
      ? sql` and u._updated_at > ${since}::timestamptz`
      : sql` and u._updated_at > now() - interval '24 hours'`;
    if (scopeKind === 'lead') {
      if (!leadScope?.lead) return null;
      return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
        where u.topic_key = ${leadScope.lead} and not coalesce(${LEAD_ROW}, false)${timeWhere}
        order by u._updated_at desc, u.key asc limit 200`;
    }
    return sql`select 'turn'::text as type, u.key, u.topic_key, ${verExpr}, u._updated_at as at from turns u
      where u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role = 'event'${timeWhere}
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

  /** 行 → TurnView（带 topic_key），按 key 去重并做单活去重；cursor 是这些行里最晚的 _updated_at */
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

  /** 分房统一按时间线分页：先取候选 key 和 room_at，再按主键一次回表取完整正文 */
  private async roomPage(
    scopeKind: RoomScopeKind,
    butler: string | null,
    page: PageOptions,
    leadScope: LeadScope | null,
    roleFilter: RoomRoleFilter,
    unreadOnly: boolean,
    roomRead: RoomReadMark | undefined,
  ): Promise<ServerRoomResponse> {
    const n: number = Math.min(Math.max(Math.floor(page.limit ?? ROOM_PAGE), 1), ROOM_LIMIT_MAX);
    const before: number | null = typeof page.before === 'number' && Number.isFinite(page.before) && page.before >= 0 && page.before < 1e11 ? page.before : null;
    const older = before === null ? sql`` : sql` and ${EFF_ROOM_AT} < ${before}`;
    const olderDirect = before === null ? sql`` : sql` and ${DIRECT_ROOM_AT} < ${before}`;
    const olderRelayed = before === null ? sql`` : sql` and ${RELAYED_AT} < ${before}`;
    const activityReadAt: number = roomRead?.at ?? 0;

    const pick = (atFilter: Frag, directAtFilter: Frag, cap: number): Frag | null => {
      const parts: Frag[] = [];
      if (scopeKind === 'butler') {
        if (butler) {
          parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u
            where u.topic_key = ${butler}${older}${atFilter}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'butler' and u.topic_key <> ${butler ?? ''}${older}${atFilter}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        // # compat(v83): 老无 feed_scopes 的独立私聊话题回带兜底
        parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u
          where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and u.topic_key in ${INDEPENDENT_TOPIC_KEYS_SQL}${olderRelayed}${atFilter}
          order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
      } else if (scopeKind === 'lead') {
        if (!leadScope) return null;
        const leadScopeKey = `lead:${leadScope.project}`;
        if (leadScope.lead) {
          parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u
            where u.topic_key = ${leadScope.lead} and ${LEAD_ROW}${older}${atFilter}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? ${leadScopeKey} and u.topic_key <> ${leadScope.lead}${older}${atFilter}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        // # compat(v83): 老无 feed_scopes 的本专项子话题回带兜底
        if (leadScope.topics.length) {
          parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED} and ${inKeys(sql`u.topic_key`, leadScope.topics)}${olderRelayed}${atFilter}
            order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
        }
      } else {
        const roleSql = activityRoleFilter(roleFilter);
        const unreadGuard = this.activityUnreadWhere(unreadOnly, activityReadAt, butler);
        // 主路命中 idx_turns_feed_scopes + idx_turns_room_at
        parts.push(sql`(select u.key, ${DIRECT_ROOM_AT} as room_at from turns u${unreadGuard.join}
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and ${HAS_ROOM_AT}${roleSql}${unreadGuard.where}${olderDirect}${directAtFilter}
          order by ${DIRECT_ROOM_AT} desc, u.key desc limit ${cap})`);
        // # compat(v83): 过渡期兼容缺 room_at 的 feed_scopes 行与旧无 feed_scopes 行
        parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u${unreadGuard.join}
          where ${HAS_FEED_SCOPES} and u.data->'feed_scopes' ? 'activity' and not coalesce(${HAS_ROOM_AT}, false)${roleSql}${unreadGuard.where}${older}${atFilter}
          order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        if (roleFilter === 'all' || roleFilter === 'butler') {
          if (butler) {
            parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u${unreadGuard.join}
              where ${LEGACY_NO_FEED_SCOPES} and u.topic_key = ${butler}${unreadGuard.where}${older}${atFilter}
              order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
          }
        }
        if (roleFilter === 'all' || roleFilter === 'lead') {
          parts.push(sql`(select u.key, ${EFF_ROOM_AT} as room_at from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and u.topic_key in ${LEAD_TOPIC_KEYS_SQL} and u.role <> 'event'${unreadGuard.where}${older}${atFilter}
            order by ${EFF_ROOM_AT} desc, u.key desc limit ${cap})`);
        }
        if (roleFilter === 'all' || roleFilter === 'topic') {
          parts.push(sql`(select u.key, ${RELAYED_AT} as room_at from turns u${unreadGuard.join}
            where ${LEGACY_NO_FEED_SCOPES} and ${RELAYED}${unreadGuard.where}${olderRelayed}${atFilter}
            order by ${RELAYED_AT} desc, u.key desc limit ${cap})`);
        }
      }
      if (!parts.length) return null;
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

    const firstQuery = pick(sql``, sql``, n + 1);
    const cands = firstQuery ? ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(firstQuery))) : [];
    const hasMore: boolean = cands.length > n;
    let pageCands: { key: string; at: number }[] = cands.slice(0, n);
    if (hasMore) {
      const edge: number = cands[n].at;
      if (cands[n - 1].at === edge) {
        pageCands = cands.slice(0, n).filter((c) => c.at !== edge);
        if (!pageCands.length) {
          const same = sql` and ${EFF_ROOM_AT} = ${edge}`;
          const sameDirect = sql` and ${DIRECT_ROOM_AT} = ${edge}`;
          const tieQuery = pick(same, sameDirect, ROOM_LIMIT_MAX * 2);
          if (tieQuery) {
            pageCands = ranked(asRows<{ key: string; room_at: number }>(await this.db.execute(tieQuery)));
          }
        }
      }
    }
    const take: string[] = pageCands.map((c) => c.key);
    let pageFloor: number | undefined;
    for (const c of pageCands) {
      if (c.at > 0 && (pageFloor === undefined || c.at < pageFloor)) pageFloor = c.at;
    }

    // 首屏（不带 before 且非 unreadOnly）保底并入当前仍在跑或等用户的对应角色轮次
    if (before === null && !unreadOnly) {
      let liveRes: unknown = [];
      if (scopeKind === 'butler' && butler) {
        liveRes = await this.db.execute(sql`select u.key from turns u
          where u.topic_key = ${butler} and u.role <> 'event' and u.status in ('running', 'waiting')
          order by u.seq desc, u.key desc limit 20`);
      } else if (scopeKind === 'lead' && leadScope?.lead) {
        liveRes = await this.db.execute(sql`select u.key from turns u
          where u.topic_key = ${leadScope.lead} and u.role <> 'event' and u.status in ('running', 'waiting')
          order by u.seq desc, u.key desc limit 20`);
      } else if (scopeKind === 'activity' && roleFilter !== 'topic') {
        const liveFilter: Frag = roleFilter === 'butler'
          ? sql`u.topic_key = ${butler ?? ''}`
          : roleFilter === 'lead'
            ? sql`u.topic_key in ${LEAD_TOPIC_KEYS_SQL}`
            : sql`(u.topic_key = ${butler ?? ''} or u.topic_key in ${LEAD_TOPIC_KEYS_SQL})`;
        liveRes = await this.db.execute(sql`select u.key from turns u
          where ${liveFilter} and u.role <> 'event' and u.status in ('running', 'waiting')
          order by u.seq desc, u.key desc limit 40`);
      }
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
    const outboxSql = this.outboxWhereSql(scopeKind, butler, leadScope);
    const keys: string[] = scopeKind === 'lead' && leadScope
      ? leadScopeKeys(leadScope)
      : scopeKind === 'butler' && butler
        ? [butler]
        : [];
    const collabScope: Frag | null = collabsOfRoom(scopeKind, keys, butler);
    const delWhere: Frag = scopeKind === 'lead' || scopeKind === 'butler'
      ? sql` and ${inKeys(sql`topic_key`, keys)}`
      : sql``;

    const fetchPage = (withVer: boolean): Promise<[unknown, unknown, unknown, unknown, unknown]> => {
      const cols = withVer
        ? sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u.ver, u._updated_at as at`
        : sql`u.topic_key, u.key, u.seq, u.role, u.status, u.body, u.data, u._updated_at as at`;
      const filteredEvSql = before === null ? this.filteredEventsSql(scopeKind, leadScope, withVer, null) : null;
      return Promise.all([
        take.length ? this.db.execute(sql`select ${cols} from turns u where u.key in (${keyList(take)})`) : Promise.resolve([]),
        this.db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message, _created_at as created_at
            from outbox where kind = 'say' and (${outboxSql})${outOlder}
            order by seq desc limit ${before === null ? 40 : n}`),
        before === null
          ? this.db.execute(sql`select key, data, _updated_at as at from collabs${collabScope ? sql` where ${collabScope}` : sql``}
              order by updated_at desc limit 40`)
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

    const seqPromise = before === null
      ? this.readLastSeqs(scopeKind, butler, leadScope)
      : Promise.resolve({ lastSeq: undefined, lastSeqs: {} as Record<string, number> });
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
      room_read: roomRead ?? null,
      has_more: hasMore,
    };
  }

  /** 专项负责人对话范围：负责人主话题与本专项成员话题（供旧无 feed_scopes 回带兜底与协作/发件箱过滤） */
  private async leadScope(project: string): Promise<LeadScope> {
    const row = asRows<{ lead: string | null; topics: unknown }>(await this.db.execute(sql`select
        (select p.data->>'lead_topic_key' from projects p where p.key = ${project} limit 1) as lead,
        (select json_agg(t.key) from topics t where t.project_key = ${project}
          and coalesce(t.data->>'kind', '') not in ('butler', 'lead')) as topics`))[0];
    return {
      project,
      lead: str(row?.lead),
      topics: jsonRows<unknown>(row?.topics).filter((k: unknown): k is string => typeof k === 'string' && k !== ''),
    };
  }
}
