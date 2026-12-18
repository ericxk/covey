/**
 * 插件面板槽（数据约定 v110，docs/web.md）：Covey 推来的面板事件（panel_events 表）和每个面板装配好的单包（panel_bundles 表）。
 *
 * 前半是纯校验：同步条目 panel_event 的两种 key（事件 `<话题>:<插件>:<面板>:<seq>`、单包 `bundle:<插件>:<面板>`），say 的
 * panel_origin，plugin_op 的 panel_call，话题上的 panel_refs 和轮次上的 panel_origin 的白名单投影。形状不对的条目不写库、记在日志里，
 * 不拖累同一批的别的条目。
 *
 * 后半 PanelStore 读写两张表：同步写入（workbench.sync.service.ts）、快照与长轮询和单包（workbench.controller.ts 的四个使用者接口）。
 * 表还没建（妙搭要跑 migrations/20261218-panel-events.sql；自托管启动时自己建）：写入跳过并让 upsert 回 panel_events_missing，
 * 读回 null（接口回 404）；发现没建以后 RETRY_MS 内不再查，过了再试，迁移跑完不用重启服务。单测在 scripts/panels.test.mjs。
 */
import { createHash } from 'crypto';
import { Logger } from '@nestjs/common';
import { sql } from 'drizzle-orm';
import {
  PANEL_ACTION_RE,
  PANEL_BUNDLE_MAX_BYTES,
  PANEL_CALL_ARGS_MAX_BYTES,
  PANEL_EVENT_INLINE_MAX_BYTES,
  PANEL_EVENT_KINDS,
  PANEL_EVENTS_KEPT,
  PANEL_EVENTS_KEPT_DAYS,
  PANEL_ID_RE,
  PANEL_POLL_EVENTS,
  PANEL_KPI_KEY_MAX_CHARS,
  PANEL_KPI_VALUE_MAX_CHARS,
  PANEL_READ_TOOLS_MAX,
  PANEL_REFS_MAX,
  PANEL_STRUCTURED_MAX_BYTES,
  PANEL_SUMMARY_KPIS_MAX,
  PANEL_SUMMARY_MAX_CHARS,
  PANEL_SUMMARY_TONES,
  PANEL_TOOL_RE,
  PLUGIN_ID_RE,
  type PanelBundleResponse,
  type PanelEvent,
  type PanelEventKind,
  type PanelEventSummary,
  type PanelEventsPollResponse,
  type PanelPayloadRef,
  type PanelRefSummary,
  type PanelSnapshotResponse,
  type PanelSummaryKpi,
  type PanelSummaryTone,
  type SayPanelOrigin,
  type SyncItem,
  type TurnPanelOrigin,
} from '@shared/api.interface';
import type { Executes } from './workbench.guard';
import { asRows, isObj, missingTable, num, obj, str } from './workbench.util';
import { waitForResult } from './workbench.wake';

/** 话题 key：Covey 的话题号（hex）或测试里的短名；不许冒号，事件 key 才拆得开 */
const TOPIC_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/u;
const UPLOAD_ID_RE = /^[0-9a-f]{32}$/u;
const SHA256_RE = /^[0-9a-f]{64}$/u;
const PROPOSAL_ID_RE = /^[A-Za-z0-9_-]{1,64}$/u;
const VERSION_RE = /^[0-9A-Za-z][0-9A-Za-z.+_-]{0,63}$/u;
const PHASES = ['call', 'progress', 'result', 'error', 'event', 'state'] as const;
const TURN_KEY_MAX = 128;
const ID_FIELD_MAX = 64;
const TOOL_MAX = 128;
const TITLE_MAX = 64;
const MAX_JSON_DEPTH = 32;
/** 事件里 payload 之外的字段（话题、工具名、摘要）留出的余量：整条事件序列化后不超过内联上限加这么多 */
const EVENT_HEAD_BYTES = 8 * 1024;
/** 上传分片通道一个文件的上限（workbench.uploads.service.ts，UPLOAD_MAX_BYTES） */
const PAYLOAD_REF_MAX_BYTES = 20 * 1024 * 1024;
const MAX_TS_MS = 9_999_999_999_999;
const DAY_MS = 24 * 3600 * 1000;
const RETRY_MS = 10 * 60_000;
const SWEEP_MS = 3600 * 1000;
/** 长轮询挂着时多久查一次库（毫秒）：同一进程里写进事件会 wake('panel_event') 提前叫醒，这只是给多实例兜底 */
const POLL_STEP_MS = 500;
/** 插件中心推的插件状态（PLUGIN_RUN_STATUSES）里，快照的 backend_status 认的那几种；别的（starting、error、incompatible）当 unknown */
const BACKEND_STATUSES = ['running', 'stopped', 'needs_setup', 'error_paused', 'disabled'] as const;

