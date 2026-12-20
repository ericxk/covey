import { axiosForBackend } from '@lark-apaas/client-toolkit/utils/getAxiosForBackend';
import type { CreateShareRequest, CreateShareResponse, ShareMeta } from '@shared/shareHtml';
import { ledgerOf } from '@shared/topicLedger';
import type { SearchFilters } from '@shared/search';
import { snapshotQuery, type SnapshotAsk } from '@client/src/data/snapshotQuery';
import { buildHeader, noteServed } from '@client/src/data/webBuild';
import type {
  LocateResponse,
  OutboxRequest,
  OutboxResponse,
  OutboxStatus,
  PanelBundleResponse,
  PanelEventsPollResponse,
  PanelPayloadRef,
  PanelSnapshotResponse,
  PluginDetailResponse,
  PluginDirtyResponse,
  PluginIndexResponse,
  ProjectDetailResponse,
  ReportResponse,
  RoomReadRequest,
  RoomReadResponse,
  RoomResponse,
  RoomRoleFilter,
  RoomScopeKind,
  SearchGroup,
  SearchHit,
  SearchResult,
  SettingsResponse,
  StatsResponse,
  StepsFetchResult,
  TidyResponse,
  TopicByNumberResponse,
  TopicCatalogPage,
  TopicLedgerResponse,
  UsageDetailResponse,
  UsageReportResponse,
  UsageResponse,
  SnapshotResponse,
  TurnsResponse,
  UploadDoneResponse,
  UploadPartRequest,
  UploadStartRequest,
  UploadStartResponse, MainMemoryResponse, UpgradeResponse, QuotaResponse, MemoryKeyResponse, SchedulesResponse, HomeFilesResponse, BrowserResponse,
  SnapshotReply,
} from '@shared/api.interface';

/* ---- 灵敏度根治的几项可选契约（T1081，K1–K5）：类型由服务端一侧统一维护（shared/api.interface.ts，T1082 落地）。
 * 字段全是可选的：旧服务端不带，页面照旧；新服务端认得请求里的新参数才带。 ---- */

/** 请求意图（K4，请求头 X-Covey-Intent）：user 点了以后要的，poll 轮询，prefetch 预取（忙时让路）。旧服务端不认，按默认处理 */
export type Intent = 'user' | 'poll' | 'prefetch';
const INTENT_HEADER = 'X-Covey-Intent';

/** 最近一次接口响应带回的容器水位降级信号（X-Covey-Degraded: high | critical） */
export type ServerDegraded = 'ok' | 'high' | 'critical';
let serverDegraded: ServerDegraded = 'ok';
export const getServerDegraded = (): ServerDegraded => serverDegraded;
function noteDegraded(headers: unknown): void {
  const h = headers as Record<string, unknown> | null | undefined;
  const raw: unknown = h?.['x-covey-degraded'] ?? h?.['X-Covey-Degraded'];
  const v: string = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
  serverDegraded = v === 'critical' ? 'critical' : v === 'high' ? 'high' : 'ok';
}

/** 取数的附加项：意图头、取消（预取在用户点别处时取消） */
interface ReqOpts {
  intent?: Intent;
  signal?: AbortSignal;
}
const extra = (o?: ReqOpts): { headers?: Record<string, string>; signal?: AbortSignal } => ({
  ...(o?.intent ? { headers: { [INTENT_HEADER]: o.intent } } : {}),
  ...(o?.signal ? { signal: o.signal } : {}),
});

/* 契约字段（K1 专项增量、K2/K3 has_more、K5 patched）已经进了 shared/api.interface.ts（T1082）：这里起几个别名，页面照用 */

/** K1：快照（含专项增量、data_rev）；带 rev 且没变时服务端只回 { unchanged, data_rev, synced_at }（SnapshotUnchanged） */
/** K1、K7（T1082 二期）：服务端真正发出来的快照（questions_unchanged 时没有 questions）和“没变”的短回执，类型在 shared */
export type { SnapshotReply } from '@shared/api.interface';
/** K2：话题轮次分页（limit、before），has_more 是还有更早的 */
export type TurnsWire = TurnsResponse;
/** K3：大厅分页（limit、before），has_more 是还有更早的 */
export type RoomWire = RoomResponse;
/** K5：回执随带的补丁（patched：{ items: [{type, key}], data_rev }，正文已在库里） */
type OutboxStatusWire = OutboxStatus;

export async function fetchMe(): Promise<{ name: string | null; id?: string }> {
  const res = await axiosForBackend({ url: '/api/me', method: 'GET' });
  return res.data as { name: string | null; id?: string };
}

/** since：上一份响应的 cursor（v38），只取这之后变过的话题；null 是整份。旧服务端不认 since，回的就是整份。
 * pinc=1（K1）：声明页面会并专项增量，新服务端配 since 只回变过的专项；rev（K1）：上一份的 data_rev，没变时新服务端只回 unchanged */
