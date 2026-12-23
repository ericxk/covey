/**
 * 同源 Hub REST 客户端：封装 /api/v1/* 请求、X-Covey-CSRF、X-Covey-Op-Id、
 * 39 个规范写命令外边界校验与嵌套 HubApiError.detail 解析。
 */
import {
  API_PREFIX,
  BLOBS_PATH,
  BOOTSTRAP_PATH,
  CSRF_HEADER,
  CSRF_VALUE,
  HUB_ERROR_CODES,
  HUB_WRITE_OPS,
  OP_ID_HEADER,
  OP_ID_PATTERN,
  OPS_PATH,
  UPLOADS_PATH,
  type BootstrapPayload,
  type HubApiError,
  type HubErrorCode,
  type HubOpRequest,
  type HubOpResponse,
  type HubWriteOpKind,
  type ProjectEntity,
  type QuestionEntity,
  type SearchResponse,
  type TopicEntity,
  type TopicTurnsResponse,
  type TurnEntity,
  type TurnStepsResponse,
  type WsResyncReason,
  WS_RESYNC_REASONS,
} from '@v2/shared';

const WRITE_OP_SET: ReadonlySet<string> = new Set(HUB_WRITE_OPS);
const ERROR_CODE_SET: ReadonlySet<string> = new Set(HUB_ERROR_CODES);
const RESYNC_REASON_SET: ReadonlySet<string> = new Set(WS_RESYNC_REASONS);
const JSON_CONTENT_TYPE_RE = /\bapplication\/(?:[a-z0-9.+-]+\+)?json\b/iu;
const HTML_SNIPPET_RE = /<\s*(?:!doctype|html|head|body|title|script|style)\b/iu;

export interface HubErrorDetail extends NonNullable<HubApiError['detail']> {
  retry_after_ms?: number;
  op_id?: string;
}

export interface NormalizedHubApiError extends HubApiError {
  detail?: HubErrorDetail;
}

export function isWriteOpKind(kind: string): kind is HubWriteOpKind {
  return WRITE_OP_SET.has(kind);
}