const chars = (v: string): number => Array.from(v).length;
/** 超长的字截到 n 字、末尾补省略号（白名单投影的地方用：看得出被截过） */
function clip(v: string, n: number): string {
  const all: string[] = Array.from(v);
  return all.length <= n ? v : `${all.slice(0, n - 1).join('')}…`;
}
const utf8Bytes = (v: string): number => Buffer.byteLength(v, 'utf8');
const isPosInt = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v > 0;

/** 递归检测任意 JSON 结构里是否藏有真实 NUL 字节（PostgreSQL text/jsonb 无法写入）或嵌套超过上限；不误杀字面量 "\\u0000" */
function hasNulOrDeep(v: unknown, depth = 0): boolean {
  if (depth > MAX_JSON_DEPTH) return true;
  if (typeof v === 'string') return v.includes('\0');
  if (!v || typeof v !== 'object') return false;
  if (Array.isArray(v)) return v.some((x: unknown) => hasNulOrDeep(x, depth + 1));
  for (const [k, val] of Object.entries(v as Record<string, unknown>)) {
    if (k.includes('\0') || hasNulOrDeep(val, depth + 1)) return true;
  }
  return false;
}

/* ---------- 同步条目 ---------- */

export type PanelKey =
  | { kind: 'event'; topic_key: string; plugin_id: string; panel_id: string; seq: number }
  | { kind: 'bundle'; plugin_id: string; panel_id: string };

/** panel_event 条目的 key：事件 `<话题>:<插件>:<面板>:<seq>` 或单包 `bundle:<插件>:<面板>`；别的形状回 null */
export function panelKeyOf(key: string): PanelKey | null {
  const parts: string[] = key.split(':');
  if (parts.length === 3 && parts[0] === 'bundle') {
    const [, plugin_id, panel_id] = parts;
    return PLUGIN_ID_RE.test(plugin_id) && PANEL_ID_RE.test(panel_id) ? { kind: 'bundle', plugin_id, panel_id } : null;
  }
  if (parts.length !== 4) return null;
  const [topic_key, plugin_id, panel_id, rawSeq] = parts;
  if (!TOPIC_RE.test(topic_key) || !PLUGIN_ID_RE.test(plugin_id) || !PANEL_ID_RE.test(panel_id) || !/^[1-9]\d{0,15}$/u.test(rawSeq)) {
    return null;
  }
  const seq: number = Number(rawSeq);
  return Number.isSafeInteger(seq) ? { kind: 'event', topic_key, plugin_id, panel_id, seq } : null;
}

function summaryOf(raw: unknown): PanelEventSummary | string | undefined {
  if (raw === undefined) return undefined;
  if (!isObj(raw)) return 'summary 要是对象';
  const o = obj(raw);
  const out: PanelEventSummary = {};
  if (o.text !== undefined) {
    if (typeof o.text !== 'string' || o.text.includes('\0') || chars(o.text) > PANEL_SUMMARY_MAX_CHARS) {
      return `summary.text 要是不含 \\0 且不超过 ${PANEL_SUMMARY_MAX_CHARS} 字的字符串`;
    }
    if (o.text) out.text = o.text;
  }
  if (o.kpis !== undefined) {
    if (!Array.isArray(o.kpis) || o.kpis.length > PANEL_SUMMARY_KPIS_MAX) return `summary.kpis 最多 ${PANEL_SUMMARY_KPIS_MAX} 项`;
    const kpis: PanelSummaryKpi[] = [];
    for (const each of o.kpis) {
      const k = obj(each);
      if (typeof k.k !== 'string' || typeof k.v !== 'string' || !k.k || !k.v || k.k.includes('\0') || k.v.includes('\0')) {
        return 'summary.kpis 每项要有非空且不含 \\0 的 k、v';
      }
      if (chars(k.k) > PANEL_KPI_KEY_MAX_CHARS || chars(k.v) > PANEL_KPI_VALUE_MAX_CHARS) return 'summary.kpis 的字太长';
      const kpi: PanelSummaryKpi = { k: k.k, v: k.v };
      if (k.tone !== undefined) {
        if (!(PANEL_SUMMARY_TONES as readonly unknown[]).includes(k.tone)) return 'summary.kpis 的 tone 不认识';
        kpi.tone = k.tone as PanelSummaryTone;
      }
      kpis.push(kpi);
    }
    if (kpis.length) out.kpis = kpis;
  }
  if (o.attention !== undefined) {
    if (typeof o.attention !== 'boolean') return 'summary.attention 要是布尔';
    out.attention = o.attention;
  }
  return out;
}

function payloadRefOf(raw: unknown): PanelPayloadRef | string {
  const o = obj(raw);
  if (!isObj(raw) || !UPLOAD_ID_RE.test(str(o.upload_id)) || !SHA256_RE.test(str(o.sha256))) return 'payload_ref 要有 upload_id、sha256';
  if (!isPosInt(o.bytes) || o.bytes > PAYLOAD_REF_MAX_BYTES) return 'payload_ref.bytes 不对';
  return { upload_id: str(o.upload_id), bytes: o.bytes, sha256: str(o.sha256) };
}