export async function fetchSnapshot(since: string | null = null, o: ReqOpts & SnapshotAsk = {}): Promise<SnapshotReply> {
  // 带上这一页的构建时刻：服务端记下还开着的旧构建标签页，告诉 Covey（v92）
  const ask = extra(o);
  const res = await axiosForBackend({ url: '/api/snapshot', method: 'GET', params: snapshotQuery(since, o), ...ask, headers: { ...(ask.headers ?? {}), ...buildHeader() } });
  noteServed(res.headers);  // 服务端这一版网页的构建时刻：认出这一页是不是没刷新的旧页面（data/webBuild.ts）
  return res.data as SnapshotReply;
}

/** 首屏和预取只取最近这么多轮；往上翻再按 before 分段取，桌面一次拉足并兼顾手机端轻量 */
export const TURNS_FIRST = 60;
export const TURNS_FIRST_PHONE = 30;
export const TURNS_PREFETCH = 25;
export const TURNS_PAGE = 140;
export const TURNS_PAGE_PHONE = 60;

/** after：增量的起点（seq）；since：上一份响应的 cursor，这之后改过的轮次也一起回来（旧服务端不认，照旧只按 after）。
 * 没有 after 时（第一次取、往上翻）可带 limit 和 before（K2）：新服务端只回 seq < before 的最近 limit 轮和 has_more；旧服务端不认，回最近 200 轮 */
export async function fetchTurns(
  key: string, after: number | null, since: string | null = null, o: ReqOpts & { limit?: number; before?: number } = {},
): Promise<TurnsWire> {
  const page: Record<string, number> = {};
  if (o.limit) page.limit = o.limit;
  if (o.before !== undefined) page.before = o.before;
  const res = await axiosForBackend({
    url: `/api/topics/${encodeURIComponent(key)}/turns`,
    method: 'GET',
    params: after === null ? (Object.keys(page).length ? page : undefined) : { after, ...(since ? { since } : {}) },
    ...extra(o),
  });
  return res.data as TurnsWire;
}

/** 大厅与专项对话首屏和翻页批量；首屏收紧到 40 轮减少冷启动载荷，向上翻页按服务端 200 上限拉足，手机端保持轻量 */
export const ROOM_FIRST = 40;
export const ROOM_FIRST_PHONE = 40;
export const ROOM_PAGE = 200;
export const ROOM_PAGE_PHONE = 80;

/** 按轮次键直查单轮完整执行步骤与进展说明（大厅已完成轮次折叠后展开时按需拉取） */
export async function fetchTurnSteps(turnKey: string, o: ReqOpts = {}): Promise<StepsFetchResult> {
  const res = await axiosForBackend({ url: `/api/turns/${encodeURIComponent(turnKey)}/steps`, method: 'GET', ...extra(o) });
  return res.data as StepsFetchResult;
}

export interface FetchRoomOpts extends ReqOpts {
  limit?: number;
  before?: number;
  project?: string | null;
  scope?: RoomScopeKind;
  role?: RoomRoleFilter;
  unreadOnly?: boolean;
}

/** 房间对话流（v83 三路分房：butler 纯管家 / lead 专项负责人 / activity 全部动态）：
 * after 是上次的 cursor，只取这之后改过的；没有 after 时可带 limit、before（秒）。 */
export async function fetchRoom(after: string | null, o: FetchRoomOpts = {}): Promise<RoomWire> {
  const params: Record<string, string | number> = {};
  if (o.scope) params.scope = o.scope;
  if (o.project) params.project = o.project;
  if (o.role && o.role !== 'all') params.role = o.role;
  if (o.unreadOnly) params.unread_only = '1';
  if (after) params.after = after;
  else {
    if (o.limit) params.limit = o.limit;
    if (o.before !== undefined) params.before = o.before;
  }
  const res = await axiosForBackend({ url: '/api/room', method: 'GET', params: Object.keys(params).length ? params : undefined, ...extra(o) });
  return res.data as RoomWire;
}

/** v83：跨端上报单房或批量已读水位（服务端单调防回退） */
export async function putRoomRead(body: RoomReadRequest, o: ReqOpts = {}): Promise<RoomReadResponse> {
  const res = await axiosForBackend({ url: '/api/room/read', method: 'PUT', data: body, ...extra(o) });
  return res.data as RoomReadResponse;
}

