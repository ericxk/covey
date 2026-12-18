/** 页面的发件箱（POST /api/outbox、GET /api/outbox/:opId）：收下一条操作（形状校验在 workbench.outbox-check.ts）、查它的结果，和最近的发件 */
import { BadRequestException, ConflictException, NotFoundException } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import { HISTORY_SEARCH_EXPIRE_MS, HISTORY_SEARCH_REUSE_MS, HISTORY_SEARCH_RUN_MS, FEEDBACK_LIMITS, isOutboxKind, isSyncType, USAGE_REPORT_PNG_MAX_BYTES, type HistorySearchResult, type OutboxRequest, type OutboxResponse, type OutboxStatus, type OutboxView, type SayFile, type SyncRef } from '@shared/api.interface';
import { Batcher, type Executes } from './workbench.guard';
import { feedbackSubmitResultOf } from './workbench.feedback';
import { annotate, historySearchDataOf, offlineNow, stopOf, stopRow } from './workbench.history-search';
import { checkOutbox, sayFiles } from './workbench.outbox-check';
import { noteOpResultOf } from './workbench.notes';
import { isPluginReadAction, isPluginReadDedupeAction, isSensitivePluginDataExpired, pluginOpResultOf } from './workbench.plugins';
import { artifactFetchResultOf, imAssistResultOf, shareDocResultOf, stepsFetchResultOf } from './workbench.shapes';
import { arr, asRows, num, obj, safeJson, str } from './workbench.util';
import { wake, waitFor } from './workbench.wake';

/** 挂着等回执时多久查一次库（毫秒） */
/** 发件的 op_id：只收字母、数字、下划线、冒号和连字符，最多 64 个（页面发的是 UUID）。不收点和斜杠：Covey 不拿它拼路径，
 * 这里也先把 `..`、`/abs` 这类挡在库外（Covey 的 app/web/web_ops.py OP_ID 同一条规则） */
export const OP_ID_RE = /^[A-Za-z0-9_:-]{1,64}$/u;
export const OUTBOX_STEP_MS = 100;
/** 只读 plugin_op 去重只看最近这么多条发件（seq 主键倒着取一小段），不扫整张表：2 秒内的发件远少于这个数 */
export const PLUGIN_READ_DEDUPE_WINDOW = 512;
/** 发件的 payload 给页面时去掉内部字段 _patched（K5）和 _data（v70 按需步骤回包、v88 产物内容等），只给 GET /api/outbox/:opId 用 */
export const OUT_PAYLOAD = sql.raw(`payload - '_patched' - '_data' as payload`);
/**
 * 按需回包的发件（v70 步骤、v71 分享、v80 插件、v82 笔记、v88 产物、v93 聊天区 AI 辅助、v105 搜更早的对话、v107 一键反馈）：结果放在回执的一次性 data 里，页面按 op_id 取。
 * 它们不进话题的最近发件（不然页面会冒出回执气泡、还挤占那 20 条），已消费的 _data 十分钟后清掉。
 * 话题发件列表、话题轮次接口和清理任务都用这一份；以前各写一份，新加的 artifact_fetch 就漏在了轮次接口里。
 */
export const ON_DEMAND_KINDS = ['steps_fetch', 'share_doc', 'plugin_op', 'note_op', 'artifact_fetch', 'im_assist', 'history_search', 'feedback_submit'] as const;
/** v105：还没被取走的搜索，离作废不到这么久就不再复用（毫秒），免得刚复用就记成 expired */
const HISTORY_SEARCH_REUSE_SLACK_MS = 2000;
export const ON_DEMAND_KINDS_SQL = sql.raw(`(${ON_DEMAND_KINDS.map((k: string) => `'${k}'`).join(', ')})`);