/** 一条事件（key 已经过 panelKeyOf）：data 里的话题、插件、面板、seq 要和 key 一样，只留约定里的字段；不对回原因 */
export function panelEventOf(key: Extract<PanelKey, { kind: 'event' }>, data: unknown): PanelEvent | string {
  if (!isObj(data)) return 'data 要是对象';
  const d = obj(data);
  if (d.topic_key !== key.topic_key || d.plugin_id !== key.plugin_id || d.panel_id !== key.panel_id || d.seq !== key.seq) {
    return 'data 的 topic_key、plugin_id、panel_id、seq 要和 key 一样';
  }
  if (!(PANEL_EVENT_KINDS as readonly unknown[]).includes(d.kind)) return 'kind 不认识';
  if (!isPosInt(d.ts) || d.ts > MAX_TS_MS) return 'ts 要是毫秒时刻';
  const event: PanelEvent = {
    topic_key: key.topic_key, plugin_id: key.plugin_id, panel_id: key.panel_id, seq: key.seq, kind: d.kind as PanelEventKind, ts: d.ts,
  };
  for (const [name, max] of [['turn_key', TURN_KEY_MAX], ['job_id', ID_FIELD_MAX], ['call_id', ID_FIELD_MAX], ['tool', TOOL_MAX]] as const) {
    const v: unknown = d[name];
    if (v === undefined || v === '') continue;
    if (typeof v !== 'string' || v.length > max || v.includes('\0')) return `${name} 要是不超过 ${max} 字的字符串`;
    event[name] = v;
  }
  if (d.phase !== undefined && d.phase !== '') {
    if (!(PHASES as readonly unknown[]).includes(d.phase)) return 'phase 不认识';
    event.phase = str(d.phase);
  }
  if (d.payload !== undefined && d.payload_ref !== undefined) return 'payload 和 payload_ref 只能有一个';
  if (d.payload !== undefined) {
    if (!isObj(d.payload)) return 'payload 要是对象';
    if (hasNulOrDeep(d.payload)) return 'payload 不能带 \\0 或嵌套过深';
    event.payload = obj(d.payload);
  }
  if (d.payload_ref !== undefined) {
    const ref = payloadRefOf(d.payload_ref);
    if (typeof ref === 'string') return ref;
    event.payload_ref = ref;
  }
  for (const name of ['truncated', 'auto_open'] as const) {
    if (d[name] === undefined) continue;
    if (typeof d[name] !== 'boolean') return `${name} 要是布尔`;
    if (d[name]) event[name] = true;
  }
  const summary = summaryOf(d.summary);
  if (typeof summary === 'string') return summary;
  if (summary && Object.keys(summary).length) event.summary = summary;
  if (utf8Bytes(JSON.stringify(event)) > PANEL_EVENT_INLINE_MAX_BYTES + EVENT_HEAD_BYTES) {
    return `事件超过 ${PANEL_EVENT_INLINE_MAX_BYTES} 字节，要先分片上传、只带 payload_ref`;
  }
  return event;
}

/** 一个面板的单包（key 已经过 panelKeyOf）：sha256 要对得上 html 的 UTF-8 字节，不超过 PANEL_BUNDLE_MAX_BYTES */
export function panelBundleOf(key: Extract<PanelKey, { kind: 'bundle' }>, data: unknown): PanelBundleResponse | string {
  if (!isObj(data)) return 'data 要是对象';
  const d = obj(data);
  if (typeof d.html !== 'string' || !d.html || d.html.includes('\0')) return 'html 要是非空且不含 \\0 的字符串';
  const bytes: number = utf8Bytes(d.html);
  if (bytes > PANEL_BUNDLE_MAX_BYTES) return `单包 ${bytes} 字节，超过 ${PANEL_BUNDLE_MAX_BYTES}`;
  if (d.bytes !== bytes) return 'bytes 和 html 的字节数对不上';
  const sha: string = str(d.sha256);
  if (!SHA256_RE.test(sha) || createHash('sha256').update(d.html, 'utf8').digest('hex') !== sha) return 'sha256 和 html 对不上';
  const version: string = str(d.version);
  if (version && !VERSION_RE.test(version)) return 'version 不对';
  return { plugin_id: key.plugin_id, panel_id: key.panel_id, sha256: sha, bytes, version, html: d.html };
}

/* ---------- 快照与轮次上的投影 ---------- */