/** 切后台或关页时使用 fetch keepalive 立即上报未落库的已读水位，兼容自托管与托管前缀 */
export function flushRoomReadKeepalive(body: RoomReadRequest): void {
  if (typeof fetch !== 'function') return;
  let url = '/api/room/read';
  try {
    const resolved: string = typeof axiosForBackend.getUri === 'function'
      ? axiosForBackend.getUri({ url: '/api/room/read' })
      : '';
    if (resolved) url = resolved;
  } catch {
    url = '/api/room/read';
  }
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    'x-covey-csrf': '1',
  };
  const sudaCsrf: unknown = typeof window !== 'undefined'
    ? (window as unknown as { csrfToken?: unknown }).csrfToken
    : undefined;
  if (typeof sudaCsrf === 'string' && sudaCsrf) {
    headers['X-Suda-Csrf-Token'] = sudaCsrf;
  }
  try {
    void fetch(url, {
      method: 'PUT',
      credentials: 'include',
      keepalive: true,
      headers,
      body: JSON.stringify(body),
    }).catch(() => undefined);
  } catch {
    /* 页面卸载或离线时静默忽略，本地缓存保留水位待下次同步 */
  }
}

export interface SearchRequestOpts extends SearchFilters {
  offset?: number;
  limit?: number;
}

/** v68+：按会话聚合的统一全库搜索（?v=2），支持 scope/layer/status/time/after/desk 筛选与 offset/limit 分页；
 *  万一碰上还没升级的服务端（回的是旧的平铺数组），照旧拼成一会话一组 */
export async function fetchSearchResult(
  q: string,
  signalOrOpts?: AbortSignal | SearchRequestOpts,
  maybeSignal?: AbortSignal,
): Promise<SearchResult> {
  const isSig: boolean = Boolean(signalOrOpts && 'aborted' in signalOrOpts);
  const opts: SearchRequestOpts | undefined = isSig ? undefined : (signalOrOpts as SearchRequestOpts | undefined);
  const signal: AbortSignal | undefined = isSig ? (signalOrOpts as AbortSignal) : maybeSignal;
  const params: Record<string, string | number> = { q, v: 2 };
  if (opts?.scope && opts.scope !== 'all') params.scope = opts.scope;
  if (opts?.layer && opts.layer !== 'all') params.layer = opts.layer;
  if (opts?.status && opts.status !== 'all') params.status = opts.status;
  if (opts?.time && opts.time !== 'all') params.time = opts.time;
  if (opts?.after && opts.after > 0) params.after = opts.after;
  if (opts?.desk && opts.desk !== 'all') params.desk = opts.desk;
  if (opts?.offset && opts.offset > 0) params.offset = opts.offset;
  if (opts?.limit && opts.limit > 0) params.limit = opts.limit;
  const res = await axiosForBackend({ url: '/api/search', method: 'GET', params, ...extra({ intent: 'user', signal }) });
  const data: unknown = res.data;
  if (!Array.isArray(data)) return data as SearchResult;
  const groups = new Map<string, SearchGroup>();
  for (const h of data as SearchHit[]) {
    const g: SearchGroup = groups.get(h.topic_key) ?? {
      topic_key: h.topic_key, number: h.number, title: h.title, kind: h.kind, project_key: h.project_key, fields: [], count: 0, hits: [], at: h.at,
    };
    if (h.seq === null) g.fields = ['title'];
    else {
      g.count += 1;
      if (g.hits.length < 3) g.hits.push({ seq: h.seq, role: h.role ?? '', by: h.by ?? null, snippet: h.snippet, at: h.at });
    }
    groups.set(h.topic_key, g);
  }
  return { terms: [], groups: [...groups.values()], projects: [], archived: [], more: false };
}