/** K5：发件 payload 里记的 _patched（{items: [{type, key}], data_rev}）→ OutboxStatus.patched；没有、形状不对是 undefined */
function patchedOf(v: unknown): OutboxStatus['patched'] | undefined {
  const o: Record<string, unknown> = obj(typeof v === 'string' ? safeJson(v) : v);
  const items: SyncRef[] = arr<Record<string, unknown>>(o.items)
    .map((x: Record<string, unknown>) => obj(x))
    .filter((x: Record<string, unknown>) => isSyncType(str(x.type)) && !!str(x.key))
    .map((x: Record<string, unknown>) => ({ type: str(x.type) as SyncRef['type'], key: str(x.key) }));
  if (!items.length) return undefined;
  return { items, ...(typeof o.data_rev === 'string' && o.data_rev ? { data_rev: o.data_rev } : {}) };
}

/** 一个话题或专项最近 n 条发件，新的在前（话题页、专项页、话题轮次的响应都带） */
export async function outboxOf(db: Executes, column: 'topic_key' | 'project_key', key: string, n: number): Promise<OutboxView[]> {
  const res =
    column === 'topic_key'
      ? await db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message,
          _created_at as created_at from outbox where topic_key = ${key} and kind not in ${ON_DEMAND_KINDS_SQL} order by seq desc limit ${n}`)
      : await db.execute(sql`select seq::int as seq, op_id, kind, topic_key, project_key, ${OUT_PAYLOAD}, state, message,
          _created_at as created_at from outbox where project_key = ${key} and kind not in ('plugin_op', 'note_op') order by seq desc limit ${n}`);
  return asRows<OutboxView>(res);
}

/** 发件箱的写和查：门面类（workbench.query.service.ts）转过来 */
export class OutboxStore {
  /** 挂着等回执的请求各自每 100 毫秒查一次：同一时刻的合成一条 `op_id in (...)` */
  private readonly db: Executes;
  private readonly acks: Batcher<string, OutboxStatus>;

  constructor(db: Executes) {
    this.db = db;
    this.acks = new Batcher<string, OutboxStatus>(async (ids: string[]): Promise<Map<string, OutboxStatus>> => {
      type Row = OutboxStatus & { patched?: unknown; data?: unknown; action?: string | null; acked_at?: unknown; age_ms?: number | null; ran_ms?: number | null };
      const read = async (opIds: string[]): Promise<Row[]> => asRows<Row>(await this.db.execute(sql`select op_id, kind, state, coalesce(message, '') as message,
          _created_at as created_at, acked_at, payload->>'action' as action, payload->'_patched' as patched, payload->'_data' as data,
          payload->>'_picked_at' as picked_at,
          case when kind = 'history_search' and state = 'new' then extract(epoch from now() - _created_at) * 1000 end as age_ms,
          case when kind = 'history_search' and state = 'new' and payload ? '_picked_at'
            then extract(epoch from now() - (payload->>'_picked_at')::timestamptz) * 1000 end as ran_ms
        from outbox where op_id in (${sql.join(opIds.map((x: string) => sql`${x}`), sql`, `)})`));
      const rows: Row[] = await read(ids);
      // v105：还是 new 的搜索，没取走过了 15 秒、取走了过了 45 秒还没回执的，在这里记成没搜成（workbench.history-search.ts）
      for (const [i, r] of rows.entries()) {
        const why = r.kind === 'history_search' && r.state === 'new'
          ? stopOf(r.age_ms === null || r.age_ms === undefined ? null : Number(r.age_ms), r.ran_ms === null || r.ran_ms === undefined ? null : Number(r.ran_ms))
          : null;
        if (!why) continue;
        const stopped = await stopRow(this.db, r.op_id, why);
        if (stopped) Object.assign(r, { state: stopped.state, message: stopped.message, data: stopped.data });
        // 读到 new 以后、停单以前 Covey 正好回执了（stopRow 什么都没改）：重读这一行，给页面回执的结果，不给过时的 new
        else rows[i] = (await read([r.op_id]))[0] ?? r;
      }
      const nowMs: number = Date.now();
      return new Map(rows.map(({ patched, data, action, acked_at, age_ms: _age, ran_ms: _ran, picked_at, ...r }): [string, OutboxStatus] => {
        const p: OutboxStatus['patched'] | undefined = patchedOf(patched);
        const parsedData = data !== undefined && data !== null ? (typeof data === 'string' ? safeJson(data) : data) : null;
        let d: OutboxStatus['data'] | undefined;
        if (parsedData !== null) {
          if (r.kind === 'share_doc') d = shareDocResultOf(parsedData);
          else if (r.kind === 'artifact_fetch') d = artifactFetchResultOf(parsedData);
          else if (r.kind === 'im_assist') d = imAssistResultOf(parsedData);
          else if (r.kind === 'history_search') d = historySearchDataOf(parsedData);
          else if (r.kind === 'note_op') d = noteOpResultOf(parsedData);
          else if (r.kind === 'feedback_submit') d = feedbackSubmitResultOf(parsedData);
          else if (r.kind === 'plugin_op') {
            d = isSensitivePluginDataExpired(action, acked_at, nowMs) ? undefined : pluginOpResultOf(parsedData);
          } else {
            d = stepsFetchResultOf(parsedData);
          }
        }
        return [r.op_id, { ...r, ...(p ? { patched: p } : {}), ...(d ? { data: d } : {}), ...(picked_at ? { picked_at } : {}) }];
      }));
    });
  }

  async addOutbox(req: OutboxRequest): Promise<OutboxResponse> {
    const opId: string = str(req?.op_id);
    if (!OP_ID_RE.test(opId)) throw new BadRequestException('op_id 不合法');
    if (!isOutboxKind(str(req?.kind))) throw new BadRequestException('kind 不合法');
    const payload: Record<string, unknown> = obj(req.payload);
    const topicKey: string = str(req.topic_key);
    const projectKey: string = str(req.project_key);
    if (topicKey && Buffer.byteLength(topicKey, 'utf8') > 128) throw new BadRequestException('topic_key 太长');
    if (projectKey && Buffer.byteLength(projectKey, 'utf8') > 128) throw new BadRequestException('project_key 太长');
    checkOutbox(req.kind, payload, req);
    // v70：同 (topic_key, job_id) 在途去重与短时缓存复用；已结束轮复用 15 秒，在跑轮缩到 2 秒以尽快拿到最新步骤
    if (req.kind === 'steps_fetch') {
      const jobId: string = str(payload.job_id);
      const runningRow = asRows<{ n: number }>(await this.db.execute(sql`select 1 as n from turns
        where topic_key = ${topicKey} and status = 'running' and role <> 'event'
          and coalesce(data->>'job_id', '') = ${jobId}
        limit 1`))[0];
      const doneCache = runningRow ? sql`interval '2 seconds'` : sql`interval '15 seconds'`;
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where kind = 'steps_fetch' and topic_key = ${topicKey} and payload->>'job_id' = ${jobId}
          and (
            (state = 'new' and _created_at > now() - interval '20 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - ${doneCache})
          )
        order by seq desc limit 1`))[0];
      if (reuse) return this.reusedReceipt(reuse);
    }
    // v88：同一轮同一个产物同一种打开方式：在途的 20 秒内、已回执带结果的 15 秒内直接复用，不重复读文件、不重复往网页传
    if (req.kind === 'artifact_fetch') {
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where kind = 'artifact_fetch' and topic_key = ${topicKey} and payload->>'job_id' = ${str(payload.job_id)}
          and (payload - '_patched' - '_data') = ${JSON.stringify(payload)}::jsonb
          and (
            (state = 'new' and _created_at > now() - interval '20 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - interval '15 seconds')
          )
        order by seq desc limit 1`))[0];
      if (reuse) return this.reusedReceipt(reuse);
    }
    // v81：工作台与 IM 只读 plugin_op 复用 2 秒内同 (plugin_id, action, params) 的在途或刚完成记录，避免高频并发打爆平台频控。
    // 带 force_refresh 的（页面上点刷新）不复用：用户要的就是这会儿重拉一次
    if (req.kind === 'plugin_op' && isPluginReadDedupeAction(payload.action) && payload.force_refresh !== true) {
      const action: string = str(payload.action);
      const pluginId: string = str(payload.plugin_id);
      // 只看 seq 最大的 PLUGIN_READ_DEDUPE_WINDOW 条：没有命中时（大多数时候）以前要顺序扫完整张发件表（现网 9 千行约 5 ms，随表增长）
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where seq > (select coalesce(max(seq), 0) from outbox) - ${PLUGIN_READ_DEDUPE_WINDOW}
          and kind = 'plugin_op'
          and payload->>'action' = ${action}
          and payload->>'plugin_id' = ${pluginId}
          and (payload - '_patched' - '_data') = ${JSON.stringify(payload)}::jsonb
          and (
            (state = 'new' and _created_at > now() - interval '2 seconds')
            or (state = 'done' and payload->'_data' is not null and acked_at > now() - interval '2 seconds')
          )
        order by seq desc limit 1`))[0];
      if (reuse) return reuse;
    }
    // v105：同一句搜索（checkOutbox 理过的 payload 相同）在途的、30 秒内搜到了的直接复用，不让 Covey 再搜一遍。
    // 在途照 stopOf 的规矩算：Covey 取走了的在 45 秒内都还在搜；还没取走的留 2 秒余量，快作废的不复用（复用了马上就记成 expired）。
    // 索引还在建时搜到的（archive 是 building，缺归档的轮次）不复用，下一次照常让 Covey 搜
    if (req.kind === 'history_search') {
      const reuse = asRows<OutboxResponse>(await this.db.execute(sql`select seq::int as seq, op_id, state
        from outbox
        where kind = 'history_search'
          and (payload - '_patched' - '_data' - '_picked_at') = ${JSON.stringify(payload)}::jsonb
          and (
            (state = 'new' and not (payload ? '_picked_at')
              and _created_at > now() - make_interval(secs => ${(HISTORY_SEARCH_EXPIRE_MS - HISTORY_SEARCH_REUSE_SLACK_MS) / 1000}))
            or (state = 'new' and payload ? '_picked_at'
              and (payload->>'_picked_at')::timestamptz > now() - make_interval(secs => ${HISTORY_SEARCH_RUN_MS / 1000}))
            or (state = 'done' and payload->'_data' is not null and coalesce(payload->'_data'->>'archive', '') <> 'building'
              and acked_at > now() - make_interval(secs => ${HISTORY_SEARCH_REUSE_MS / 1000}))
          )
        order by seq desc limit 1`))[0];
      if (reuse) return this.reusedReceipt(reuse);
      // Covey 好一阵既没来取件也没推数据：这一单当场记成没搜成、说清原因，不让页面白等 15 秒
      const offline = await offlineNow(this.db);
      if (offline) {
        const row = asRows<OutboxResponse>(await this.db.execute(sql`insert into outbox(op_id, kind, payload, state, message, acked_at)
            values (${opId}, 'history_search', ${JSON.stringify({ ...payload, _data: offline.data })}::jsonb, 'failed', ${offline.message}, now())
            on conflict (op_id) do nothing returning seq::int as seq, op_id, state`))[0];
        if (!row) throw new ConflictException('这个操作已经发过了');
        return { ...row, message: offline.message, data: offline.data };
      }
    }
    // 敏感词脱敏已下线：旧页面还带着的 redaction 直接丢掉，不报错也不往下传
    if (req.kind === 'launch' || req.kind === 'switch') delete payload.redaction;
    // v25/v87/v100：say、launch、回答问题卡（answer）以及聊天插件发信（im_send / im_reply）共用 /api/uploads 校验与绑定
    const isImMediaWrite: boolean =
      req.kind === 'plugin_op' && (payload.action === 'im_send' || payload.action === 'im_reply');
    // 不处理、撤销和暂停自动推进的 answer 不带附件（Covey 也不看），不为它们查 uploads
    const answersWithFiles: boolean = req.kind === 'answer'
      && payload.aside !== true && payload.restore !== true && payload.hold_auto !== true;
    const takesFiles: boolean = req.kind === 'say' || req.kind === 'launch' || answersWithFiles || isImMediaWrite;
    if (takesFiles && payload.files !== undefined) {
      const files: SayFile[] = sayFiles(payload.files);
      payload.files = files;
      if (files.length) {
        const ids: string[] = files.map((f: SayFile) => f.id);
        const ok = asRows<{ n: number }>(await this.db.execute(sql`select count(*)::int as n from uploads
          where id in (${sql.join(ids.map((x: string) => sql`${x}`), sql`, `)}) and done and expires_at > now()`))[0];
        if (num(ok?.n) !== new Set(ids).size) throw new BadRequestException('有附件没传完或已过期，删掉重传');
      }
    }
    // v104：战报图只认传完、没过期的那一张，库里记的类型是 PNG、大小在上限内（checkOutbox 已把 files 理成恰好一项）
    if (req.kind === 'usage_report_dm') {
      const [file] = payload.files as SayFile[];
      const up = asRows<{ mime: string; size: number | string }>(await this.db.execute(sql`select mime, size from uploads
        where id = ${file.id} and done and expires_at > now()`))[0];
      if (!up) throw new BadRequestException('战报图没传完或已过期，重新发一次');
      if (up.mime !== 'image/png' || Number(up.size) > USAGE_REPORT_PNG_MAX_BYTES) {
        throw new BadRequestException(`战报图要是不超过 ${USAGE_REPORT_PNG_MAX_BYTES / 1024 / 1024} MB 的 PNG`);
      }
    }
    // v107：反馈的截图一次查库：每张都要传完、没过期，库里记的类型、大小和页面说的一样，是 PNG、JPEG、WebP，大小在上限内
    // （checkOutbox 已理过 files、核过张数，重复的 id 已拒收）
    if (req.kind === 'feedback_submit' && Array.isArray(payload.files) && payload.files.length) {
      const files: SayFile[] = payload.files as SayFile[];
      const ups = asRows<{ id: string; mime: string; size: number | string }>(await this.db.execute(sql`select id, mime, size
        from uploads where id in (${sql.join(files.map((f: SayFile) => sql`${f.id}`), sql`, `)}) and done and expires_at > now()`));
      const byId = new Map(ups.map((up) => [up.id, up]));
      const fits = (f: SayFile): boolean => {
        const up = byId.get(f.id);
        const size: number = Number(up?.size);
        return !!up && up.mime === f.mime && size === f.size && size > 0 && size <= FEEDBACK_LIMITS.image_bytes
          && (FEEDBACK_LIMITS.image_mimes as readonly string[]).includes(up.mime);
      };
      if (!files.every(fits)) {
        throw new BadRequestException(`截图要是传完的 PNG、JPEG 或 WebP，每张不超过 ${FEEDBACK_LIMITS.image_bytes / 1024 / 1024} MB，删掉重传`);
      }
    }
    const res = await this.db.execute(
      sql`insert into outbox(op_id, kind, topic_key, project_key, payload)
        values (${opId}, ${req.kind}, ${str(req.topic_key) || null}, ${str(req.project_key) || null},
          ${JSON.stringify(payload)}::jsonb)
        on conflict (op_id) do nothing returning seq::int as seq, op_id, state`,
    );
    const row = asRows<OutboxResponse>(res)[0];
    if (!row) throw new ConflictException('这个操作已经发过了');
    // 同进程里挂着等取件的 Covey 请求（/sync/inbox?wait=）马上取走，不用等下一次查库
    wake('inbox');
    return row;
  }

  /**
   * 按需拉取（steps_fetch、artifact_fetch）复用到已回执的旧单时，把旧单的回执和结果数据一起带回去。
   * 只回 seq、op_id、state 的话，页面看到 done 就收工，手里没有正文（产物 15 秒内再开一次报「回执缺少产物内容」）。
   * 还在途（new）的旧单照旧只回这三项，页面接着按旧 op_id 等回执。
   */
  private async reusedReceipt(row: OutboxResponse): Promise<OutboxResponse> {
    if (row.state !== 'done') return row;
    const status: OutboxStatus = await this.outboxStatus(row.op_id);
    return {
      seq: row.seq,
      op_id: row.op_id,
      state: status.state,
      message: status.message,
      ...(status.patched ? { patched: status.patched } : {}),
      ...(status.data ? { data: status.data } : {}),
    };
  }

  /** v105：搜到了的 history_search 对上网页库（workbench.history-search.ts annotate）；别的原样 */
  private async annotated(status: OutboxStatus): Promise<OutboxStatus> {
    if (status.kind !== 'history_search' || status.state !== 'done' || !status.data || !('groups' in status.data)) return status;
    return { ...status, data: await annotate(this.db, status.data as HistorySearchResult) };
  }

  /**
   * 建单并在只读 plugin_op 带 waitMs > 0 时原地等回执一跳直返，省去前端二次 GET /api/outbox/:opId 往返。
   * 写操作或非 plugin_op 忽略 waitMs 立即返回建单结果；等满超时仍未 ack 时返回 state='new' 由前端无缝续轮询。
   */
  async addOutboxAndWait(
    req: OutboxRequest,
    waitMs = 0,
    aborted: () => boolean = () => false,
  ): Promise<OutboxResponse> {
    const created: OutboxResponse = await this.addOutbox(req);
    const action: unknown = (req?.payload as Record<string, unknown> | undefined)?.action;
    const waits: boolean = (req?.kind === 'plugin_op' && isPluginReadAction(action)) || req?.kind === 'history_search'
      || req?.kind === 'feedback_submit';
    if (waitMs <= 0 || !waits || (created.state !== 'new' && created.state !== 'done')) {
      return created;
    }
    // 复用到已回执的旧单时 addOutbox 已经带回结果（reusedReceipt，搜索的已对上网页库），不再查一遍
    if (created.state === 'done' && created.data !== undefined) return { ...created, waited: true };
    // 刚建（或复用到还在途）的单是 new：第一次查库一定还是 new，直接挂着等 Covey 的回执叫醒，省一次查库和攒批的 15 毫秒
    const status: OutboxStatus = await this.outboxStatus(
      created.op_id,
      created.state === 'new' ? waitMs : 0,
      aborted,
      created.state === 'new' ? { op_id: created.op_id, state: 'new', message: '' } as OutboxStatus : null,
    );
    return {
      seq: created.seq,
      op_id: created.op_id,
      state: status.state,
      message: status.message,
      ...(status.patched ? { patched: status.patched } : {}),
      ...(status.data ? { data: status.data } : {}),
      ...(status.picked_at ? { picked_at: status.picked_at } : {}),
      waited: true,
    };
  }

  /**
   * 一条发件的结果（页面按 op_id 问）。waitMs > 0（?wait=<秒>）：它还是 new 就挂着，每 100 毫秒查一次库
   * （同进程里 Covey 回执会提前叫醒），最多等 waitMs 毫秒，不是 new 了马上返回；没有这条发件仍是 404。不带 wait 和以前一样。
   */
  async outboxStatus(
    opId: string,
    waitMs = 0,
    aborted: () => boolean = () => false,
    pending: OutboxStatus | null = null,
  ): Promise<OutboxStatus> {
    let last: OutboxStatus | null = pending;
    // pending：调用方刚知道它还是 new（建单时），第一次不查库，直接挂着等
    let skip: boolean = pending !== null && waitMs > 0;
    const read = async (): Promise<OutboxStatus> => {
      const row: OutboxStatus | undefined = await this.acks.get(opId);
      if (!row) throw new NotFoundException('没有这条发件');
      last = row;
      return row;
    };
    const status: OutboxStatus = await waitFor<OutboxStatus>(
      'ack',
      waitMs,
      OUTBOX_STEP_MS,
      async () => {
        if (skip) {
          skip = false;
          return null;
        }
        const row: OutboxStatus = await read();
        return row.state === 'new' ? null : row;
      },
      () => last as unknown as OutboxStatus,
      aborted,
    );
    return this.annotated(status);
  }
}