/** 话题的 panel_refs（topics.data 里 Covey 写的）理成页面要的形状：最多 PANEL_REFS_MAX 个，长的字截短补省略号，形状不对的项不要 */
export function panelRefsOf(raw: unknown): PanelRefSummary[] | undefined {
  if (!Array.isArray(raw)) return undefined;
  const out: PanelRefSummary[] = [];
  for (const each of raw) {
    if (out.length >= PANEL_REFS_MAX) break;
    const o = obj(each);
    const plugin_id: string = str(o.plugin_id);
    const panel_id: string = str(o.panel_id);
    const sha: string = str(o.bundle_sha256);
    if (!PLUGIN_ID_RE.test(plugin_id) || !PANEL_ID_RE.test(panel_id) || (sha && !SHA256_RE.test(sha))) continue;
    const ref: PanelRefSummary = {
      plugin_id,
      panel_id,
      title: clip(str(o.title) || panel_id, TITLE_MAX),
      bundle_sha256: sha,
      last_seq: Number.isSafeInteger(o.last_seq) && num(o.last_seq) > 0 ? num(o.last_seq) : 0,
      updated_at: Number.isSafeInteger(o.updated_at) && num(o.updated_at) > 0 ? num(o.updated_at) : 0,
    };
    const turn: string = str(o.turn_key);
    if (turn && turn.length <= TURN_KEY_MAX) ref.turn_key = turn;
    if (o.attention === true) ref.attention = true;
    const summary: string = str(o.summary);
    if (summary) ref.summary = clip(summary, PANEL_SUMMARY_MAX_CHARS);
    if (Array.isArray(o.read_tools)) {
      const tools: string[] = o.read_tools.filter((t: unknown): t is string => typeof t === 'string' && PANEL_TOOL_RE.test(t));
      if (tools.length) ref.read_tools = tools.slice(0, PANEL_READ_TOOLS_MAX);
    }
    out.push(ref);
  }
  return out.length ? out : undefined;
}

/** 轮次 data 里 Covey 写的 panel_origin（app/web/web_collect.py）理成 TurnPanelOrigin；不对就当没有 */
export function turnPanelOriginOf(raw: unknown): TurnPanelOrigin | undefined {
  if (!isObj(raw)) return undefined;
  const o = obj(raw);
  const plugin_id: string = str(o.plugin_id);
  const panel_id: string = str(o.panel_id);
  const action: string = str(o.action);
  if (!PLUGIN_ID_RE.test(plugin_id) || !PANEL_ID_RE.test(panel_id) || !PANEL_ACTION_RE.test(action)) return undefined;
  return { plugin_id, panel_id, panel_title: clip(str(o.panel_title) || panel_id, TITLE_MAX), action };
}

/* ---------- 发件 ---------- */

const ORIGIN_KEYS = ['plugin_id', 'panel_id', 'panel_title', 'action', 'proposal_id', 'turn_key', 'structured'];
/** say 带 panel_origin 时不能同时带的字段：面板动作只发给它所在的这一个话题，不转给别人、不指定任务插队、不拉协作、不带附件 */
export const PANEL_SAY_EXCLUSIVE = ['room', 'to', 'target_room', 'target_job_id', 'integrator', 'quote', 'files', 'reuse_images', 'from_activity'];

/** say 的 panel_origin：只认约定里的键，structured 是对象、序列化后不超过 PANEL_STRUCTURED_MAX_BYTES、不带 \0 */
export function sayPanelOriginShape(raw: unknown): SayPanelOrigin | { error: string } {
  if (!isObj(raw)) return { error: 'panel_origin 要是对象' };
  const o = obj(raw);
  const extra: string[] = Object.keys(o).filter((k) => !ORIGIN_KEYS.includes(k));
  if (extra.length) return { error: `panel_origin 不认识 ${extra.join('、')}` };
  if (!PLUGIN_ID_RE.test(str(o.plugin_id)) || !PANEL_ID_RE.test(str(o.panel_id))) return { error: 'panel_origin 的 plugin_id、panel_id 不合法' };
  if (!PANEL_ACTION_RE.test(str(o.action))) return { error: 'panel_origin.action 不合法' };
  const out: SayPanelOrigin = { plugin_id: str(o.plugin_id), panel_id: str(o.panel_id), action: str(o.action) };
  if (o.panel_title !== undefined) {
    if (typeof o.panel_title !== 'string' || o.panel_title.includes('\0') || chars(o.panel_title) > TITLE_MAX) {
      return { error: `panel_origin.panel_title 最多 ${TITLE_MAX} 字且不能带 \\0` };
    }
    if (o.panel_title) out.panel_title = o.panel_title;
  }
  if (o.proposal_id !== undefined) {
    if (!PROPOSAL_ID_RE.test(str(o.proposal_id))) return { error: 'panel_origin.proposal_id 不合法' };
    out.proposal_id = str(o.proposal_id);
  }
  if (o.turn_key !== undefined) {
    if (typeof o.turn_key !== 'string' || o.turn_key.length > TURN_KEY_MAX || o.turn_key.includes('\0')) return { error: 'panel_origin.turn_key 不合法' };
    if (o.turn_key) out.turn_key = o.turn_key;
  }
  if (o.structured !== undefined) {
    if (!isObj(o.structured)) return { error: 'panel_origin.structured 要是对象' };
    if (hasNulOrDeep(o.structured)) return { error: 'panel_origin.structured 不能带 \\0 或嵌套过深' };
    const text: string = JSON.stringify(o.structured);
    if (utf8Bytes(text) > PANEL_STRUCTURED_MAX_BYTES) return { error: `panel_origin.structured 超过 ${PANEL_STRUCTURED_MAX_BYTES} 字节` };
    out.structured = obj(o.structured);
  }
  return out;
}