/** 生成客户端幂等操作号（UUID v4）。 */
export function generateOpId(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === 'function') {
    return c.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === 'function') {
    c.getRandomValues(bytes);
  } else {
    for (let i = 0; i < 16; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function asNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function parseErrorDetail(raw: unknown, root?: Record<string, unknown> | null): HubErrorDetail | undefined {
  const detail: HubErrorDetail = {};
  const obj = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : null;

  if (obj) {
    if (typeof obj.reason === 'string') {
      if (RESYNC_REASON_SET.has(obj.reason)) {
        detail.reason = obj.reason as WsResyncReason;
      } else if (obj.reason === 'trimmed') {
        detail.reason = 'cursor_expired';
      }
    }
    if (typeof obj.generation === 'string' && obj.generation) {
      detail.generation = obj.generation;
    }
    const minSeq = asNumber(obj.min_seq);
    if (minSeq !== undefined) detail.min_seq = minSeq;
    const headSeq = asNumber(obj.head_seq);
    if (headSeq !== undefined) detail.head_seq = headSeq;
  }

  const retryAfterMs = asNumber(obj?.retry_after_ms) ?? asNumber(root?.retry_after_ms);
  if (retryAfterMs !== undefined && retryAfterMs >= 0) {
    detail.retry_after_ms = retryAfterMs;
  }

  const rawOpId =
    typeof obj?.op_id === 'string' && obj.op_id.trim()
      ? obj.op_id.trim()
      : typeof root?.op_id === 'string' && root.op_id.trim()
        ? root.op_id.trim()
        : undefined;
  if (rawOpId) detail.op_id = rawOpId;

  return Object.keys(detail).length > 0 ? detail : undefined;
}

function fallbackErrorCode(status: number): HubErrorCode {
  if (status === 401) return 'unauthorized';
  if (status === 403) return 'forbidden';
  if (status === 404) return 'not_found';
  if (status === 409) return 'rev_conflict';
  if (status === 429) return 'rate_limited';
  if (status === 503) return 'hub_unavailable';
  if (status >= 400 && status < 500) return 'bad_request';
  return 'internal_error';
}

/** 在网络外边界归一化服务端错误响应为标准 HubApiError（兼容 error/detail 嵌套与 trimmed 原因）。 */
export function normalizeHubApiError(
  body: unknown,
  status: number,
  fallbackMessage?: string,
): NormalizedHubApiError {
  let root: Record<string, unknown> | null = null;
  if (body && typeof body === 'object') {
    const obj = body as Record<string, unknown>;
    if (obj.error && typeof obj.error === 'object') {
      root = obj.error as Record<string, unknown>;
    } else if (
      !('code' in obj) &&
      !('message' in obj) &&
      obj.detail &&
      typeof obj.detail === 'object'
    ) {
      root = obj.detail as Record<string, unknown>;
    } else {
      root = obj;
    }
  }

  const rawCode = root && typeof root.code === 'string' ? root.code : '';
  const code: HubErrorCode = ERROR_CODE_SET.has(rawCode)
    ? (rawCode as HubErrorCode)
    : fallbackErrorCode(status);
  const message =
    root && typeof root.message === 'string' && root.message.trim()
      ? root.message
      : fallbackMessage || `请求失败（HTTP ${status}）`;
  const rawDetail = root?.detail && typeof root.detail === 'object' ? root.detail : root;
  const detail = parseErrorDetail(rawDetail, root);
  return detail ? { code, message, detail } : { code, message };
}

function parseRetryAfterMs(header: string | null): number | undefined {
  if (!header) return undefined;
  const trimmed = header.trim();
  if (!trimmed) return undefined;
  if (/^\d+(?:\.\d+)?$/u.test(trimmed)) {
    const seconds = Number(trimmed);
    if (Number.isFinite(seconds) && seconds >= 0) return Math.round(seconds * 1000);
  }
  if (/^(?:[a-z]{3},\s+\d{1,2}\s+[a-z]{3}\s+\d{4}\s+\d{2}:\d{2}:\d{2}\s+gmt|\d{4}-\d{2}-\d{2}t)/iu.test(trimmed)) {
    const dateMs = Date.parse(trimmed);
    if (!Number.isNaN(dateMs)) return Math.max(0, dateMs - Date.now());
  }
  return undefined;
}

export const NETWORK_ERROR_ZH = '连接中断或服务正在重启，请稍后点击重试';
export const TIMEOUT_ERROR_ZH = '请求超时，服务暂未响应，请稍后重试';
export const ABORT_ERROR_ZH = '请求已取消，请稍后重试';

const NETWORK_FETCH_ERROR_RE =
  /^(?:failed to fetch|load failed|fetch failed|network\s*error(?:\s+when\s+attempting\s+to\s+fetch\s+resource)?\.?|network request failed\.?|the network connection was lost\.?|the internet connection appears to be offline\.?|err_connection_refused|err_network|econnrefused|econnreset)$/iu;
const TIMEOUT_ERROR_RE =
  /^(?:the operation timed out\.?|signal timed out\.?|timeout(?:error)?|request timeout)$/iu;
const ABORT_ERROR_RE =
  /^(?:the user aborted a request\.?|this operation was aborted\.?|signal is aborted without reason|aborterror)$/iu;

/** 将浏览器原生英文网络/超时/中止报错统一转为直白中文提示；已有中文业务报错原样保留。 */
export function formatHubErrorMessage(err: unknown, fallback = NETWORK_ERROR_ZH): string {
  if (err instanceof HubRequestError) {
    const msg = err.apiError.message?.trim() || err.message?.trim();
    if (!msg) return fallback;
    if (NETWORK_FETCH_ERROR_RE.test(msg)) return NETWORK_ERROR_ZH;
    if (TIMEOUT_ERROR_RE.test(msg)) return TIMEOUT_ERROR_ZH;
    if (ABORT_ERROR_RE.test(msg)) return ABORT_ERROR_ZH;
    return msg;
  }

  const name = err instanceof Error ? err.name : '';
  const raw =
    err instanceof Error
      ? err.message.trim()
      : typeof err === 'string'
        ? err.trim()
        : '';

  if (name === 'TimeoutError' || TIMEOUT_ERROR_RE.test(raw)) {
    return TIMEOUT_ERROR_ZH;
  }
  if (name === 'AbortError' || ABORT_ERROR_RE.test(raw)) {
    return ABORT_ERROR_ZH;
  }
  if (
    NETWORK_FETCH_ERROR_RE.test(raw) ||
    (err instanceof TypeError && /\bfetch\b|\bnetwork\b|\bload failed\b/iu.test(raw))
  ) {
    return NETWORK_ERROR_ZH;
  }
  return raw || fallback;
}

export class HubRequestError extends Error {
  readonly status: number;
  readonly apiError: NormalizedHubApiError;
  readonly code: HubErrorCode;
  readonly detail?: HubErrorDetail;
  readonly retryAfterMs?: number;
  readonly opId?: string;

  constructor(status: number, apiError: NormalizedHubApiError, retryAfterMs?: number) {
    super(apiError.message);
    this.name = 'HubRequestError';
    this.status = status;
    this.apiError = apiError;
    this.code = apiError.code;
    this.detail = apiError.detail;
    this.retryAfterMs = retryAfterMs ?? apiError.detail?.retry_after_ms;
    this.opId = apiError.detail?.op_id;
  }
}

export interface HubClientOptions {
  baseUrl?: string;
  botId?: string;
  onUnauthorized?: (error: HubRequestError) => void;
}

export interface HubRequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
  opId?: string;
}

export interface SearchParams {
  q: string;
  layer?: string;
  status?: string;
  desk?: string;
  project_id?: string;
  since?: string;
  cursor?: string;
  limit?: number;
}

/** 从 URL 查询串提取显式指定的 bot_id（兼容 /login?returnTo=... 内嵌的 bot_id）。 */
export function extractBotIdFromSearch(search: string): string | null {
  const raw = search.startsWith('?') ? search.slice(1) : search;
  if (!raw) return null;
  const params = new URLSearchParams(raw);
  const direct = params.get('bot_id')?.trim();
  if (direct) return direct;
  const returnTo = params.get('returnTo')?.trim();
  if (returnTo && returnTo.includes('?')) {
    const qIdx = returnTo.indexOf('?');
    const hashIdx = returnTo.indexOf('#', qIdx);
    const nestedSearch =
      hashIdx >= 0 ? returnTo.slice(qIdx + 1, hashIdx) : returnTo.slice(qIdx + 1);
    const nested = new URLSearchParams(nestedSearch).get('bot_id')?.trim();
    if (nested) return nested;
  }
  return null;
}

export interface HubClient {
  getBotId(): string;
  setBotId(botId: string | null | undefined): void;
  request<T>(path: string, options?: HubRequestOptions): Promise<T>;
  getBootstrap(signal?: AbortSignal): Promise<BootstrapPayload>;
  sendOp(req: HubOpRequest, opId?: string, signal?: AbortSignal): Promise<HubOpResponse>;
  getTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity>;
  getTopicByNumber(num: number, signal?: AbortSignal): Promise<TopicEntity>;
  getTopicTurns(
    topicId: string,
    opts?: { beforeJobId?: string; limit?: number; foldWork?: boolean; signal?: AbortSignal },
  ): Promise<TopicTurnsResponse>;
  getTurn(jobKey: string, signal?: AbortSignal): Promise<TurnEntity>;
  getTurnSteps(
    jobKey: string,
    afterSeq?: number,
    signal?: AbortSignal,
    limit?: number,
  ): Promise<TurnStepsResponse>;
  getProject(projectId: string, signal?: AbortSignal): Promise<ProjectEntity>;
  getQuestion(token: string, signal?: AbortSignal): Promise<QuestionEntity>;
  search(params: SearchParams, signal?: AbortSignal): Promise<SearchResponse>;
  uploadBlob(
    data: Blob | ArrayBuffer | Uint8Array,
    contentType: string,
    signal?: AbortSignal,
  ): Promise<{ blob_id: string; size: number }>;
  blobUrl(blobId: string, variant?: 'thumb' | 'full'): string;
}

function joinUrl(baseUrl: string, path: string): string {
  if (!baseUrl) return path;
  const cleanBase = baseUrl.replace(/\/+$/u, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return `${cleanBase}${cleanPath}`;
}

function hasBotIdQuery(path: string): boolean {
  const qIdx = path.indexOf('?');
  if (qIdx < 0) return false;
  return new URLSearchParams(path.slice(qIdx + 1)).has('bot_id');
}

export function createHubClient(options: HubClientOptions = {}): HubClient {
  const baseUrl = options.baseUrl ?? '';
  let activeBotId = options.botId?.trim() || '';
  let lastBootstrapGeneration = '';

  function appendBotQuery(path: string): string {
    if (!activeBotId || hasBotIdQuery(path)) return path;
    const sep = path.includes('?') ? '&' : '?';
    return `${path}${sep}bot_id=${encodeURIComponent(activeBotId)}`;
  }

  async function request<T>(path: string, init: HubRequestOptions = {}): Promise<T> {
    const method = init.method ?? 'GET';
    const headers = new Headers(init.headers);
    if (!headers.has('Accept')) headers.set('Accept', 'application/json');

    const isMutation = method !== 'GET';
    if (isMutation) {
      headers.set(CSRF_HEADER, CSRF_VALUE);
    }
    if (init.opId) {
      headers.set(OP_ID_HEADER, init.opId);
    }

    let body: BodyInit | undefined;
    if (init.body !== undefined) {
      if (
        init.body instanceof Blob ||
        init.body instanceof ArrayBuffer ||
        ArrayBuffer.isView(init.body) ||
        init.body instanceof FormData ||
        typeof init.body === 'string'
      ) {
        body = init.body as BodyInit;
      } else {
        if (!headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
        body = JSON.stringify(init.body);
      }
    }

    let res: Response;
    try {
      res = await fetch(joinUrl(baseUrl, path), {
        method,
        headers,
        body,
        credentials: 'same-origin',
        signal: init.signal,
      });
    } catch (err) {
      if (init.signal?.aborted) {
        throw err;
      }
      throw new HubRequestError(0, {
        code: 'hub_unavailable',
        message: formatHubErrorMessage(err, NETWORK_ERROR_ZH),
      });
    }

    const contentType = res.headers.get('content-type') ?? '';
    const isJson = JSON_CONTENT_TYPE_RE.test(contentType);
    const acceptHeader = (headers.get('Accept') ?? '').toLowerCase();
    const expectsJson = !acceptHeader || acceptHeader.includes('json');

    let parsed: unknown = null;
    let rawText = '';
    let jsonParseFailed = false;
    if (res.status !== 204 && res.status !== 205) {
      try {
        rawText = await res.text();
      } catch (err) {
        if (init.signal?.aborted) {
          throw err;
        }
        throw new HubRequestError(0, {
          code: 'hub_unavailable',
          message: formatHubErrorMessage(err, NETWORK_ERROR_ZH),
        });
      }
      if (rawText) {
        if (isJson) {
          try {
            parsed = JSON.parse(rawText);
          } catch {
            jsonParseFailed = true;
            parsed = null;
          }
        } else {
          parsed = null;
        }
      }
    }

    if (!res.ok) {
      const trimmedText = rawText.trim();
      const isHtmlContentType = contentType.toLowerCase().includes('text/html');
      const safePlainFallback =
        !isJson &&
        !isHtmlContentType &&
        trimmedText &&
        trimmedText.length <= 200 &&
        !HTML_SNIPPET_RE.test(trimmedText)
          ? trimmedText
          : res.statusText || `请求失败（HTTP ${res.status}）`;
      const apiError = normalizeHubApiError(parsed, res.status, safePlainFallback);
      const err = new HubRequestError(
        res.status,
        apiError,
        parseRetryAfterMs(res.headers.get('retry-after')),
      );
      if (res.status === 401) {
        options.onUnauthorized?.(err);
      }
      throw err;
    }

    if (res.status !== 204 && res.status !== 205 && expectsJson) {
      if (!isJson || jsonParseFailed || !rawText.trim()) {
        throw new HubRequestError(res.status, {
          code: 'hub_unavailable',
          message: '服务端返回了非预期的响应格式',
        });
      }
    }

    if (res.status !== 204 && res.status !== 205 && !expectsJson && !isJson) {
      return rawText as unknown as T;
    }

    return parsed as T;
  }

  return {
    getBotId(): string {
      return activeBotId;
    },

    setBotId(botId: string | null | undefined): void {
      const next = typeof botId === 'string' ? botId.trim() : '';
      if (next !== activeBotId) {
        activeBotId = next;
        lastBootstrapGeneration = '';
      }
    },

    request,

    async getBootstrap(signal?: AbortSignal): Promise<BootstrapPayload> {
      const requestedBotId = activeBotId;
      const payload = await request<BootstrapPayload>(appendBotQuery(BOOTSTRAP_PATH), {
        method: 'GET',
        signal,
      });
      const returnedBotId = typeof payload?.bot_id === 'string' ? payload.bot_id.trim() : '';
      if (requestedBotId && returnedBotId && returnedBotId !== requestedBotId) {
        const sameGen =
          Boolean(lastBootstrapGeneration) &&
          typeof payload.generation === 'string' &&
          payload.generation === lastBootstrapGeneration;
        throw new HubRequestError(409, {
          code: 'bad_request',
          message: sameGen
            ? `同代重同步时服务端返回了不同机器人（当前固定为 ${requestedBotId}，收到 ${returnedBotId}），已阻止静默切换`
            : `当前工作区固定在机器人 ${requestedBotId}，服务端返回了 ${returnedBotId}，已阻止静默切换`,
        });
      }
      if (!activeBotId && returnedBotId) {
        activeBotId = returnedBotId;
      }
      if (typeof payload?.generation === 'string' && payload.generation) {
        lastBootstrapGeneration = payload.generation;
      }
      return payload;
    },

    async sendOp(req: HubOpRequest, opId?: string, signal?: AbortSignal): Promise<HubOpResponse> {
      if (!isWriteOpKind(req.kind)) {
        throw new HubRequestError(400, {
          code: 'unsupported_op',
          message: `不支持的写操作类型：${String(req.kind)}`,
        });
      }
      const targetBotRaw = (req.target as { bot_id?: unknown } | undefined)?.bot_id;
      const targetBotId = typeof targetBotRaw === 'string' ? targetBotRaw.trim() : '';
      if (activeBotId && targetBotId && targetBotId !== activeBotId) {
        throw new HubRequestError(400, {
          code: 'bad_request',
          message: `写操作目标机器人（${targetBotId}）与当前工作区固定机器人（${activeBotId}）不一致`,
        });
      }
      const resolvedOpId = opId && opId.trim() ? opId.trim() : generateOpId();
      if (!OP_ID_PATTERN.test(resolvedOpId)) {
        throw new HubRequestError(400, {
          code: 'bad_request',
          message: '操作号（op_id）格式无效，须为 8–64 位字母数字下划线或连字符',
        });
      }
      return request<HubOpResponse>(appendBotQuery(OPS_PATH), {
        method: 'POST',
        body: req,
        opId: resolvedOpId,
        signal,
      });
    },

    getTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity> {
      return request<TopicEntity>(
        appendBotQuery(`${API_PREFIX}/topics/${encodeURIComponent(topicId)}`),
        {
          method: 'GET',
          signal,
        },
      );
    },

    getTopicByNumber(num: number, signal?: AbortSignal): Promise<TopicEntity> {
      const cleanNum = Math.trunc(num);
      return request<TopicEntity>(
        appendBotQuery(`${API_PREFIX}/topics/by-number/${cleanNum}`),
        {
          method: 'GET',
          signal,
        },
      );
    },

    getTopicTurns(
      topicId: string,
      opts?: { beforeJobId?: string; limit?: number; foldWork?: boolean; signal?: AbortSignal },
    ): Promise<TopicTurnsResponse> {
      const qs = new URLSearchParams();
      if (opts?.beforeJobId) qs.set('before_job_id', opts.beforeJobId);
      if (opts?.limit !== undefined) qs.set('limit', String(opts.limit));
      if (opts?.foldWork) qs.set('fold_work', '1');
      const suffix = qs.toString() ? `?${qs.toString()}` : '';
      return request<TopicTurnsResponse>(
        appendBotQuery(`${API_PREFIX}/topics/${encodeURIComponent(topicId)}/turns${suffix}`),
        { method: 'GET', signal: opts?.signal },
      );
    },

    getTurn(jobKey: string, signal?: AbortSignal): Promise<TurnEntity> {
      return request<TurnEntity>(
        appendBotQuery(`${API_PREFIX}/turns/${encodeURIComponent(jobKey)}`),
        { method: 'GET', signal },
      );
    },

    getTurnSteps(
      jobKey: string,
      afterSeq?: number,
      signal?: AbortSignal,
      limit?: number,
    ): Promise<TurnStepsResponse> {
      const qs = new URLSearchParams();
      if (afterSeq !== undefined) qs.set('after_seq', String(Math.max(0, Math.trunc(afterSeq))));
      if (limit !== undefined) qs.set('limit', String(Math.max(1, Math.trunc(limit))));
      const suffix = qs.toString() ? `?${qs.toString()}` : '';
      return request<TurnStepsResponse>(
        appendBotQuery(`${API_PREFIX}/turns/${encodeURIComponent(jobKey)}/steps${suffix}`),
        { method: 'GET', signal },
      );
    },

    getProject(projectId: string, signal?: AbortSignal): Promise<ProjectEntity> {
      return request<ProjectEntity>(
        appendBotQuery(`${API_PREFIX}/projects/${encodeURIComponent(projectId)}`),
        {
          method: 'GET',
          signal,
        },
      );
    },

    getQuestion(token: string, signal?: AbortSignal): Promise<QuestionEntity> {
      return request<QuestionEntity>(
        appendBotQuery(`${API_PREFIX}/questions/${encodeURIComponent(token)}`),
        {
          method: 'GET',
          signal,
        },
      );
    },

    search(params: SearchParams, signal?: AbortSignal): Promise<SearchResponse> {
      const qs = new URLSearchParams();
      qs.set('q', params.q);
      if (params.layer) qs.set('layer', params.layer);
      if (params.status) qs.set('status', params.status);
      if (params.desk) qs.set('desk', params.desk);
      if (params.project_id) qs.set('project_id', params.project_id);
      if (params.since) qs.set('since', params.since);
      if (params.cursor) qs.set('cursor', params.cursor);
      if (params.limit !== undefined) qs.set('limit', String(params.limit));
      return request<SearchResponse>(appendBotQuery(`${API_PREFIX}/search?${qs.toString()}`), {
        method: 'GET',
        signal,
      });
    },

    uploadBlob(
      data: Blob | ArrayBuffer | Uint8Array,
      contentType: string,
      signal?: AbortSignal,
    ): Promise<{ blob_id: string; size: number }> {
      return request<{ blob_id: string; size: number }>(UPLOADS_PATH, {
        method: 'POST',
        body: data,
        headers: { 'Content-Type': contentType },
        signal,
      });
    },

    blobUrl(blobId: string, variant: 'thumb' | 'full' = 'full'): string {
      return joinUrl(baseUrl, `${BLOBS_PATH}/${encodeURIComponent(blobId)}?v=${variant}`);
    },
  };
}
