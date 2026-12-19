/* 搜更早的对话（数据约定 v105，history_search）：入参校验、发件与长轮询复用、按范围过滤、
 * 与 /api/search?v=2 近期结果合并成单一列表（按 seq / job_id 去重）、跳转去向与老对话索引提示。
 * 纯逻辑模块，无 DOM / React 依赖，由 Search.tsx、QuickSwitch.tsx 与 Conversation.tsx 共用。 */
import {
  HISTORY_SEARCH_ARCHIVE,
  HISTORY_SEARCH_STOPS,
  HISTORY_SEARCH_WORD_CHARS,
  type HistorySearchArchive,
  type HistorySearchGroup,
  type HistorySearchHit,
  type HistorySearchPayload,
  type HistorySearchResult,
  type HistorySearchStop,
  type HistorySearchStopped,
  type OutboxRequest,
  type OutboxResponse,
  type OutboxStatus,
  type SearchField,
  type SearchGroup,
  type SearchTurnHit,
  type SnapshotTopic,
  type TopicKind,
} from '@shared/api.interface';
import {
  matchesDeskState,
  matchesSearchLayer,
  matchesSearchStatus,
  matchesSearchTime,
  normalizeSearchFilters,
  searchTerms,
  timeRangeCutoff,
  type SearchFilters,
  type SearchTerm,
} from '@shared/search';
import { errorText } from './format';
import { archivePath, convPath } from './convPath';
import { canDo } from './webOps';

/** POST /api/outbox?wait=8 与 GET /api/outbox/:opId?wait=8 的长轮询挂起秒数 */
export const HISTORY_SEARCH_WAIT_S = 8;
/** 连续 GET 轮询之间的短暂间隔（毫秒），防止旧服务端或异常即时回包空转 */
export const HISTORY_SEARCH_POLL_GAP_MS = 250;
/** 前端轮询兜底总时长上限（毫秒）：覆盖服务端 15 秒未取走 + 45 秒执行超时再留余量 */
export const HISTORY_SEARCH_CLIENT_MAX_MS = 65_000;

/** 与服务端 workbench.outbox-check.ts 保持一致：拦控制字符（Tab、换行除外）和不成对的代理码点 */
// eslint-disable-next-line no-control-regex
export const HISTORY_SEARCH_UNFIT_RE = /[\x00-\x08\x0e-\x1f\x7f-\x9f]|\p{Cs}/u;

const PROJECT_KEY_RE = /^[0-9a-z]{6,32}$/u;

export type HistorySearchPhase = 'idle' | 'hint' | 'connecting' | 'searching' | 'done' | 'failed';

export interface HistorySearchValidation {
  ok: boolean;
  query: string;
  terms: SearchTerm[];
  reason: 'empty' | 'unfit' | 'tcode_only' | 'too_short' | null;
  message: string;
}

/** 只有设置条目的 ops 包含 history_search 时才展示「搜更早的对话」入口 */
export const historySearchSupported = (ops: readonly string[] | null | undefined): boolean =>
  canDo(ops, 'history_search');

/** 设置条目的 ops 包含 history_search_v2 时，本机 Covey 支持单字词、结构化筛选与 offset 翻页；旧版降级为 v105 最小字段与 2 字下限 */
export const historySearchV2Supported = (ops: readonly string[] | null | undefined): boolean =>
  canDo(ops, 'history_search_v2');

/** 前端先核一遍要搜的词：纯 T 号走按号直查，单字（旧版不足 2 字）或控制字符温和提示、不发请求 */
export function checkHistorySearchQuery(raw: string, v2 = true): HistorySearchValidation {
  if (HISTORY_SEARCH_UNFIT_RE.test(raw)) {
    return { ok: false, query: '', terms: [], reason: 'unfit', message: '搜的词里有控制字符或不完整的字，删掉再搜' };
  }
  const terms: SearchTerm[] = searchTerms(raw);
  if (!terms.length) {
    return { ok: false, query: '', terms: [], reason: 'empty', message: '' };
  }
  const words: SearchTerm[] = terms.filter((t: SearchTerm) => !t.code);
  if (!words.length) {
    return {
      ok: false,
      query: '',
      terms,
      reason: 'tcode_only',
      message: '只写 T 号时已直接按编号查找；再加一个关键词可搜更早的对话',
    };
  }
  const minChars: number = v2 ? HISTORY_SEARCH_WORD_CHARS : 2;
  const longest: number = Math.max(...words.map((t: SearchTerm) => Array.from(t.text).length));
  if (longest < minChars) {
    return {
      ok: false,
      query: '',
      terms,
      reason: 'too_short',
      message: `搜更早的对话至少要有一个 ${minChars} 个字以上的词`,
    };
  }
  return { ok: true, query: terms.map((t: SearchTerm) => t.text).join(' '), terms, reason: null, message: '' };
}