/** plugin_op 的 panel_call：哪个面板调它的哪个只读工具；args 序列化后不超过 PANEL_CALL_ARGS_MAX_BYTES 且不含 \0。话题由发件的 topic_key 给 */
export function panelCallShape(payload: Record<string, unknown>): { plugin_id: string; panel_id: string; tool: string; args: Record<string, unknown> } | { error: string } {
  const extra: string[] = Object.keys(payload).filter((k) => !['action', 'plugin_id', 'panel_id', 'tool', 'args'].includes(k));
  if (extra.length) return { error: `plugin_op(panel_call) 不认识 ${extra.join('、')}` };
  if (!PLUGIN_ID_RE.test(str(payload.plugin_id)) || !PANEL_ID_RE.test(str(payload.panel_id))) return { error: 'panel_call 的 plugin_id、panel_id 不合法' };
  if (!PANEL_TOOL_RE.test(str(payload.tool))) return { error: 'panel_call 的 tool 不合法' };
  if (payload.args !== undefined && !isObj(payload.args)) return { error: 'panel_call 的 args 要是对象' };
  const args: Record<string, unknown> = obj(payload.args);
  if (hasNulOrDeep(args)) return { error: 'panel_call 的 args 不能带 \\0 或嵌套过深' };
  if (utf8Bytes(JSON.stringify(args)) > PANEL_CALL_ARGS_MAX_BYTES) return { error: `panel_call 的 args 超过 ${PANEL_CALL_ARGS_MAX_BYTES} 字节` };
  return { plugin_id: str(payload.plugin_id), panel_id: str(payload.panel_id), tool: str(payload.tool), args };
}

/** 页面路由里的话题、插件、面板：不对就回 null（接口回 400） */
export function panelRouteOf(topic: string, plugin: string, panel: string): { topic_key: string; plugin_id: string; panel_id: string } | null {
  if (topic && !TOPIC_RE.test(topic)) return null;
  if (!PLUGIN_ID_RE.test(plugin) || !PANEL_ID_RE.test(panel)) return null;
  return { topic_key: topic, plugin_id: plugin, panel_id: panel };
}

/* ---------- 两张表的读写 ---------- */

interface EventRow {
  seq: number | string;
  data: unknown;
}

export type PanelRoute = { topic_key: string; plugin_id: string; panel_id: string };
export type PanelStreamMode = 'sse' | 'long_poll';

export interface PanelWindow {
  /** 这个面板库里最新的 seq（一条都没有是 0） */
  last: number;
  /** 库里留着的最早的 seq */
  first: number;
}

export class PanelStore {
  private readonly logger = new Logger('PanelStore');
  private readonly db: Executes;
  /** 发现表没建的时刻（毫秒，0 是没发现过）；日志只记第一次 */
  private missingAt = 0;
  private missingLogged = false;
  private sweptAt = 0;
  private sweeping = false;

  constructor(db: Executes) {
    this.db = db;
  }

  /** 表没建、RETRY_MS 内不再试 */
  skipped(): boolean {
    return this.missingAt > 0 && Date.now() - this.missingAt < RETRY_MS;
  }

  private markMissing(): void {
    this.missingAt = Date.now();
    if (this.missingLogged) return;
    this.missingLogged = true;
    this.logger.warn('panel_events / panel_bundles 表还没建：面板条目先跳过，隔 10 分钟再试（妙搭跑 migrations/20261218-panel-events.sql，自托管重启自动建）');
  }

  /** 表没建时记下、回 fallback；别的错照抛 */
  private async guarded<T>(fallback: T, run: () => Promise<T>): Promise<T> {
    if (this.skipped()) return fallback;
    try {
      return await run();
    } catch (e) {
      if (!missingTable(e)) throw e;
      this.markMissing();
      return fallback;
    }
  }