export async function fetchProject(key: string, o: ReqOpts = {}): Promise<ProjectDetailResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}`, method: 'GET', ...extra({ intent: 'user', ...o }) });
  return res.data as ProjectDetailResponse;
}

/** 托管版 client-toolkit 拦截器会把 HTTP 403 降级成已兑现的 response；显式抛错，避免 postOutbox / fetchOutboxStatus 误判成功 */
function throwIfHttpError(res: { status?: number; data?: unknown }): void {
  if (typeof res?.status === 'number' && res.status >= 400) {
    throw Object.assign(new Error(`Request failed with status code ${res.status}`), {
      response: res,
      status: res.status,
    });
  }
}

export async function postOutbox(body: OutboxRequest, wait = 0, signal?: AbortSignal): Promise<OutboxResponse> {
  // 带上这一页的构建时刻：没刷新的旧页面发的话服务端拦下（data/webBuild.ts）；只读 plugin_op 与 history_search 可带 wait 一跳直返
  const res = await axiosForBackend({ url: '/api/outbox', method: 'POST', data: body, params: wait > 0 ? { wait } : undefined, headers: { [INTENT_HEADER]: 'user', ...buildHeader() }, ...(signal ? { signal } : {}) });
  noteServed(res.headers);
  noteDegraded(res.headers);
  throwIfHttpError(res);
  return res.data as OutboxResponse;
}

export async function fetchStats(): Promise<StatsResponse> {
  const res = await axiosForBackend({ url: '/api/stats', method: 'GET', headers: { [INTENT_HEADER]: 'prefetch' } });
  return res.data as StatsResponse;
}
/** v26：用量页的按天用量；Covey 还没推按天的是 null */
export async function fetchUsage(): Promise<UsageResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage', method: 'GET' });
  return (res.data as UsageResponse | null) ?? null;
}

/** v51：用量页的用量明细；旧 Covey 没推是 null */
export async function fetchUsageDetail(): Promise<UsageDetailResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage/detail', method: 'GET' });
  return (res.data as UsageDetailResponse | null) ?? null;
}

/** v99：用量战报的六期快照和成稿（Covey 每 15 分钟推一次）；还没推过是 null */
export async function fetchUsageReport(): Promise<UsageReportResponse | null> {
  const res = await axiosForBackend({ url: '/api/usage/report', method: 'GET' });
  return (res.data as UsageReportResponse | null) ?? null;
}
export async function fetchReport(key: string): Promise<ReportResponse> {
  const res = await axiosForBackend({ url: `/api/projects/${encodeURIComponent(key)}/report`, method: 'GET', headers: { [INTENT_HEADER]: 'user' } });
  return res.data as ReportResponse;
}

/** v31：记忆的“查看原文”：那道题、那条消息在哪个话题的哪一轮；找不到是 404 */
export async function fetchLocate(q: { message_id?: string; question?: string }): Promise<LocateResponse> {
  const res = await axiosForBackend({ url: '/api/locate', method: 'GET', params: q });
  return res.data as LocateResponse;
}

/** wait（秒，v38）：新服务端还没回执就挂着等，旧服务端不认、马上回；支持 AbortSignal 及时中断长轮询 */
export async function fetchOutboxStatus(opId: string, wait = 0, signal?: AbortSignal): Promise<OutboxStatusWire> {
  const res = await axiosForBackend({
    url: `/api/outbox/${encodeURIComponent(opId)}`,
    method: 'GET',
    params: wait > 0 ? { wait } : undefined,
    headers: { [INTENT_HEADER]: 'user' },
    ...(signal ? { signal } : {}),
  });
  noteDegraded(res.headers);
  throwIfHttpError(res);
  return res.data as OutboxStatusWire;
}

/** v7：设置快照；Covey 还没推过时服务端返回 null（空响应体），这里统一成 null */
export async function fetchSettings(): Promise<SettingsResponse | null> {
  const res = await axiosForBackend({ url: '/api/settings', method: 'GET' });
  const d = res.data as SettingsResponse | '' | null;
  return d && typeof d === 'object' && d.data ? d : null;
}

/** v37：主记忆；Covey 还没推过时是 null（空响应体） */
export async function fetchMemory(): Promise<MainMemoryResponse | null> {
  const res = await axiosForBackend({ url: '/api/memory', method: 'GET' });
  const d = res.data as MainMemoryResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v43：记忆中心的一键（memory:index、memory:global、memory:p:<专项>…）；Covey 没推过时是 null（空响应体）。
 *  旧服务端不认 ?key=，回的是 v37 的 memory：形状对不上由调用方（memoryCenter.ts 的 isMemoryIndex 等）当没有 */
export async function fetchMemoryKey<T = unknown>(key: string): Promise<MemoryKeyResponse<T> | null> {
  const res = await axiosForBackend({ url: '/api/memory', method: 'GET', params: { key } });
  const d = res.data as MemoryKeyResponse<T> | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v39：版本与更新；Covey 没推过时是 null（空响应体） */
export async function fetchUpgrade(): Promise<UpgradeResponse | null> {
  const res = await axiosForBackend({ url: '/api/upgrade', method: 'GET' });
  const d = res.data as UpgradeResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v42：账号与额度；Covey 没推过时是 null（空响应体） */
export async function fetchQuota(): Promise<QuotaResponse | null> {
  const res = await axiosForBackend({ url: '/api/quota', method: 'GET' });
  const d = res.data as QuotaResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v48：周期任务；Covey 没推过时是 null（空响应体） */
export async function fetchSchedules(): Promise<SchedulesResponse | null> {
  const res = await axiosForBackend({ url: '/api/schedules', method: 'GET' });
  const d = res.data as SchedulesResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v94：网页签状态（常驻浏览器各话题页面、驾驶权四态、直连端口令牌、看进度最新帧）；Covey 没推过时是 null */
export async function fetchBrowser(): Promise<BrowserResponse | null> {
  const res = await axiosForBackend({ url: '/api/browser', method: 'GET' });
  const d = res.data as BrowserResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** 取看进度档的一帧画面（经 axiosForBackend 走同源前缀并带 CSRF 头，返回 JPEG Blob） */
export async function fetchBrowserFrameBlob(imageId: string, signal?: AbortSignal): Promise<Blob> {
  const res = await axiosForBackend({
    url: `/api/images/${encodeURIComponent(imageId)}`,
    method: 'GET',
    params: { v: 'thumb' },
    responseType: 'blob',
    ...(signal ? { signal } : {}),
  });
  return res.data as Blob;
}

/** v52：主目录的文件（设置条目 home_files：AGENTS.md 全文、快照、仓库预览）；Covey 没推过时是 null（空响应体） */
export async function fetchHomeFiles(): Promise<HomeFilesResponse | null> {
  const res = await axiosForBackend({ url: '/api/home-files', method: 'GET' });
  const d = res.data as HomeFilesResponse | '';
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v80：插件中心索引（plugin:index）；旧 Bridge 未推过时返回 null */
export async function fetchPluginsIndex(): Promise<PluginIndexResponse | null> {
  const res = await axiosForBackend({ url: '/api/plugins/index', method: 'GET' });
  noteDegraded(res.headers);
  const d = res.data as PluginIndexResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** 插件工作台脏通知长轮询（GET /api/plugins/dirty?wait=15&since=<rev>）；支持 AbortSignal 及时断开 */
export async function fetchPluginsDirty(
  since: string,
  wait = 15,
  signal?: AbortSignal,
): Promise<PluginDirtyResponse | null> {
  const params: Record<string, string | number> = {};
  if (wait > 0) params.wait = wait;
  if (since) params.since = since;
  const res = await axiosForBackend({
    url: '/api/plugins/dirty',
    method: 'GET',
    params,
    headers: { [INTENT_HEADER]: 'poll' },
    ...(signal ? { signal } : {}),
  });
  noteDegraded(res.headers);
  const d = res.data as PluginDirtyResponse | '' | null;
  return d && typeof d === 'object' && typeof d.rev === 'string' && d.dirty_revs && typeof d.dirty_revs === 'object'
    ? d
    : null;
}

/** v80：单个插件 5 段式详情（plugin:item:<id>）；未推过或已卸载返回 null */
export async function fetchPluginDetail(id: string): Promise<PluginDetailResponse | null> {
  const res = await axiosForBackend({ url: `/api/plugins/${encodeURIComponent(id)}`, method: 'GET' });
  noteDegraded(res.headers);
  const d = res.data as PluginDetailResponse | '' | null;
  return d && typeof d === 'object' && d.data && typeof d.data === 'object' ? d : null;
}

/** v16：整理专项的建议；Covey 还没推过时是 null（空响应体） */
export async function fetchTidy(): Promise<TidyResponse> {
  const res = await axiosForBackend({ url: '/api/tidy', method: 'GET' });
  const d = res.data as TidyResponse | '';
  return d && typeof d === 'object' && Array.isArray(d.proposals) ? d : null;
}

/** v98：编号总账（settings 条目 topic_ledger）；经 ledgerOf 校验，未推送、形状不符或网络异常统一降级为 null，不抛错打断看板 */
export async function fetchLedger(): Promise<TopicLedgerResponse> {
  try {
    const res = await axiosForBackend({
      url: '/api/ledger',
      method: 'GET',
      headers: { [INTENT_HEADER]: 'prefetch' },
    });
    if (typeof res?.status === 'number' && res.status >= 400) return null;
    return ledgerOf(res.data);
  } catch {
    /* 离线、超时或服务端异常时降级为空，看板保留本地快照准数并提供「重新获取」入口 */
    return null;
  }
}

export interface FetchCatalogOpts extends ReqOpts {
  limit?: number;
  before?: string | null;
  project?: string | null;
  /** 只要不在近期快照里的更早话题（第一页的 total 是更早数） */
  older?: boolean;
  /** 按号直查这个号的行 */
  number?: number | null;
}

const EMPTY_CATALOG: TopicCatalogPage = { rows: [], next: null, total: null, ready: false };

/** v103：全部话题分页索引（GET /api/catalog）。旧服务端 404/501 时温和降级为 ready: false，不打断页面；其余网络/5xx 异常抛出由调用方展示重试 */
export async function fetchCatalog(o: FetchCatalogOpts = {}): Promise<TopicCatalogPage> {
  const params: Record<string, string | number> = {};
  if (o.limit && o.limit > 0) params.limit = o.limit;
  if (o.before) params.before = o.before;
  if (o.project) params.project = o.project;
  if (o.older) params.older = 1;
  if (o.number) params.number = o.number;
  try {
    const res = await axiosForBackend({
      url: '/api/catalog',
      method: 'GET',
      params: Object.keys(params).length ? params : undefined,
      ...extra(o),
    });
    noteDegraded(res.headers);
    if (res.status === 404 || res.status === 501) return EMPTY_CATALOG;
    throwIfHttpError(res);
    const d = res.data as Partial<TopicCatalogPage> | null | undefined;
    if (!d || typeof d !== 'object' || !Array.isArray(d.rows)) return EMPTY_CATALOG;
    const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
    return {
      rows: d.rows,
      next: typeof d.next === 'string' && d.next ? d.next : null,
      total: finite(d.total) ? d.total : null,
      // 老服务端不认 older、不回 catalog_total：留空，调用方据此知道 total 不是更早数
      ...(finite(d.catalog_total) ? { catalog_total: d.catalog_total } : {}),
      ready: d.ready === true,
    };
  } catch (err: unknown) {
    const status: number | undefined = (err as { response?: { status?: number } } | null)?.response?.status;
    if (status === 404 || status === 501) return EMPTY_CATALOG;
    throw err;
  }
}

/** v115：按 T 号反查真实话题（GET /api/topics/by-number/:number）；旧服务端 404/501 时自动回退查 /api/catalog?number=N */
export async function fetchTopicByNumber(
  number: number,
  o: { signal?: AbortSignal; intent?: Intent } = {},
): Promise<TopicByNumberResponse> {
  const clean: number = Math.trunc(number);
  if (!Number.isInteger(clean) || clean < 1 || clean > 999_999) {
    return { found: false, number: clean };
  }
  const fallbackCatalog = async (): Promise<TopicByNumberResponse> => {
    const page: TopicCatalogPage = await fetchCatalog({ number: clean, limit: 1, signal: o.signal, intent: o.intent ?? 'user' });
    const hit = page.rows.find((r) => r.number === clean && r.key);
    if (!hit) return { found: false, number: clean };
    return {
      found: true,
      key: hit.key,
      number: clean,
      title: hit.title,
      project_key: hit.project_key,
      kind: 'topic',
      in_board: false,
      source: 'catalog',
    };
  };
  try {
    const res = await axiosForBackend({
      url: `/api/topics/by-number/${clean}`,
      method: 'GET',
      ...extra({ intent: o.intent ?? 'user', signal: o.signal }),
    });
    noteDegraded(res.headers);
    if (res.status === 404 || res.status === 501) return fallbackCatalog();
    throwIfHttpError(res);
    const d = res.data as Partial<TopicByNumberResponse> | null | undefined;
    if (d && d.found === true && typeof d.key === 'string' && d.key) {
      return {
        found: true,
        key: d.key,
        number: typeof d.number === 'number' && Number.isFinite(d.number) ? d.number : clean,
        title: typeof d.title === 'string' ? d.title : '',
        project_key: typeof d.project_key === 'string' && d.project_key ? d.project_key : null,
        kind: d.kind === 'butler' ? 'butler' : d.kind === 'lead' ? 'lead' : 'topic',
        in_board: d.in_board === true,
        source: d.source === 'topics' || d.source === 'archive' ? d.source : 'catalog',
      };
    }
    return { found: false, number: clean };
  } catch (err: unknown) {
    const status: number | undefined = (err as { response?: { status?: number } } | null)?.response?.status;
    if (status === 404 || status === 501) return fallbackCatalog();
    throw err;
  }
}

/* v20：输入框附件，分段传（支持取消信号，删卡时立即中断在途上传） */
export async function uploadStart(body: UploadStartRequest, signal?: AbortSignal): Promise<UploadStartResponse> {
  const res = await axiosForBackend({ url: '/api/uploads', method: 'POST', data: body, ...(signal ? { signal } : {}) });
  return res.data as UploadStartResponse;
}
export async function uploadPart(id: string, body: UploadPartRequest, signal?: AbortSignal): Promise<void> {
  await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/parts`, method: 'POST', data: body, ...(signal ? { signal } : {}) });
}
export async function uploadDone(id: string, signal?: AbortSignal): Promise<UploadDoneResponse> {
  const res = await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/done`, method: 'POST', ...(signal ? { signal } : {}) });
  return res.data as UploadDoneResponse;
}
export async function downloadUploadFile(id: string): Promise<Blob> {
  const res = await axiosForBackend({ url: `/api/uploads/${encodeURIComponent(id)}/download`, method: 'GET', responseType: 'blob' });
  return res.data as Blob;
}

/* v71：网页只读分享快照 */
export async function createShare(body: CreateShareRequest): Promise<CreateShareResponse> {
  const res = await axiosForBackend({ url: '/api/shares', method: 'POST', data: body, headers: { [INTENT_HEADER]: 'user' } });
  return res.data as CreateShareResponse;
}
export async function fetchShares(): Promise<ShareMeta[]> {
  const res = await axiosForBackend({ url: '/api/shares', method: 'GET', headers: { [INTENT_HEADER]: 'user' } });
  return Array.isArray(res.data) ? (res.data as ShareMeta[]) : [];
}
export async function deleteShare(token: string): Promise<{ ok: boolean }> {
  const res = await axiosForBackend({ url: `/api/shares/${encodeURIComponent(token)}`, method: 'DELETE', headers: { [INTENT_HEADER]: 'user' } });
  return res.data as { ok: boolean };
}

/* v110：插件面板槽只读接口（单包、快照、长轮询、SSE 与大载荷下载） */

function statusOfError(err: unknown): number | undefined {
  return (err as { response?: { status?: number }; status?: number } | null)?.response?.status
    ?? (err as { status?: number } | null)?.status;
}

function dataOfError(err: unknown): unknown {
  return (err as { response?: { data?: unknown } } | null)?.response?.data;
}

export type FetchPanelBundleResult =
  | { kind: 'ok'; bundle: PanelBundleResponse }
  | { kind: 'stale'; sha256: string; message: string }
  | { kind: 'missing'; message: string };

/** GET /api/plugins/:pluginId/panels/:panelId/bundle?v=<sha256>：409 带回当前 sha256 供宿主自动刷新，404 视为未装配 */
export async function fetchPanelBundle(
  pluginId: string,
  panelId: string,
  versionSha256?: string,
  signal?: AbortSignal,
): Promise<FetchPanelBundleResult> {
  const url = `/api/plugins/${encodeURIComponent(pluginId)}/panels/${encodeURIComponent(panelId)}/bundle`;
  try {
    const res = await axiosForBackend({
      url,
      method: 'GET',
      params: versionSha256 ? { v: versionSha256 } : undefined,
      headers: { [INTENT_HEADER]: 'user' },
      ...(signal ? { signal } : {}),
    });
    noteDegraded(res.headers);
    if (res.status === 409) {
      const d = (res.data ?? {}) as { sha256?: unknown; message?: unknown };
      return {
        kind: 'stale',
        sha256: typeof d.sha256 === 'string' ? d.sha256 : '',
        message: typeof d.message === 'string' ? d.message : '面板单包已更新版本',
      };
    }
    if (res.status === 404) {
      return { kind: 'missing', message: '该面板尚未同步静态单包' };
    }
    throwIfHttpError(res);
    return { kind: 'ok', bundle: res.data as PanelBundleResponse };
  } catch (err: unknown) {
    const status: number | undefined = statusOfError(err);
    if (status === 409) {
      const d = (dataOfError(err) ?? {}) as { sha256?: unknown; message?: unknown };
      return {
        kind: 'stale',
        sha256: typeof d.sha256 === 'string' ? d.sha256 : '',
        message: typeof d.message === 'string' ? d.message : '面板单包已更新版本',
      };
    }
    if (status === 404) {
      return { kind: 'missing', message: '该面板尚未同步静态单包' };
    }
    throw err;
  }
}

function validatePanelSnapshotBody(raw: unknown): PanelSnapshotResponse {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('面板快照响应格式异常');
  }
  const o = raw as Record<string, unknown>;
  if (!Array.isArray(o.events) || typeof o.last_seq !== 'number' || !Number.isSafeInteger(o.last_seq) || o.last_seq < 0) {
    throw new Error('面板快照缺少合法的 events 或 last_seq');
  }
  return raw as PanelSnapshotResponse;
}

function validatePanelEventsBody(raw: unknown): PanelEventsPollResponse {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('面板轮询响应格式异常');
  }
  const o = raw as Record<string, unknown>;
  if (!Array.isArray(o.events) || typeof o.last_seq !== 'number' || !Number.isSafeInteger(o.last_seq) || o.last_seq < 0) {
    throw new Error('面板轮询缺少合法的 events 或 last_seq');
  }
  return raw as PanelEventsPollResponse;
}

export async function fetchPanelSnapshot(
  topicKey: string,
  pluginId: string,
  panelId: string,
  opts: { turn?: string; limit?: number; signal?: AbortSignal } = {},
): Promise<{ kind: 'ok'; snapshot: PanelSnapshotResponse } | { kind: 'gone' } | { kind: 'unauthorized' }> {
  const params: Record<string, string | number> = {};
  if (opts.turn) params.turn = opts.turn;
  if (opts.limit && opts.limit > 0) params.limit = opts.limit;
  try {
    const res = await axiosForBackend({
      url: `/api/topics/${encodeURIComponent(topicKey)}/panels/${encodeURIComponent(pluginId)}/${encodeURIComponent(panelId)}/snapshot`,
      method: 'GET',
      params: Object.keys(params).length ? params : undefined,
      headers: { [INTENT_HEADER]: 'user' },
      ...(opts.signal ? { signal: opts.signal } : {}),
    });
    noteDegraded(res.headers);
    if (res.status === 401) return { kind: 'unauthorized' };
    if (res.status === 404) return { kind: 'gone' };
    throwIfHttpError(res);
    return { kind: 'ok', snapshot: validatePanelSnapshotBody(res.data) };
  } catch (err: unknown) {
    const status = statusOfError(err);
    if (status === 401) return { kind: 'unauthorized' };
    if (status === 404) return { kind: 'gone' };
    throw err;
  }
}

export async function fetchPanelEvents(
  topicKey: string,
  pluginId: string,
  panelId: string,
  opts: { afterSeq: number; turn?: string; wait?: number; limit?: number; signal?: AbortSignal },
): Promise<{ kind: 'ok'; poll: PanelEventsPollResponse } | { kind: 'gone' } | { kind: 'unauthorized' }> {
  const params: Record<string, string | number> = { after_seq: Math.max(0, Math.floor(opts.afterSeq)) };
  if (opts.turn) params.turn = opts.turn;
  if (opts.wait !== undefined && opts.wait >= 0) params.wait = opts.wait;
  if (opts.limit && opts.limit > 0) params.limit = opts.limit;
  try {
    const res = await axiosForBackend({
      url: `/api/topics/${encodeURIComponent(topicKey)}/panels/${encodeURIComponent(pluginId)}/${encodeURIComponent(panelId)}/events`,
      method: 'GET',
      params,
      headers: { [INTENT_HEADER]: 'poll' },
      ...(opts.signal ? { signal: opts.signal } : {}),
    });
    noteDegraded(res.headers);
    if (res.status === 401) return { kind: 'unauthorized' };
    if (res.status === 404) return { kind: 'gone' };
    throwIfHttpError(res);
    return { kind: 'ok', poll: validatePanelEventsBody(res.data) };
  } catch (err: unknown) {
    const status = statusOfError(err);
    if (status === 401) return { kind: 'unauthorized' };
    if (status === 404) return { kind: 'gone' };
    throw err;
  }
}

/** 打开面板 SSE 实时流（fetch 以便精确读取 409 {fallback:'long_poll'} 与 404，同时经 axiosForBackend.getUri 兼容托管前缀） */
export async function openPanelStream(
  topicKey: string,
  pluginId: string,
  panelId: string,
  opts: { afterSeq: number; turn?: string; lastEventId?: string; signal: AbortSignal },
): Promise<Response> {
  const qs = new URLSearchParams();
  qs.set('after_seq', String(Math.max(0, Math.floor(opts.afterSeq))));
  if (opts.turn) qs.set('turn', opts.turn);
  const relPath = `/api/topics/${encodeURIComponent(topicKey)}/panels/${encodeURIComponent(pluginId)}/${encodeURIComponent(panelId)}/stream?${qs.toString()}`;
  let url = relPath;
  try {
    const resolved: string = typeof axiosForBackend.getUri === 'function'
      ? axiosForBackend.getUri({ url: relPath })
      : '';
    if (resolved) url = resolved;
  } catch {
    url = relPath;
  }
  const headers: Record<string, string> = {
    Accept: 'text/event-stream',
    [INTENT_HEADER]: 'user',
  };
  if (opts.lastEventId) headers['Last-Event-ID'] = opts.lastEventId;
  return fetch(url, {
    method: 'GET',
    credentials: 'include',
    cache: 'no-store',
    headers,
    signal: opts.signal,
  });
}

/** 拉取超过 256 KiB 分片上传的面板事件大载荷，并在支持 WebCrypto 时核对字节与 SHA-256 */
export async function downloadPanelPayloadRef(
  ref: PanelPayloadRef,
  signal?: AbortSignal,
): Promise<Record<string, unknown> | null> {
  const res = await axiosForBackend({
    url: `/api/uploads/${encodeURIComponent(ref.upload_id)}/download`,
    method: 'GET',
    responseType: 'arraybuffer',
    headers: { [INTENT_HEADER]: 'user' },
    ...(signal ? { signal } : {}),
  });
  throwIfHttpError(res);
  const buf = res.data instanceof ArrayBuffer ? new Uint8Array(res.data) : null;
  if (!buf || (ref.bytes > 0 && buf.byteLength !== ref.bytes)) return null;
  const subtle = typeof globalThis !== 'undefined' ? globalThis.crypto?.subtle : undefined;
  if (subtle && ref.sha256) {
    const digest = await subtle.digest('SHA-256', buf);
    const actual: string = Array.from(new Uint8Array(digest), (b: number) => b.toString(16).padStart(2, '0')).join('');
    if (actual !== ref.sha256) return null;
  }
  const text: string = new TextDecoder().decode(buf);
  const parsed: unknown = JSON.parse(text);
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
    ? (parsed as Record<string, unknown>)
    : null;
}
