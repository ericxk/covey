import { Injectable, Inject, BadRequestException, HttpException, Logger } from '@nestjs/common';
import type { Executes } from './workbench.guard';
import { WB_DB } from './workbench.tokens';
import { sql } from 'drizzle-orm';
import {
  ACK_DATA_MAX_BYTES,
  ACK_ITEMS_MAX,
  ACK_ITEMS_MAX_BYTES,
  isSettingsKey,
  isSyncType,
  type AckResult,
  type InboxResponse,
  type SyncAckRequest,
  type SyncAckResponse,
  type SyncItem,
  type SyncRef,
  type SyncType,
  type SyncUpsertRequest,
  type SyncUpsertResponse,
} from '@shared/api.interface';
import { arr, asRows, clipBody, lastOfEach, missingTable, num, obj, str, touchesSnapshot } from './workbench.util';
import { readRev } from './workbench.rev';
import { wake, waitFor } from './workbench.wake';

const MAX_ITEMS = 500;
/** 一批里同时写几条（逐条写时）：库查询过闸门（workbench.guard.ts，Covey 这边最多 2 条连接），多发也只是排队，所以 4 条一组就够 */
const CHUNK = 4;
/** 挂着等取件时多久查一次库（毫秒） */
const INBOX_STEP_MS = 200;
/** K1（T1082）：推来的一批什么都没写进库（rev 都没变）时，last_sync（页面上的 synced_at）最多多久刷新一次。页面 3 分钟没同步才提示 */
export const SYNCED_EMPTY_MS = 30_000;
/** v70：过期 steps_fetch 缓存（payload._data）的异步清理节流间隔（毫秒） */
const STEPS_DATA_CLEAN_MS = 5 * 60_000;
/** 整批写的类型和先后：话题先于轮次（话题的 last_seq 先删掉推丢了的旧轮次，再写新的轮次） */
const BATCH_ORDER: SyncType[] = ['project', 'topic', 'turn', 'question', 'collab'];

/** 每条要有合法的 type 和 key（settings 的 key 也要合法）；不合法抛 400 */
function checkItems(items: SyncItem[]): void {
  for (const it of items) {
    if (!isSyncType(str(it?.type)) || !str(it?.key)) {
      throw new BadRequestException('每条要有合法的 type 和 key');
    }
    if (it.type === 'settings' && !isSettingsKey(it.key)) throw new BadRequestException('settings 的 key 不合法（7 个设置键或 memory:* 记忆键）');
  }
}

interface OutboxRow {
  seq: number;
  op_id: string;
  kind: string;
  topic_key: string | null;
  project_key: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

/** 写了一组条目：n 是写进库的条数（rev 没变跳过的不算），snap 是快照有没有变（含话题 last_seq 删掉的旧轮次） */
interface Wrote {
  n: number;
  snap: boolean;
}

/** Covey 一侧（/openapi）：推状态、取发件箱、回执 */
@Injectable()
export class WorkbenchSyncService {
  private readonly logger = new Logger(WorkbenchSyncService.name);
  /** 还没建 collabs 表时只记一次（协作条目跳过，别的照常收） */
  private noCollabTable = false;
  /** 妙搭模式没有登录表，第一次发现后不再查 */
  private noLoginTable = false;
  /** 整批写（jsonb_to_recordset）在这个库上用不了（语法、函数不认）时不再试，逐条写 */
  private noBatch = false;
  /** 这个进程上次写 last_sync 的时刻（毫秒）：空批 SYNCED_EMPTY_MS 内不再写 */
  private lastSyncWrite = 0;
  /** v70：上次异步清理过期 steps_fetch._data 的时刻（毫秒）与并发锁 */
  private lastStepsClean = 0;
  private cleaningStepsData = false;
  /** data_rev 欠着一次加一：写库中途出错（可能已经写进去一部分）、加一那条语句没成功时记下，下一次推送不管写没写都补加。
   *  进程刚起来也算欠着（上一个进程可能死在写完数据、加一之前） */
  private pendingBump = true;

  constructor(@Inject(WB_DB) private readonly db: Executes) {}