  /** 一批 panel_event 条目：事件写进 panel_events（同一个 seq 再来就覆盖：Covey 重启后补推最近几条）、单包写进 panel_bundles；
   *  形状不对的跳过并记日志。回写了几条，以及写过事件的面板（调用方叫醒等着的长轮询） */
  async write(items: SyncItem[]): Promise<{ n: number; touched: boolean }> {
    const events: PanelEvent[] = [];
    const bundles: PanelBundleResponse[] = [];
    for (const it of items) {
      const key: PanelKey | null = panelKeyOf(it.key);
      const got = key === null ? 'key 不对' : key.kind === 'event' ? panelEventOf(key, it.data) : panelBundleOf(key, it.data);
      if (typeof got === 'string') {
        this.logger.warn(`面板条目 ${it.key.slice(0, 200)} 没写：${got}`);
        continue;
      }
      if (key?.kind === 'event') events.push(got as PanelEvent);
      else bundles.push(got as PanelBundleResponse);
    }
    if (!events.length && !bundles.length) return { n: 0, touched: false };
    return this.guarded({ n: 0, touched: false }, async () => {
      let n = 0;
      if (events.length) {
        const rows: string = JSON.stringify(events.map((e: PanelEvent) => ({
          topic_key: e.topic_key, plugin_id: e.plugin_id, panel_id: e.panel_id, seq: e.seq, ts: e.ts,
          turn_key: e.turn_key ?? '', kind: e.kind, data: e,
        })));
        n += asRows<{ n: number }>(await this.db.execute(sql`
          insert into panel_events(topic_key, plugin_id, panel_id, seq, ts, turn_key, kind, data)
          select x.topic_key, x.plugin_id, x.panel_id, x.seq, x.ts, x.turn_key, x.kind, x.data
          from jsonb_to_recordset(${rows}::jsonb) as x(topic_key varchar, plugin_id varchar, panel_id varchar, seq bigint, ts bigint, turn_key varchar, kind varchar, data jsonb)
          on conflict (topic_key, plugin_id, panel_id, seq) do update set
            ts = excluded.ts, turn_key = excluded.turn_key, kind = excluded.kind, data = excluded.data, _updated_at = now()
          returning 1 as n`)).length;
        await this.trim(events);
      }
      for (const b of bundles) {
        await this.db.execute(sql`
          insert into panel_bundles(plugin_id, panel_id, sha256, bytes, version, html)
          values (${b.plugin_id}, ${b.panel_id}, ${b.sha256}, ${b.bytes}, ${b.version}, ${b.html})
          on conflict (plugin_id, panel_id) do update set
            sha256 = excluded.sha256, bytes = excluded.bytes, version = excluded.version, html = excluded.html, _updated_at = now()
          where panel_bundles.sha256 <> excluded.sha256 or panel_bundles.version <> excluded.version`);
      }
      // 单包和库里的一样时不改那一行（不回行），也算收下了
      return { n: n + bundles.length, touched: events.length > 0 };
    });
  }

  /** 每个刚写过的面板按条数只留最近 PANEL_EVENTS_KEPT 条（跳号也不少留） */
  private async trim(events: PanelEvent[]): Promise<void> {
    const newest = new Map<string, PanelEvent>();
    for (const e of events) {
      const k = `${e.topic_key}:${e.plugin_id}:${e.panel_id}`;
      const had: PanelEvent | undefined = newest.get(k);
      if (!had || had.seq < e.seq) newest.set(k, e);
    }
    for (const e of newest.values()) {
      await this.db.execute(sql`
        delete from panel_events where topic_key = ${e.topic_key} and plugin_id = ${e.plugin_id} and panel_id = ${e.panel_id}
          and seq < coalesce((
            select seq from panel_events
            where topic_key = ${e.topic_key} and plugin_id = ${e.plugin_id} and panel_id = ${e.panel_id}
            order by seq desc offset ${PANEL_EVENTS_KEPT - 1} limit 1
          ), 0)`);
    }
  }

  /** 删一个条目（Covey 删单包：插件停用或卸载了）；回删了几行 */
  async remove(key: string): Promise<number> {
    const k: PanelKey | null = panelKeyOf(key);
    if (k === null) return 0;
    return this.guarded(0, async () => {
      const q = k.kind === 'bundle'
        ? sql`delete from panel_bundles where plugin_id = ${k.plugin_id} and panel_id = ${k.panel_id} returning 1 as n`
        : sql`delete from panel_events where topic_key = ${k.topic_key} and plugin_id = ${k.plugin_id} and panel_id = ${k.panel_id} and seq = ${k.seq} returning 1 as n`;
      return asRows<{ n: number }>(await this.db.execute(q)).length;
    });
  }

  /** 删除话题时联动清掉该话题留下的 panel_events 孤儿行；表没建时忽略 */
  async removeTopic(topic: string): Promise<void> {
    await this.guarded(undefined, async () => {
      await this.db.execute(sql`delete from panel_events where topic_key = ${topic}`);
    });
  }