export interface HistorySearchRequestOpts extends SearchFilters {
  projectKey?: string | null;
  limit?: number;
  offset?: number;
  /** 为假时向旧 Bridge 降级，只发 v105 认识的 {query, project_key, limit} */
  v2?: boolean;
}

/** 构造发件请求：不带顶层 topic_key、project_key；限定专项放 payload.project_key，v2 能力就绪时透传结构化筛选与 offset，旧版自动降级为最小字段 */
export function buildHistorySearchRequest(
  opId: string,
  query: string,
  opts: HistorySearchRequestOpts = {},
): OutboxRequest {
  const pk: string = typeof opts.projectKey === 'string' ? opts.projectKey.trim() : '';
  const limitPart = typeof opts.limit === 'number' && Number.isInteger(opts.limit) && opts.limit >= 1 ? { limit: opts.limit } : {};
  const projectPart = pk && pk !== 'all' && pk !== 'butler' && PROJECT_KEY_RE.test(pk) ? { project_key: pk } : {};
  if (opts.v2 === false) {
    const legacyPayload: HistorySearchPayload = {
      query: query.trim(),
      ...projectPart,
      ...limitPart,
    };
    return {
      op_id: opId,
      kind: 'history_search',
      payload: legacyPayload as unknown as Record<string, unknown>,
    };
  }
  const filters = normalizeSearchFilters(opts);
  const payload: HistorySearchPayload = {
    query: query.trim(),
    ...projectPart,
    ...limitPart,
    ...(filters.scope === 'butler' ? { scope: 'butler' as const } : {}),
    ...(filters.layer !== 'all' ? { layer: filters.layer } : {}),
    ...(filters.status !== 'all' ? { status: filters.status } : {}),
    ...(filters.time !== 'all' ? { time: filters.time } : {}),
    ...(filters.after > 0 ? { after: filters.after } : {}),
    ...(filters.desk !== 'all' ? { desk: filters.desk } : {}),
    ...(typeof opts.offset === 'number' && Number.isInteger(opts.offset) && opts.offset > 0 ? { offset: opts.offset } : {}),
  };
  return {
    op_id: opId,
    kind: 'history_search',
    payload: payload as unknown as Record<string, unknown>,
  };
}

export function isHistorySearchResult(v: unknown): v is HistorySearchResult {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  return (
    Array.isArray(o.terms)
    && Array.isArray(o.groups)
    && typeof o.total === 'number'
    && typeof o.more === 'boolean'
    && (HISTORY_SEARCH_ARCHIVE as readonly unknown[]).includes(o.archive)
    && typeof o.archive_note === 'string'
  );
}

export function isHistorySearchStopped(v: unknown): v is HistorySearchStopped {
  if (!v || typeof v !== 'object' || Array.isArray(v)) return false;
  const o = v as Record<string, unknown>;
  return (HISTORY_SEARCH_STOPS as readonly unknown[]).includes(o.stopped);
}

export function isAbortError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as { name?: unknown; code?: unknown };
  return e.name === 'AbortError' || e.name === 'CanceledError' || e.code === 'ERR_CANCELED';
}

function httpStatusOf(err: unknown): number | undefined {
  if (!err || typeof err !== 'object') return undefined;
  const e = err as { response?: { status?: unknown }; status?: unknown };
  const s = e.response?.status ?? e.status;
  return typeof s === 'number' ? s : undefined;
}

/** 兼容旧网页服务端回 400（kind 不合法）和网络异常，给出人话提示 */
export function historySearchErrorText(err: unknown): { message: string; unsupported: boolean } {
  const status: number | undefined = httpStatusOf(err);
  const raw: string = errorText(err);
  if (status === 400) {
    if (raw === 'kind 不合法' || /kind\s*不合法|不认识的操作|暂不支持/u.test(raw)) {
      return { message: '当前网页服务端还不支持搜更早的对话，刷新或升级后再试', unsupported: true };
    }
    return { message: raw || '搜索条件不对，改一下再试', unsupported: false };
  }
  if (status === 404) {
    return { message: '这次搜索记录已失效，请再搜一次', unsupported: false };
  }
  if (status === undefined) {
    return { message: '连不上网页服务，请检查网络后再试', unsupported: false };
  }
  return { message: raw || '搜更早的对话没成功，稍后再试', unsupported: false };
}