  async upsert(body: SyncUpsertRequest): Promise<SyncUpsertResponse> {
    const items: SyncItem[] = arr<SyncItem>(body?.items);
    const deleted = arr<{ type: string; key: string }>(body?.deleted);
    if (items.length + deleted.length > MAX_ITEMS) {
      throw new BadRequestException(`一批最多 ${MAX_ITEMS} 条`);
    }
    checkItems(items);
    for (const d of deleted) {
      if (d?.type === 'settings' && !isSettingsKey(str(d.key))) throw new BadRequestException('settings 的 key 不合法（7 个设置键或 memory:* 记忆键）');
    }
    let wrote: Wrote;
    let removed = 0;
    let snap: boolean;
    try {
      wrote = await this.writeItems(items);
      snap = wrote.snap;
      for (const d of deleted) {
        if (isSyncType(str(d?.type)) && str(d?.key) && (d.type !== 'settings' || isSettingsKey(d.key))) {
          const n: number = await this.deleteOne(d.type, d.key);
          removed += n;
          if (n > 0 && touchesSnapshot(d.type, d.key)) snap = true;
        }
      }
    } catch (e) {
      this.pendingBump = true;
      throw e;
    }
    await this.touchSynced(wrote.n + removed > 0, snap);
    void this.maybeCleanStepsData();
    return { ok: true, upserted: wrote.n, skipped: items.length - wrote.n, deleted: removed };
  }

  /**
   * 写一批条目（T1082：按类型整批写，一类一条 SQL，不再一条一个往返）。话题的 last_seq 先一条语句删掉推丢了的旧轮次；
   * 专项、话题、轮次、问题、协作各一条 insert ... select from jsonb_to_recordset ... on conflict；设置、登录照旧逐条。
   * 整批写出错（不是闸门忙）就退回逐条写这一类（和以前一模一样），语法、函数不认的库以后都逐条写。
   */
  private async writeItems(items: SyncItem[]): Promise<Wrote> {
    let n = 0;
    let snap = false;
    const groups = new Map<SyncType, SyncItem[]>();
    for (const it of items) {
      const list: SyncItem[] = groups.get(it.type) ?? [];
      list.push(it);
      groups.set(it.type, list);
    }
    if (groups.has('topic') && (await this.trimTurns(groups.get('topic') ?? [])) > 0) snap = true;
    for (const type of BATCH_ORDER) {
      const list: SyncItem[] = lastOfEach(groups.get(type) ?? []);
      if (!list.length) continue;
      const got: number = await this.writeGroup(type, list);
      n += got;
      if (got > 0 && touchesSnapshot(type, '')) snap = true;
    }
    for (const type of ['settings', 'login'] as SyncType[]) {
      for (const it of groups.get(type) ?? []) {
        const got: number = await this.upsertOne(it);
        n += got;
        if (got > 0 && touchesSnapshot(it.type, it.key)) snap = true;
      }
    }
    return { n, snap };
  }

  /** 一类条目整批写；不行退回逐条（4 条一组并行，同以前） */
  private async writeGroup(type: SyncType, list: SyncItem[]): Promise<number> {
    if (!this.noBatch) {
      try {
        return await this.batchWrite(type, list);
      } catch (e) {
        if (type === 'collab' && missingTable(e)) {
          if (!this.noCollabTable) this.logger.warn('collabs 表还没建：协作条目先跳过（见 collabs.sql）');
          this.noCollabTable = true;
          return 0;
        }
        if (e instanceof HttpException) throw e;
        const code: string = String((e as { code?: unknown; cause?: { code?: unknown } })?.code ?? (e as { cause?: { code?: unknown } })?.cause?.code ?? '');
        if (code === '42883' || code === '42601' || code === '0A000') this.noBatch = true;
        this.logger.warn(`整批写 ${type} ${list.length} 条出错（${code || (e as Error)?.message || e}），这一类改逐条写`);
      }
    }
    let n = 0;
    for (let i = 0; i < list.length; i += CHUNK) {
      const results: number[] = await Promise.all(list.slice(i, i + CHUNK).map((it: SyncItem) => this.upsertOne(it)));
      n += results.reduce((a: number, b: number) => a + b, 0);
    }
    return n;
  }