  /** 清掉 PANEL_EVENTS_KEPT_DAYS 天前的事件；SWEEP_MS 内只清一次，同时只清一个 */
  async sweep(): Promise<void> {
    const now: number = Date.now();
    if (this.sweeping || now - this.sweptAt < SWEEP_MS || this.skipped()) return;
    this.sweeping = true;
    this.sweptAt = now;
    try {
      await this.guarded(undefined, async () => {
        await this.db.execute(sql`delete from panel_events where ts < ${now - PANEL_EVENTS_KEPT_DAYS * DAY_MS}`);
      });
    } catch (e) {
      this.logger.warn(`清旧的面板事件失败：${String((e as Error)?.message ?? e).slice(0, 200)}`);
    } finally {
      this.sweeping = false;
    }
  }

  /** 这个面板库里留着的 seq 范围；表没建回 null */
  async window(topic: string, plugin: string, panel: string): Promise<PanelWindow | null> {
    return this.guarded(null, async () => {
      const [row] = asRows<{ last: number | string | null; first: number | string | null }>(await this.db.execute(sql`
        select max(seq) as last, min(seq) as first from panel_events
        where topic_key = ${topic} and plugin_id = ${plugin} and panel_id = ${panel}`));
      return { last: num(Number(row?.last ?? 0)), first: num(Number(row?.first ?? 0)) };
    });
  }

  /** 快照用的分页查询：多查 1 条以准确判断是否还有更早事件（带 turn 过滤时不误标 truncated）；表没建回 null */
  private async recentPage(topic: string, plugin: string, panel: string, limit: number, turn: string): Promise<{ events: PanelEvent[]; hasMore: boolean } | null> {
    return this.guarded(null, async () => {
      const byTurn = turn ? sql` and turn_key = ${turn}` : sql``;
      const fetched: EventRow[] = asRows<EventRow>(await this.db.execute(sql`
        select seq, data from panel_events where topic_key = ${topic} and plugin_id = ${plugin} and panel_id = ${panel}${byTurn}
        order by seq desc limit ${limit + 1}`));
      const hasMore: boolean = fetched.length > limit;
      const rows: EventRow[] = hasMore ? fetched.slice(0, limit) : fetched;
      if (turn) {
        const state: EventRow[] = asRows<EventRow>(await this.db.execute(sql`
          select seq, data from panel_events where topic_key = ${topic} and plugin_id = ${plugin} and panel_id = ${panel} and kind = 'panel_state'
          order by seq desc limit 1`));
        if (state.length && !rows.some((r: EventRow) => Number(r.seq) === Number(state[0].seq))) rows.push(state[0]);
      }
      const events: PanelEvent[] = rows.sort((a: EventRow, b: EventRow) => Number(a.seq) - Number(b.seq)).map((r: EventRow) => obj(r.data) as unknown as PanelEvent);
      return { events, hasMore };
    });
  }

  /** 快照：最近 limit 条，按 seq 从旧到新；带 turn 时给这一轮的最近 limit 条，再补上整个面板最新的一条 panel_state
   *  （面板的全量状态不一定是这一轮发的）。表没建回 null */
  async recent(topic: string, plugin: string, panel: string, limit: number, turn: string): Promise<PanelEvent[] | null> {
    const page = await this.recentPage(topic, plugin, panel, limit, turn);
    return page ? page.events : null;
  }

  /** after 之后的事件，按 seq 从旧到新，最多 limit 条（带 turn 只给这一轮的）；表没建回 null */
  async after(topic: string, plugin: string, panel: string, after: number, limit: number, turn: string): Promise<PanelEvent[] | null> {
    return this.guarded(null, async () => {
      const byTurn = turn ? sql` and turn_key = ${turn}` : sql``;
      const rows: EventRow[] = asRows<EventRow>(await this.db.execute(sql`
        select seq, data from panel_events where topic_key = ${topic} and plugin_id = ${plugin} and panel_id = ${panel} and seq > ${after}${byTurn}
        order by seq asc limit ${limit}`));
      return rows.map((r: EventRow) => obj(r.data) as unknown as PanelEvent);
    });
  }

  /** 一个面板当前的单包；没有或表没建回 null */
  async bundle(plugin: string, panel: string): Promise<PanelBundleResponse | null> {
    return this.guarded(null, async () => {
      const [row] = asRows<{ sha256: string; bytes: number | string; version: string; html: string }>(await this.db.execute(sql`
        select sha256, bytes, version, html from panel_bundles where plugin_id = ${plugin} and panel_id = ${panel}`));
      if (!row) return null;
      return { plugin_id: plugin, panel_id: panel, sha256: str(row.sha256), bytes: num(Number(row.bytes)), version: str(row.version), html: str(row.html) };
    });
  }

  /** 话题上 Covey 写的这个面板的索引项（topics.data.panel_refs）；话题不在回 undefined，在但没有这个面板回 null */
  private async refOf(r: PanelRoute): Promise<PanelRefSummary | null | undefined> {
    const [row] = asRows<{ refs: unknown }>(await this.db.execute(sql`select t.data->'panel_refs' as refs from topics t where t.key = ${r.topic_key}`));
    if (!row) return undefined;
    return (panelRefsOf(row.refs) ?? []).find((x: PanelRefSummary) => x.plugin_id === r.plugin_id && x.panel_id === r.panel_id) ?? null;
  }