/** 阶段提示语：拿到 picked_at 后从“正在连上电脑上的 Covey…”切到“正在搜更早的对话…” */
export function historyPhaseWords(phase: HistorySearchPhase): string {
  if (phase === 'connecting') return '正在连上电脑上的 Covey…';
  if (phase === 'searching') return '正在搜更早的对话…';
  return '';
}

export interface HistorySearchArchiveNotice {
  kind: 'building' | 'unavailable';
  text: string;
  canRetry: boolean;
}

/** 老对话索引状态提示：building 温和提示并给重试，unavailable 只展示 archive_note，其余不提示 */
export function archiveNoticeOf(result: HistorySearchResult | null): HistorySearchArchiveNotice | null {
  if (!result) return null;
  if (result.archive === 'building') {
    return {
      kind: 'building',
      text: result.archive_note || '老对话索引还在建，这次只搜了近期的，稍后可以重试',
      canRetry: true,
    };
  }
  if (result.archive === 'unavailable') {
    return {
      kind: 'unavailable',
      text: result.archive_note || '这台机器暂不支持老对话全文索引，这次只搜了近期的',
      canRetry: false,
    };
  }
  return null;
}

export interface HistorySearchDeps {
  post: (body: OutboxRequest, waitSec: number, signal: AbortSignal) => Promise<OutboxResponse>;
  poll: (opId: string, waitSec: number, signal: AbortSignal) => Promise<OutboxStatus>;
  newOpId: () => string;
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>;
  now?: () => number;
  waitSec?: number;
  pollGapMs?: number;
  maxWaitMs?: number;
}

export type HistorySearchRunOutcome =
  | { kind: 'aborted' }
  | { kind: 'done'; opId: string; result: HistorySearchResult }
  | { kind: 'failed'; opId: string | null; message: string; stopped: HistorySearchStopped | null; unsupported: boolean };

function abortableSleep(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted || ms <= 0) return Promise.resolve();
  return new Promise<void>((resolve) => {
    const onAbort = (): void => {
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort, { once: true });
  });
}

const BAD_SHAPE_MSG = '搜索结果的格式不对，没能显示，请稍后再搜';
const TIMEOUT_MSG = '等电脑上的 Covey 回搜索结果超时了，稍后再搜一次';

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return Boolean(v && typeof v === 'object' && !Array.isArray(v));
}

const timeoutOutcome = (opId: string | null): HistorySearchRunOutcome => ({
  kind: 'failed',
  opId,
  message: TIMEOUT_MSG,
  stopped: { stopped: 'timeout', last_seen: null },
  unsupported: false,
});

/**
 * 执行一次 history_search：
 * - 发 POST /api/outbox?wait=8，以服务端返回的 op_id 为准（适配 30 秒完成复用和在途复用）；
 * - 遇到 done / failed（含 offline / expired / timeout）立即收尾，不再继续轮询；
 * - 仍是 new 时循环 GET /api/outbox/:opId?wait=8，一旦出现 picked_at 就切到 searching；
 * - 入口挂 maxWaitMs 定时器主动中止挂死的单跳请求，任意时刻外部 signal 中止立即丢弃后续结果并返回 aborted。
 */