  /** 整批写一类：一条 SQL，返回写进去的行数。列和逐条写（upsertOne）一一对应 */
  private async batchWrite(type: SyncType, list: SyncItem[]): Promise<number> {
    const rows = (pick: (it: SyncItem, d: Record<string, unknown>) => Record<string, unknown>): string =>
      JSON.stringify(list.map((it: SyncItem) => pick(it, obj(it.data))));
    switch (type) {
      case 'project':
        return this.write(sql`insert into projects(key, title, status, rev, data, updated_at)
          select x.key, x.title, x.status, x.rev, x.data, x.updated_at
          from jsonb_to_recordset(${rows((it, d) => ({ key: it.key, title: str(d.title), status: str(d.status, '在做'), rev: str(it.rev), data: d, updated_at: num(d.updated_at) }))}::jsonb)
            as x(key text, title text, status text, rev text, data jsonb, updated_at double precision)
          order by x.key
          on conflict (key) do update set title = excluded.title, status = excluded.status,
            rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where projects.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'topic':
        return this.write(sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
          select x.key, x.project_key, x.number, x.title, x.state, x.unseen, x.rev, x.data, x.updated_at
          from jsonb_to_recordset(${rows((it, d) => ({
            key: it.key, project_key: str(d.project_key) || null, number: typeof d.number === 'number' ? d.number : null, title: str(d.title),
            state: str(d.state, '空闲'), unseen: d.unseen === true, rev: str(it.rev), data: d, updated_at: num(d.updated_at),
          }))}::jsonb)
            as x(key text, project_key text, number integer, title text, state text, unseen boolean, rev text, data jsonb, updated_at double precision)
          order by x.key
          on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
            title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where topics.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'turn':
        return this.write(sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
          select x.key, x.topic_key, x.seq, x.role, x.status, x.body, x.rev, x.data
          from jsonb_to_recordset(${rows((it, d) => ({
            key: it.key, topic_key: str(d.topic_key), seq: num(d.seq), role: str(d.role, 'agent'), status: str(d.status, 'done'),
            body: clipBody(str(d.body)), rev: str(it.rev), data: { ...d, body: undefined },
          }))}::jsonb)
            as x(key text, topic_key text, seq integer, role text, status text, body text, rev text, data jsonb)
          order by x.key
          on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
            role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
            data = excluded.data, _updated_at = now()
          where turns.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'question':
        return this.write(sql`insert into questions(key, topic_key, turn_key, state, rev, data)
          select x.key, x.topic_key, x.turn_key, x.state, x.rev, x.data
          from jsonb_to_recordset(${rows((it, d) => ({
            key: it.key, topic_key: str(d.topic_key), turn_key: str(d.turn_key) || null, state: str(d.state, 'open'), rev: str(it.rev), data: d,
          }))}::jsonb)
            as x(key text, topic_key text, turn_key text, state text, rev text, data jsonb)
          order by x.key
          on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
            state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
          where questions.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'collab':
        if (this.noCollabTable) return 0;
        return this.write(sql`insert into collabs(key, integrator, state, rev, data, updated_at)
          select x.key, x.integrator, x.state, x.rev, x.data, x.updated_at
          from jsonb_to_recordset(${rows((it, d) => ({
            key: it.key, integrator: str(d.integrator), state: str(d.state, 'open'), rev: str(it.rev), data: d, updated_at: num(d.updated_at),
          }))}::jsonb)
            as x(key text, integrator text, state text, rev text, data jsonb, updated_at double precision)
          order by x.key
          on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where collabs.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      default:
        throw new Error(`不整批写 ${type}`);
    }
  }

  /**
   * Covey 数据约定 v12：话题带 last_seq，这个话题 seq 比它大的轮次是推丢了的旧行（在跑时按“轮数 + 1”推的一轮，
   * 回答进来后落在更前的编号上），删掉；不然专项报告把同一个任务的 token 算两遍，还画成在跑。一批的话题一条语句删完，返回删了几行
   */
  private async trimTurns(topics: SyncItem[]): Promise<number> {
    const trims: { key: string; last_seq: number }[] = [];
    for (const it of topics) {
      const d: Record<string, unknown> = obj(it.data);
      if (typeof d.last_seq === 'number' && Number.isFinite(d.last_seq) && d.last_seq >= 0) trims.push({ key: it.key, last_seq: Math.floor(d.last_seq) });
    }
    if (!trims.length) return 0;
    if (!this.noBatch) {
      try {
        return await this.write(sql`delete from turns u using jsonb_to_recordset(${JSON.stringify(trims)}::jsonb) as x(key text, last_seq integer)
          where u.topic_key = x.key and u.seq > x.last_seq returning 1 as n`);
      } catch (e) {
        if (e instanceof HttpException) throw e;
        this.logger.warn(`整批删旧轮次出错（${(e as Error)?.message || e}），改逐个话题删`);
      }
    }
    let n = 0;
    for (const t of trims) n += await this.write(sql`delete from turns where topic_key = ${t.key} and seq > ${t.last_seq} returning 1 as n`);
    return n;
  }

  /** 逐条写（整批写不行时、设置和登录条目）：返回 1 表示写入，0 表示 rev 相同被跳过 */
  private async upsertOne(it: SyncItem): Promise<number> {
    const d: Record<string, unknown> = obj(it.data);
    const rev: string = str(it.rev);
    const json: string = JSON.stringify(d);
    switch (it.type) {
      case 'project':
        return this.write(sql`insert into projects(key, title, status, rev, data, updated_at)
          values (${it.key}, ${str(d.title)}, ${str(d.status, '在做')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set title = excluded.title, status = excluded.status,
            rev = excluded.rev, data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where projects.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'topic':
        // last_seq 的旧轮次已由 trimTurns 删过
        return this.write(sql`insert into topics(key, project_key, number, title, state, unseen, rev, data, updated_at)
          values (${it.key}, ${str(d.project_key) || null}, ${typeof d.number === 'number' ? d.number : null},
            ${str(d.title)}, ${str(d.state, '空闲')}, ${d.unseen === true}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set project_key = excluded.project_key, number = excluded.number,
            title = excluded.title, state = excluded.state, unseen = excluded.unseen, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where topics.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'turn': {
        const body: string = clipBody(str(d.body));
        const rest: string = JSON.stringify({ ...d, body: undefined });
        return this.write(sql`insert into turns(key, topic_key, seq, role, status, body, rev, data)
          values (${it.key}, ${str(d.topic_key)}, ${num(d.seq)}, ${str(d.role, 'agent')},
            ${str(d.status, 'done')}, ${body}, ${rev}, ${rest}::jsonb)
          on conflict (key) do update set topic_key = excluded.topic_key, seq = excluded.seq,
            role = excluded.role, status = excluded.status, body = excluded.body, rev = excluded.rev,
            data = excluded.data, _updated_at = now()
          where turns.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      }
      case 'question':
        return this.write(sql`insert into questions(key, topic_key, turn_key, state, rev, data)
          values (${it.key}, ${str(d.topic_key)}, ${str(d.turn_key) || null}, ${str(d.state, 'open')},
            ${rev}, ${json}::jsonb)
          on conflict (key) do update set topic_key = excluded.topic_key, turn_key = excluded.turn_key,
            state = excluded.state, rev = excluded.rev, data = excluded.data, _updated_at = now()
          where questions.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'settings':
        return this.writeSettings(it.key, rev, d);
      case 'collab':
        // v31：一次协作（docs/web.md 协作与三层记忆）。整条存进 data，读的时候按 shared/collab.ts 的 collabOf 认；
        // 汇总方和状态另存一列，话题页按“汇总方或协助方”找它
        return this.collabWrite(sql`insert into collabs(key, integrator, state, rev, data, updated_at)
          values (${it.key}, ${str(d.integrator)}, ${str(d.state, 'open')}, ${rev}, ${json}::jsonb, ${num(d.updated_at)})
          on conflict (key) do update set integrator = excluded.integrator, state = excluded.state, rev = excluded.rev,
            data = excluded.data, updated_at = excluded.updated_at, _updated_at = now()
          where collabs.rev <> excluded.rev or excluded.rev = ''
          returning 1 as n`);
      case 'login':
        return this.loginDecide(it.key, str(d.decision));
      default:
        return 0;
    }
  }

  /** 自托管（T653）：用户在飞书点了允许或拒绝。只改还没处理、没过期的请求；妙搭模式没有 login_requests 表，跳过不报错（同 collabs） */
  private async loginDecide(id: string, decision: string): Promise<number> {
    if (decision !== 'approved' && decision !== 'denied') throw new BadRequestException('login 的 decision 只能是 approved 或 denied');
    if (this.noLoginTable) return 0;
    try {
      return await this.write(sql`update login_requests set state = ${decision}, decided_at = now(), _updated_at = now()
        where id = ${id} and state = 'pending' and expires_at > now() returning 1 as n`);
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.noLoginTable = true;
      this.logger.warn('login_requests 表不存在（不是自托管库）：login 条目跳过');
      return 0;
    }
  }

  /** collabs 表还没建（新网页先上、库还没迁）：这一条跳过、记一次日志，同一批别的条目照常写，Covey 那边不会整批重试 */
  private async collabWrite(query: ReturnType<typeof sql>): Promise<number> {
    if (this.noCollabTable) return 0;
    try {
      return await this.write(query);
    } catch (e) {
      if (!missingTable(e)) throw e;
      if (!this.noCollabTable) this.logger.warn('collabs 表还没建：协作条目先跳过（见 collabs.sql）');
      this.noCollabTable = true;
      return 0;
    }
  }

  /** v7 设置快照、v15 本周用量、v16 整理专项建议：一行放进 sync_state（name = key，只有 settings、usage 和 tidy），rev 相同跳过 */
  private async writeSettings(name: string, rev: string, data: Record<string, unknown>): Promise<number> {
    const value: string = JSON.stringify({ rev, data, at: new Date().toISOString() });
    return this.write(sql`insert into sync_state(name, value) values (${name}, ${value}::jsonb)
      on conflict (name) do update set value = excluded.value, _updated_at = now()
      where ${rev} = '' or sync_state.value->>'rev' is distinct from ${rev}
      returning 1 as n`);
  }

  private async write(query: ReturnType<typeof sql>): Promise<number> {
    return asRows<{ n: number }>(await this.db.execute(query)).length;
  }

  private async deleteOne(type: string, key: string): Promise<number> {
    if (type === 'login') return 0;
    if (type === 'collab') return this.collabWrite(sql`delete from collabs where key = ${key} returning 1 as n`);
    // 兼容旧版 Bridge 全量扫描竞态：管家话题与仍在册专项的负责人话题不随普通话题窗口淘汰删除
    const q =
      type === 'project'
        ? sql`delete from projects where key = ${key} returning 1 as n`
        : type === 'topic'
          ? sql`delete from topics where key = ${key}
              and coalesce(data->>'kind', '') <> 'butler'
              and (
                coalesce(data->>'kind', '') <> 'lead'
                or not exists (select 1 from projects p where p.key = topics.project_key or p.data->>'lead_topic_key' = topics.key)
              )
              returning 1 as n`
          : type === 'turn'
            ? sql`delete from turns where key = ${key} returning 1 as n`
            : type === 'settings'
              ? sql`delete from sync_state where name = ${key} returning 1 as n`
              : sql`delete from questions where key = ${key} returning 1 as n`;
    return this.write(q);
  }

  /**
   * 推送之后记一下（K1，T1082）：快照变了（snap）或欠着一次加一（pendingBump）就一条语句同时写 last_sync 和 data_rev 加一；
   * 只是写了快照以外的东西（changed）只写 last_sync；什么都没写进库（空批、rev 都没变）时，这个进程 SYNCED_EMPTY_MS 内只写一次 last_sync
   * （以前每推一次都写，页面的 synced_at 跟着变）。data_rev 是 {n, base}：n 每次加一，base 是这一行第一次建的时刻。
   * 页面看到的版本串另外带最近改动的时刻（workbench.rev.ts），这里漏加一次也不会让页面一直拿到 unchanged
   */
  private async touchSynced(changed: boolean, snap: boolean): Promise<void> {
    try {
      await this.touchSyncedOnce(changed, snap || this.pendingBump);
    } catch (e) {
      if (snap) this.pendingBump = true;
      throw e;
    }
  }

  private async touchSyncedOnce(changed: boolean, snap: boolean): Promise<void> {
    const now: number = Date.now();
    const at: string = JSON.stringify({ at: new Date(now).toISOString() });
    if (snap) {
      const init: string = JSON.stringify({ n: 1, base: now.toString(36) });
      await this.db.execute(sql`insert into sync_state(name, value)
          values ('last_sync', ${at}::jsonb), ('data_rev', ${init}::jsonb)
        on conflict (name) do update set value = case when sync_state.name = 'data_rev'
            then jsonb_build_object(
              'n', (case when jsonb_typeof(sync_state.value->'n') = 'number' then (sync_state.value->>'n')::bigint else 0 end) + 1,
              'base', coalesce(sync_state.value->>'base', excluded.value->>'base'))
            else excluded.value end,
          _updated_at = now()`);
      this.lastSyncWrite = now;
      this.pendingBump = false;
      return;
    }
    if (changed || now - this.lastSyncWrite >= SYNCED_EMPTY_MS) {
      await this.db.execute(sql`insert into sync_state(name, value) values ('last_sync', ${at}::jsonb)
        on conflict (name) do update set value = excluded.value, _updated_at = now()`);
      this.lastSyncWrite = now;
    }
  }

  /**
   * 取发件箱。waitMs 不是 null（Covey 带了 wait）：没有新操作就挂着，每 200 毫秒查一次库（同进程里 POST /api/outbox 写入会提前叫醒），
   * 最多等 waitMs 毫秒，有了马上返回；响应里带 waited: true，Covey 靠它认出这个服务端支持 wait。不带 wait 时和以前完全一样。
   * K6（T1082）：skip 不是 null（Covey 带了 skip）：这几个 seq（Covey 已经取走、还没回执的）不再返回，响应带 skipping: true。
   * 每次都带 max_seq（发件表现在最大的 seq，空表是 0）：换过库、恢复过旧备份后 Covey 记着的 after 会比它大，靠它发现并从头取。
   */
  async inbox(
    after: number,
    limit: number,
    waitMs: number | null = null,
    aborted: () => boolean = () => false,
    skip: number[] | null = null,
  ): Promise<InboxResponse> {
    const got: InboxResponse = await this.inboxRows(after, limit, waitMs, aborted, skip ?? []);
    // 取完再查最大 seq：它不会比这次给出去的小。Covey 的 after 比它还大说明这个库重建过或从旧备份恢复过，Covey 据此从头取
    const top = asRows<{ n: string | number | null }>(await this.db.execute(sql`select max(seq) as n from outbox`))[0]?.n;
    const withTop: InboxResponse = { ...got, max_seq: top === null || top === undefined ? 0 : Number(top) };
    return skip === null ? withTop : { ...withTop, skipping: true };
  }

  private async inboxRows(after: number, limit: number, waitMs: number | null, aborted: () => boolean, skip: number[]): Promise<InboxResponse> {
    const skipped = skip.length ? sql` and seq not in (${sql.join(skip.map((n: number) => sql`${n}`), sql`, `)})` : sql``;
    const fetchRows = async (): Promise<OutboxRow[]> => {
      const res = await this.db.execute(
        sql`select seq::int as seq, op_id, kind, topic_key, project_key, payload, _created_at as created_at
          from outbox where state = 'new' and seq > ${after}${skipped} order by seq asc limit ${limit}`,
      );
      return asRows<OutboxRow>(res);
    };
    if (waitMs === null) return { items: await fetchRows() };
    let latest: OutboxRow[] = [];
    const items: OutboxRow[] = await waitFor<OutboxRow[]>(
      'inbox',
      waitMs,
      INBOX_STEP_MS,
      async () => {
        latest = await fetchRows();
        return latest.length ? latest : null;
      },
      () => latest,
      aborted,
    );
    return { items, waited: true };
  }

  /**
   * 回执。K5（T1082）：带了 items 时先把它们写进库（同 upsert，最多 ACK_ITEMS_MAX 条、ACK_ITEMS_MAX_BYTES 字节），再记回执、叫醒
   * 挂着等回执的页面：页面拿到 done 时这次操作改到的数据已经在库里。发件 payload 里记下 _patched（这些条目的 type、key 和新的 data_rev），
   * GET /api/outbox/:opId 带给页面。条目超限、形状不对或写库出错时一条不写（或写到出错为止），回执照记，响应带 items_error。
   */
  async ack(body: SyncAckRequest): Promise<SyncAckResponse> {
    const results: AckResult[] = arr<AckResult>(body?.results);
    for (const r of results) {
      if (r?.state !== 'done' && r?.state !== 'failed') {
        throw new BadRequestException('state 只能是 done 或 failed');
      }
    }
    let itemsUpserted: number | undefined;
    let itemsError: string | undefined;
    let patched: { items: SyncRef[]; data_rev?: string } | null = null;
    if (body?.items !== undefined) {
      const items: SyncItem[] = arr<SyncItem>(body.items);
      itemsError = this.ackItemsError(body.items, items);
      if (!itemsError && items.length) {
        try {
          let wrote: Wrote;
          try {
            wrote = await this.writeItems(items);
          } catch (e) {
            this.pendingBump = true;
            throw e;
          }
          itemsUpserted = wrote.n;
          await this.touchSynced(wrote.n > 0, wrote.snap);
          // 写完这些条目以后的快照版本（和 GET /api/snapshot 的 data_rev 同一种写法）
          const rev: string = (await readRev(this.db)).rev;
          patched = { items: items.map((it: SyncItem) => ({ type: it.type, key: it.key })), data_rev: rev };
        } catch (e) {
          itemsError = `写条目出错：${(e as Error)?.message || String(e)}`.slice(0, 300);
          this.logger.warn(`回执随带的 ${items.length} 条没写完：${itemsError}`);
        }
      } else if (!itemsError) itemsUpserted = 0;
    }
    let updated = 0;
    let hasData = false;
    if (results.length) {
      const prepared = results.map((r: AckResult) => {
        let data: Record<string, unknown> | null = null;
        let state: 'done' | 'failed' = r.state;
        let message: string = str(r.message);
        if (r.data !== undefined && r.data !== null) {
          if (typeof r.data === 'object' && !Array.isArray(r.data)) {
            const bytes: number = Buffer.byteLength(JSON.stringify(r.data), 'utf8');
            if (bytes <= ACK_DATA_MAX_BYTES) {
              data = r.data as Record<string, unknown>;
            } else {
              this.logger.warn(`回执 ${str(r.op_id)} 的 data 超过 ${ACK_DATA_MAX_BYTES} 字节（${bytes}），置为 failed`);
              state = 'failed';
              message = '这一轮的步骤数据超过单次传输上限，暂时只能查看已同步步骤';
            }
          } else {
            this.logger.warn(`回执 ${str(r.op_id)} 的 data 不是对象，置为 failed`);
            state = 'failed';
            message = '回执数据格式异常，请稍后重试';
          }
        }
        if (data) hasData = true;
        return { op_id: str(r.op_id), state, message, data };
      });
      const rows: string = JSON.stringify(prepared);
      const patchedExpr = patched ? sql` || jsonb_build_object('_patched', ${JSON.stringify(patched)}::jsonb)` : sql``;
      const dataExpr = hasData ? sql` || case when x.data is not null then jsonb_build_object('_data', x.data) else '{}'::jsonb end` : sql``;
      const extra = patched || hasData ? sql`, payload = outbox.payload${patchedExpr}${dataExpr}` : sql``;
      updated = await this.write(sql`update outbox set state = x.state, message = x.message, acked_at = now(), _updated_at = now()${extra}
        from jsonb_to_recordset(${rows}::jsonb) as x(op_id text, state text, message text, data jsonb)
        where outbox.op_id = x.op_id and outbox.state = 'new' returning 1 as n`);
    }
    // 叫醒挂着等这条回执的浏览器请求（GET /api/outbox/:opId?wait=）
    if (updated > 0) wake('ack');
    if (hasData && updated > 0) void this.maybeCleanStepsData();
    return {
      ok: true,
      updated,
      ...(itemsUpserted !== undefined ? { items_upserted: itemsUpserted } : {}),
      ...(itemsError ? { items_error: itemsError } : {}),
    };
  }

  /** v70：异步节流清理 10 分钟前已消费的 steps_fetch._data，避免最后一批大回包长期滞留库中 */
  private async maybeCleanStepsData(): Promise<void> {
    const now: number = Date.now();
    if (this.cleaningStepsData || now - this.lastStepsClean < STEPS_DATA_CLEAN_MS) return;
    this.cleaningStepsData = true;
    this.lastStepsClean = now;
    try {
      await this.db.execute(sql`update outbox set payload = payload - '_data'
        where kind in ('steps_fetch', 'share_doc') and payload->'_data' is not null and acked_at < now() - interval '10 minutes'`);
    } catch (e: unknown) {
      this.logger.warn(`清理过期 steps_fetch 缓存失败：${(e as Error)?.message || String(e)}`);
    } finally {
      this.cleaningStepsData = false;
    }
  }

  /** K5：回执随带的条目合不合规矩；不合返回原因（不抛：回执本身照记） */
  private ackItemsError(raw: unknown, items: SyncItem[]): string | undefined {
    if (!Array.isArray(raw)) return 'items 要是数组';
    if (items.length > ACK_ITEMS_MAX) return `items 最多 ${ACK_ITEMS_MAX} 条`;
    if (Buffer.byteLength(JSON.stringify(items), 'utf8') > ACK_ITEMS_MAX_BYTES) return `items 合计最多 ${ACK_ITEMS_MAX_BYTES} 字节`;
    try {
      checkItems(items);
    } catch (e) {
      return (e as Error).message;
    }
    return undefined;
  }
}