  /** 插件中心（sync_state 的 plugin:index）里这个插件现在的状态 */
  private async backendStatus(plugin: string): Promise<PanelSnapshotResponse['backend_status']> {
    const [row] = asRows<{ value: unknown }>(await this.db.execute(sql`select value from sync_state where name = ${'plugin:index'}`));
    const item = (Array.isArray(obj(row?.value).items) ? (obj(row?.value).items as unknown[]) : []).map(obj).find((x) => x.id === plugin);
    const status: unknown = item?.status;
    return (BACKEND_STATUSES as readonly unknown[]).includes(status) ? (status as PanelSnapshotResponse['backend_status']) : 'unknown';
  }

  /** 冷打开、切话题、重连补洞的快照。话题上没有这个面板、库里也没有它的事件，或表没建：回 null（接口回 404） */
  async snapshot(r: PanelRoute, turn: string, limit: number, mode: PanelStreamMode): Promise<PanelSnapshotResponse | null> {
    const win: PanelWindow | null = await this.window(r.topic_key, r.plugin_id, r.panel_id);
    if (win === null) return null;
    const ref = await this.refOf(r);
    if (ref === undefined || (ref === null && win.last === 0)) return null;
    const page = await this.recentPage(r.topic_key, r.plugin_id, r.panel_id, Math.min(Math.max(limit, 1), PANEL_POLL_EVENTS), turn);
    const events: PanelEvent[] = page?.events ?? [];
    const newest: PanelEvent | undefined = events[events.length - 1];
    const active: string = newest?.turn_key || ref?.turn_key || '';
    return {
      topic_key: r.topic_key,
      plugin_id: r.plugin_id,
      panel_id: r.panel_id,
      last_seq: win.last,
      ...(active ? { active_turn_key: active } : {}),
      stream_mode: mode,
      backend_status: await this.backendStatus(r.plugin_id),
      events,
      truncated: Boolean(page?.hasMore),
    };
  }

  /** 长轮询（SSE 也一轮一轮调它）：先核对表、话题与面板绑定均存在（不存在或已解绑回 null，接口回 404 / event: gone）；
   *  after 之后有事件马上回，没有就挂最多 waitMs；挂不住（槽满、内存吃紧）回 waited=false；等待前后任一时刻窗口被裁剪或出现空洞即回 reset。 */
  async poll(
    r: PanelRoute,
    after: number,
    turn: string,
    limit: number,
    waitMs: number,
    aborted: () => boolean,
    alreadyHeld = false,
    signal?: AbortSignal,
  ): Promise<PanelEventsPollResponse | null> {
    const win: PanelWindow | null = await this.window(r.topic_key, r.plugin_id, r.panel_id);
    if (win === null) return null;
    const ref = await this.refOf(r);
    if (!ref) return null;
    if (after > win.last || (win.first > 0 && after < win.first - 1)) return { last_seq: win.last, events: [], waited: true, reset: true };
    const cap: number = Math.min(Math.max(limit, 1), PANEL_POLL_EVENTS);
    type PollHit = { kind: 'events'; events: PanelEvent[] } | { kind: 'gone' };
    const check = async (): Promise<PollHit | null> => {
      const got: PanelEvent[] | null = await this.after(r.topic_key, r.plugin_id, r.panel_id, after, cap, turn);
      if (got === null) return { kind: 'gone' };
      if (got.length) return { kind: 'events', events: got };
      if (!(await this.refOf(r))) return { kind: 'gone' };
      return null;
    };
    const res = await waitForResult<PollHit>(
      'panel_event', waitMs, POLL_STEP_MS, check, () => ({ kind: 'events', events: [] }), aborted, alreadyHeld, signal,
    );
    if (aborted()) return { last_seq: win.last, events: [], waited: res.waited };
    if (res.value.kind === 'gone') return null;
    const events: PanelEvent[] = res.value.events;
    const winNow: PanelWindow | null = await this.window(r.topic_key, r.plugin_id, r.panel_id);
    if (winNow === null) return null;
    const tail: PanelEvent | undefined = events[events.length - 1];
    const lastSeq: number = Math.max(winNow.last, tail?.seq ?? 0);
    if (!events.length && !(await this.refOf(r))) return null;
    const windowGap: boolean = after > winNow.last || (winNow.first > 0 && after < winNow.first - 1);
    if (windowGap && !(await this.refOf(r))) return null;
    const seqHole: boolean = !turn && events.some((ev: PanelEvent, idx: number) => ev.seq > (idx === 0 ? after : events[idx - 1].seq) + 1);
    if (windowGap || seqHole) return { last_seq: lastSeq, events: [], waited: res.waited, reset: true };
    return { last_seq: lastSeq, events, waited: res.waited };
  }
}