export async function runHistorySearch(
  input: {
    query: string;
    projectKey?: string | null;
    scope?: string;
    layer?: SearchFilters['layer'];
    status?: SearchFilters['status'];
    time?: SearchFilters['time'];
    after?: number;
    desk?: SearchFilters['desk'];
    offset?: number;
    limit?: number;
    v2?: boolean;
    signal: AbortSignal;
    onPhase?: (phase: 'connecting' | 'searching', opId: string) => void;
  },
  deps: HistorySearchDeps,
): Promise<HistorySearchRunOutcome> {
  const { signal, onPhase } = input;
  if (signal.aborted) return { kind: 'aborted' };

  const waitSec: number = deps.waitSec ?? HISTORY_SEARCH_WAIT_S;
  const pollGapMs: number = deps.pollGapMs ?? HISTORY_SEARCH_POLL_GAP_MS;
  const maxWaitMs: number = deps.maxWaitMs ?? HISTORY_SEARCH_CLIENT_MAX_MS;
  const now: () => number = deps.now ?? Date.now;
  const sleep: (ms: number, sig: AbortSignal) => Promise<void> = deps.sleep ?? abortableSleep;

  const clientOpId: string = deps.newOpId();
  const req: OutboxRequest = buildHistorySearchRequest(clientOpId, input.query, {
    projectKey: input.projectKey,
    scope: input.scope,
    layer: input.layer,
    status: input.status,
    time: input.time,
    after: input.after,
    desk: input.desk,
    offset: input.offset,
    limit: input.limit,
    v2: input.v2,
  });
  const startedAt: number = now();

  // 内部控制器统一接管外部取消与 maxWaitMs 硬超时，避免某一跳 POST/GET 挂死一直转圈
  const inner = new AbortController();
  let timedOut = false;
  const onOuterAbort = (): void => {
    inner.abort();
  };
  signal.addEventListener('abort', onOuterAbort, { once: true });
  const deadlineTimer = maxWaitMs > 0 && Number.isFinite(maxWaitMs)
    ? setTimeout(() => {
        if (!signal.aborted) {
          timedOut = true;
          inner.abort();
        }
      }, maxWaitMs)
    : null;

  try {
    let posted: OutboxResponse;
    try {
      posted = await deps.post(req, waitSec, inner.signal);
    } catch (err: unknown) {
      if (signal.aborted) return { kind: 'aborted' };
      if (timedOut) return timeoutOutcome(null);
      if (isAbortError(err)) return { kind: 'aborted' };
      const mapped = historySearchErrorText(err);
      return { kind: 'failed', opId: null, message: mapped.message, stopped: null, unsupported: mapped.unsupported };
    }
    if (signal.aborted) return { kind: 'aborted' };
    if (timedOut) return timeoutOutcome(null);
    if (!isPlainObject(posted)) {
      return { kind: 'failed', opId: null, message: BAD_SHAPE_MSG, stopped: null, unsupported: false };
    }

    // 严格以服务端返回的 op_id 为准（复用 30 秒内已完成或仍在途的旧单时，与 clientOpId 不同）
    const opId: string = typeof posted.op_id === 'string' && posted.op_id ? posted.op_id : clientOpId;

    if (posted.state === 'failed') {
      const stopped: HistorySearchStopped | null = isHistorySearchStopped(posted.data) ? posted.data : null;
      return {
        kind: 'failed',
        opId,
        message: posted.message || '没能搜到更早的对话，稍后再试',
        stopped,
        unsupported: false,
      };
    }

    if (posted.state === 'done') {
      if (isHistorySearchResult(posted.data)) {
        return { kind: 'done', opId, result: posted.data };
      }
      // 兜底：若复用回执未随 POST 带 data，补查一次 GET
      try {
        const st: OutboxStatus = await deps.poll(opId, 0, inner.signal);
        if (signal.aborted) return { kind: 'aborted' };
        if (timedOut) return timeoutOutcome(opId);
        if (!isPlainObject(st)) {
          return { kind: 'failed', opId, message: BAD_SHAPE_MSG, stopped: null, unsupported: false };
        }
        if (st.state === 'done' && isHistorySearchResult(st.data)) {
          return { kind: 'done', opId, result: st.data };
        }
        if (st.state === 'failed') {
          return {
            kind: 'failed',
            opId,
            message: st.message || '没能搜到更早的对话，稍后再试',
            stopped: isHistorySearchStopped(st.data) ? st.data : null,
            unsupported: false,
          };
        }
        return { kind: 'failed', opId, message: BAD_SHAPE_MSG, stopped: null, unsupported: false };
      } catch (err: unknown) {
        if (signal.aborted) return { kind: 'aborted' };
        if (timedOut) return timeoutOutcome(opId);
        if (isAbortError(err)) return { kind: 'aborted' };
        const mapped = historySearchErrorText(err);
        return { kind: 'failed', opId, message: mapped.message, stopped: null, unsupported: mapped.unsupported };
      }
    }

    let curPhase: 'connecting' | 'searching' = posted.picked_at ? 'searching' : 'connecting';
    onPhase?.(curPhase, opId);

    for (let round = 0; !signal.aborted; round += 1) {
      if (timedOut || now() - startedAt >= maxWaitMs) {
        return timeoutOutcome(opId);
      }
      if (round > 0 && pollGapMs > 0) {
        await sleep(pollGapMs, inner.signal);
        if (signal.aborted) return { kind: 'aborted' };
        if (timedOut) return timeoutOutcome(opId);
      }
      let st: OutboxStatus;
      try {
        st = await deps.poll(opId, waitSec, inner.signal);
      } catch (err: unknown) {
        if (signal.aborted) return { kind: 'aborted' };
        if (timedOut) return timeoutOutcome(opId);
        if (isAbortError(err)) return { kind: 'aborted' };
        const mapped = historySearchErrorText(err);
        return { kind: 'failed', opId, message: mapped.message, stopped: null, unsupported: mapped.unsupported };
      }
      if (signal.aborted) return { kind: 'aborted' };
      if (timedOut) return timeoutOutcome(opId);
      if (!isPlainObject(st)) {
        return { kind: 'failed', opId, message: BAD_SHAPE_MSG, stopped: null, unsupported: false };
      }

      if (st.state === 'done') {
        if (isHistorySearchResult(st.data)) {
          return { kind: 'done', opId, result: st.data };
        }
        return { kind: 'failed', opId, message: BAD_SHAPE_MSG, stopped: null, unsupported: false };
      }
      if (st.state === 'failed') {
        const stopped: HistorySearchStopped | null = isHistorySearchStopped(st.data) ? st.data : null;
        return {
          kind: 'failed',
          opId,
          message: st.message || '没能搜到更早的对话，稍后再试',
          stopped,
          unsupported: false,
        };
      }
      if (st.picked_at && curPhase !== 'searching') {
        curPhase = 'searching';
        onPhase?.('searching', opId);
      }
    }
    return { kind: 'aborted' };
  } finally {
    if (deadlineTimer !== null) clearTimeout(deadlineTimer);
    signal.removeEventListener('abort', onOuterAbort);
  }
}

/** 用 history_search 回执里的 result.terms 生成高亮词（已折过大小写和全角） */
export function historyHighlightTerms(
  terms: readonly string[] | null | undefined,
  fallback: readonly SearchTerm[] = [],
): SearchTerm[] {
  if (!terms?.length) return [...fallback];
  const out: SearchTerm[] = [];
  const seen = new Set<string>();
  for (const raw of terms) {
    const text: string = typeof raw === 'string' ? raw.trim().toLowerCase() : '';
    if (!text || seen.has(text)) continue;
    seen.add(text);
    out.push({ text, number: null, code: false });
  }
  return out.length ? out : [...fallback];
}

/** 按所选范围过滤 history_search 话题组：管家/私聊范围保留管家自身与 chat === '' 且非现有专项的话题 */
export function historyGroupInScope(
  g: Pick<HistorySearchGroup, 'kind' | 'project_key' | 'chat'>,
  scope: string | null | undefined,
  projectIds?: ReadonlySet<string>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope === 'butler') {
    if (g.kind === 'butler') return true;
    if (g.chat !== '' || g.kind !== 'topic') return false;
    return !g.project_key || !projectIds?.has(g.project_key);
  }
  return g.project_key === scope;
}

/** 按所选范围过滤近期 /api/search?v=2 话题组（SearchPage 与 QuickSwitch 保持一致） */
export function recentGroupInScope(
  g: SearchGroup,
  scope: string | null | undefined,
  projectIds?: ReadonlySet<string>,
  snapTopics?: ReadonlyMap<string, SnapshotTopic>,
): boolean {
  if (!scope || scope === 'all') return true;
  if (scope !== 'butler') return g.project_key === scope;
  if (g.kind === 'butler') return true;
  if (g.kind !== 'topic') return false;
  if (g.project_key && projectIds?.has(g.project_key)) return false;
  const snap: SnapshotTopic | undefined = snapTopics?.get(g.topic_key);
  const chat: string | undefined = g.chat ?? (snap ? snap.chat?.key ?? '' : undefined);
  return chat === '';
}

export interface HitDestination {
  to: string;
  /** 点开时走老话题自动载入（ArchiveFetch / topic_fetch） */
  older: boolean;
  /** 无 seq 且话题在页上（或归档老话题已知轮次）时注明“第 N 轮” */
  roundNote: number | null;
}

/** 拼接带 ?round=N 的会话地址（用于无 seq 且 on_page 为真的较早轮次） */
export function convPathWithRound(
  kind: TopicKind,
  key: string,
  projectKey: string | null,
  round: number | null,
): string {
  const base: string = convPath(kind, key, projectKey);
  return round !== null && round > 0 ? `${base}?round=${round}` : base;
}

/** 解析地址里的 ?round=N（供 Conversation 展示“命中第 N 轮”温和提示） */
export function parseRoundParam(search: string): number | null {
  if (!search) return null;
  const raw: string | null = new URLSearchParams(search).get('round');
  if (!raw || !/^[1-9]\d{0,5}$/u.test(raw)) return null;
  return Number(raw);
}

/** 计算一条 history_search 命中的跳转去向：
 *  1) 有 seq：直跳 ?seq=
 *  2) 无 seq 且 on_page 为真：打开话题并带 ?round=N 注明第 N 轮
 *  3) 无 seq 且 on_page 为假：点开走已有老话题自动载入（/topics/<key>） */
export function historyHitDestination(
  g: Pick<HistorySearchGroup, 'kind' | 'topic_key' | 'project_key' | 'on_page'>,
  h: Pick<HistorySearchHit, 'seq' | 'turn'>,
  opts: { snapKeys?: ReadonlySet<string>; projectIds?: ReadonlySet<string> } = {},
): HitDestination {
  const round: number | null = Number.isInteger(h.turn) && h.turn > 0 ? h.turn : null;
  if (typeof h.seq === 'number' && Number.isInteger(h.seq) && h.seq >= 0) {
    return {
      to: convPath(g.kind, g.topic_key, g.project_key, h.seq),
      older: false,
      roundNote: null,
    };
  }
  const onPage: boolean = g.on_page !== undefined ? g.on_page : Boolean(opts.snapKeys?.has(g.topic_key));
  if (onPage) {
    return {
      to: convPathWithRound(g.kind, g.topic_key, g.project_key, round),
      older: false,
      roundNote: round,
    };
  }
  // on_page 为假：活跃专项负责人回专项对话，其余老话题直接走 /topics/<key> 自动载入
  if (g.kind === 'lead' && g.project_key && opts.projectIds?.has(g.project_key)) {
    return {
      to: convPathWithRound('lead', g.topic_key, g.project_key, round),
      older: false,
      roundNote: round,
    };
  }
  return {
    to: archivePath(g.topic_key),
    older: true,
    roundNote: round,
  };
}

export interface UnifiedSearchHit {
  id: string;
  source: 'recent' | 'history';
  seq: number | null;
  job_id: string;
  turn: number | null;
  role: string;
  by: string | null;
  where: string;
  snippet: string;
  at: number;
  archived: boolean;
  to: string;
  older: boolean;
  roundNote: number | null;
}

export interface UnifiedSearchGroup {
  topic_key: string;
  number: number | null;
  title: string;
  kind: TopicKind;
  project_key: string | null;
  chat: string;
  fields: SearchField[];
  count: number;
  hits: UnifiedSearchHit[];
  at: number;
  on_page: boolean;
  /** 话题自身不在网页库里，点开走老话题自动载入 */
  olderTopic: boolean;
  to: string;
  hasRecent: boolean;
  hasHistory: boolean;
}

export interface MergeSearchInput {
  recent: readonly SearchGroup[];
  history: HistorySearchResult | null;
  scope?: string;
  filters?: SearchFilters;
  now?: number;
  projectIds?: ReadonlySet<string>;
  /** 轻分组（mode="group"）的 key 集合：改用负向排除，避免冷启动 snapshot 未到时误清空服务端 project_topic 命中，并与历史专项保持全端口径一致 */
  groupProjectIds?: ReadonlySet<string>;
  /** 本机 Covey 是否支持 history_search_v2（默认 false 走保守客户端兜底：老 Bridge 返回的不在快照内、缺少 tone/desk_state 的归档老话题按筛选拒收） */
  historyV2?: boolean;
  snapTopics?: ReadonlyMap<string, SnapshotTopic>;
  /** 搜索页顶部已有直达条的话题 key：仅在没有任何正文命中时隐藏该话题卡片 */
  directKey?: string | null;
  /** 精确匹配的话题号（排最前） */
  exactNumbers?: ReadonlySet<number>;
  recentTerms?: readonly SearchTerm[];
}

export interface MergedSearchView {
  groups: UnifiedSearchGroup[];
  historyTerms: SearchTerm[];
  totalHits: number;
  more: boolean;
  archiveNotice: HistorySearchArchiveNotice | null;
}

/**
 * 将 /api/search?v=2 的近期会话命中与 history_search 的更早命中合成一个统一列表（不拆“近期 / 较早”两段）：
 * - 同一个 topic_key 并入同一张会话卡，有 seq 的按 (topic_key, seq) 去重；近期已有命中的话题里带 seq 的用户轮跳过（避免与近期用户行重复）；更早内部按 job_id 去重；
 * - 近期与更早均命中的话题 count 保留两边未列条数的较大值，避免“还有 N 处”被藏掉；
 * - 统一按精确 T 号优先、最新命中时间倒序排列。
 */
export function mergeSearchResults(input: MergeSearchInput): MergedSearchView {
  const scope: string = input.scope || 'all';
  const filters = normalizeSearchFilters(input.filters);
  const cutoff: number = timeRangeCutoff(filters.time, input.now ?? Math.floor(Date.now() / 1000), filters.after);
  const projectIds: ReadonlySet<string> | undefined = input.projectIds;
  const groupProjectIds: ReadonlySet<string> | undefined = input.groupProjectIds;
  const historyV2: boolean = input.historyV2 === true;
  const snapTopics: ReadonlyMap<string, SnapshotTopic> | undefined = input.snapTopics;
  const snapKeys: ReadonlySet<string> | undefined = snapTopics ? new Set<string>(snapTopics.keys()) : undefined;
  const history: HistorySearchResult | null = input.history;
  const historyTerms: SearchTerm[] = historyHighlightTerms(history?.terms, input.recentTerms ?? []);
  const passesFilters = (
    kind: TopicKind,
    projectKey: string | null,
    at: number,
    tone: string | undefined,
    deskState: string | undefined,
    strictUnknown = false,
  ): boolean => {
    if (!matchesSearchLayer(kind, projectKey, filters.layer, groupProjectIds)) return false;
    if (filters.status !== 'all') {
      if (tone === undefined) {
        if (strictUnknown) return false;
      } else if (!matchesSearchStatus(tone, filters.status)) {
        return false;
      }
    }
    if (!matchesSearchTime(at, cutoff)) return false;
    if (filters.desk !== 'all') {
      if (deskState === undefined && strictUnknown) return false;
      if (!matchesDeskState(deskState, filters.desk)) return false;
    }
    return true;
  };

  const byKey = new Map<string, {
    group: UnifiedSearchGroup;
    seenSeqs: Set<number>;
    seenJobs: Set<string>;
    recentCount: number;
    historyCount: number;
    order: number;
  }>();

  let order = 0;

  for (const g of input.recent) {
    if (!recentGroupInScope(g, scope, projectIds, snapTopics)) continue;
    const snap: SnapshotTopic | undefined = snapTopics?.get(g.topic_key);
    const tone: string | undefined = g.tone ?? snap?.view?.tone ?? snap?.tone;
    if (!passesFilters(g.kind, g.project_key, g.at, tone, snap?.desk_state)) continue;
    const seenSeqs = new Set<number>();
    const seenJobs = new Set<string>();
    const hits: UnifiedSearchHit[] = [];
    for (const raw of g.hits) {
      if (seenSeqs.has(raw.seq)) continue;
      seenSeqs.add(raw.seq);
      hits.push({
        id: `r:${raw.seq}`,
        source: 'recent',
        seq: raw.seq,
        job_id: '',
        turn: null,
        role: raw.role,
        by: raw.by,
        where: '',
        snippet: raw.snippet,
        at: raw.at,
        archived: false,
        to: convPath(g.kind, g.topic_key, g.project_key, raw.seq),
        older: false,
        roundNote: null,
      });
    }
    const chat: string = g.chat ?? (snap ? snap.chat?.key ?? '' : '');
    byKey.set(g.topic_key, {
      group: {
        topic_key: g.topic_key,
        number: g.number,
        title: g.title,
        kind: g.kind,
        project_key: g.project_key,
        chat,
        fields: [...g.fields],
        count: g.count,
        hits,
        at: g.at,
        on_page: true,
        olderTopic: false,
        to: convPath(g.kind, g.topic_key, g.project_key),
        hasRecent: true,
        hasHistory: false,
      },
      seenSeqs,
      seenJobs,
      recentCount: g.count,
      historyCount: 0,
      order: order++,
    });
  }

  for (const hg of history?.groups ?? []) {
    if (!historyGroupInScope(hg, scope, projectIds)) continue;
    const snap: SnapshotTopic | undefined = snapTopics?.get(hg.topic_key);
    const tone: string | undefined = snap?.view?.tone ?? snap?.tone;
    if (!passesFilters(hg.kind, hg.project_key, hg.at, tone, snap?.desk_state, !historyV2)) continue;
    const onPage: boolean = hg.on_page !== undefined ? hg.on_page : Boolean(snapKeys?.has(hg.topic_key));
    let entry = byKey.get(hg.topic_key);
    if (!entry) {
      const olderTopic: boolean = !onPage && !(hg.kind === 'lead' && hg.project_key && projectIds?.has(hg.project_key));
      entry = {
        group: {
          topic_key: hg.topic_key,
          number: hg.number,
          title: hg.title,
          kind: hg.kind,
          project_key: hg.project_key,
          chat: hg.chat,
          fields: [],
          count: hg.count,
          hits: [],
          at: hg.at,
          on_page: onPage,
          olderTopic,
          to: olderTopic ? archivePath(hg.topic_key) : convPath(hg.kind, hg.topic_key, hg.project_key),
          hasRecent: false,
          hasHistory: true,
        },
        seenSeqs: new Set<number>(),
        seenJobs: new Set<string>(),
        recentCount: 0,
        historyCount: hg.count,
        order: order++,
      };
      byKey.set(hg.topic_key, entry);
    } else {
      entry.group.hasHistory = true;
      entry.historyCount = Math.max(entry.historyCount, hg.count);
      entry.group.at = Math.max(entry.group.at, hg.at);
      if (entry.group.number === null && hg.number !== null) entry.group.number = hg.number;
      if (!entry.group.project_key && hg.project_key) entry.group.project_key = hg.project_key;
    }

    for (let hi = 0; hi < hg.hits.length; hi += 1) {
      const h: HistorySearchHit = hg.hits[hi];
      if (typeof h.seq === 'number' && entry.seenSeqs.has(h.seq)) continue;
      // 用户那一轮在网页库里是单独一行、不带 job_id，annotate 只能标 Agent 那轮的 seq：这组已有近期命中时跳过，免得同一句话出现两次
      if (h.role === 'owner' && typeof h.seq === 'number' && entry.group.hasRecent) continue;
      if (h.job_id && entry.seenJobs.has(h.job_id)) continue;
      if (typeof h.seq === 'number') entry.seenSeqs.add(h.seq);
      if (h.job_id) entry.seenJobs.add(h.job_id);
      const dest: HitDestination = historyHitDestination(hg, h, { snapKeys, projectIds });
      entry.group.hits.push({
        id: h.seq !== undefined ? `h:s:${h.seq}` : h.job_id ? `h:j:${h.job_id}` : `h:t:${h.turn}:${h.at}:${hi}`,
        source: 'history',
        seq: h.seq ?? null,
        job_id: h.job_id,
        turn: h.turn > 0 ? h.turn : null,
        role: h.role,
        by: null,
        where: h.where,
        snippet: h.snippet,
        at: h.at,
        archived: h.archived,
        to: dest.to,
        older: dest.older,
        roundNote: dest.roundNote,
      });
    }

    entry.group.hits.sort((a: UnifiedSearchHit, b: UnifiedSearchHit) => {
      if (b.at !== a.at) return b.at - a.at;
      if (a.source !== b.source) return a.source === 'recent' ? -1 : 1;
      const aSeq: number = a.seq ?? -1;
      const bSeq: number = b.seq ?? -1;
      if (bSeq !== aSeq) return bSeq - aSeq;
      return (b.turn ?? 0) - (a.turn ?? 0);
    });
    const recentListed: number = entry.group.hits.filter((x: UnifiedSearchHit) => x.source === 'recent').length;
    const unseen: number = Math.max(entry.recentCount - recentListed, entry.historyCount - hg.hits.length, 0);
    entry.group.count = Math.max(entry.recentCount, entry.historyCount, entry.group.hits.length + unseen);
  }

  const exactNums: ReadonlySet<number> | undefined = input.exactNumbers;
  const rows = [...byKey.values()].filter(
    (e) => !(input.directKey && e.group.topic_key === input.directKey && e.group.count === 0 && e.group.hits.length === 0),
  );

  rows.sort((a, b) => {
    if (exactNums?.size) {
      const aExact: boolean = a.group.number !== null && exactNums.has(a.group.number);
      const bExact: boolean = b.group.number !== null && exactNums.has(b.group.number);
      if (aExact !== bExact) return aExact ? -1 : 1;
    }
    if (b.group.at !== a.group.at) return b.group.at - a.group.at;
    if (a.group.hasRecent !== b.group.hasRecent) return a.group.hasRecent ? -1 : 1;
    return a.order - b.order;
  });

  const groups: UnifiedSearchGroup[] = rows.map((e) => e.group);
  const totalHits: number = groups.reduce((n: number, g: UnifiedSearchGroup) => n + g.count, 0);

  return {
    groups,
    historyTerms,
    totalHits,
    more: Boolean(history?.more),
    archiveNotice: archiveNoticeOf(history),
  };
}
