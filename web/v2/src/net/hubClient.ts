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
  type TurnEntity,
  type TurnStepEntity,
  type WsResyncReason,
  WS_RESYNC_REASONS,
} from '@v2/shared';

const WRITE_OP_SET: ReadonlySet<string> = new Set(HUB_WRITE_OPS);
const ERROR_CODE_SET: ReadonlySet<string> = new Set(HUB_ERROR_CODES);
const RESYNC_REASON_SET: ReadonlySet<string> = new Set(WS_RESYNC_REASONS);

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

function parseErrorDetail(raw: unknown): HubApiError['detail'] | undefined {
  if (!raw || typeof raw !== 'object') return undefined;
  const obj = raw as Record<string, unknown>;
  const detail: NonNullable<HubApiError['detail']> = {};
  if (typeof obj.reason === 'string' && RESYNC_REASON_SET.has(obj.reason)) {
    detail.reason = obj.reason as WsResyncReason;
  }
  if (typeof obj.generation === 'string' && obj.generation) {
    detail.generation = obj.generation;
  }
  const minSeq = asNumber(obj.min_seq);
  if (minSeq !== undefined) detail.min_seq = minSeq;
  const headSeq = asNumber(obj.head_seq);
  if (headSeq !== undefined) detail.head_seq = headSeq;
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

/** 在网络外边界归一化服务端错误响应为标准 HubApiError（保留嵌套 detail）。 */
export function normalizeHubApiError(body: unknown, status: number, fallbackMessage?: string): HubApiError {
  const root =
    body && typeof body === 'object' && 'error' in body && body.error && typeof body.error === 'object'
      ? (body.error as Record<string, unknown>)
      : body && typeof body === 'object'
        ? (body as Record<string, unknown>)
        : null;

  const rawCode = root && typeof root.code === 'string' ? root.code : '';
  const code: HubErrorCode = ERROR_CODE_SET.has(rawCode)
    ? (rawCode as HubErrorCode)
    : fallbackErrorCode(status);
  const message =
    root && typeof root.message === 'string' && root.message.trim()
      ? root.message
      : fallbackMessage || `请求失败（HTTP ${status}）`;
  const detail = root ? parseErrorDetail(root.detail) : undefined;
  return detail ? { code, message, detail } : { code, message };
}

function parseRetryAfterMs(header: string | null): number | undefined {
  if (!header) return undefined;
  const seconds = Number(header.trim());
  if (Number.isFinite(seconds) && seconds >= 0) return Math.round(seconds * 1000);
  const dateMs = Date.parse(header);
  if (!Number.isNaN(dateMs)) return Math.max(0, dateMs - Date.now());
  return undefined;
}

export class HubRequestError extends Error {
  readonly status: number;
  readonly apiError: HubApiError;
  readonly code: HubErrorCode;
  readonly detail?: HubApiError['detail'];
  readonly retryAfterMs?: number;

  constructor(status: number, apiError: HubApiError, retryAfterMs?: number) {
    super(apiError.message);
    this.name = 'HubRequestError';
    this.status = status;
    this.apiError = apiError;
    this.code = apiError.code;
    this.detail = apiError.detail;
    this.retryAfterMs = retryAfterMs;
  }
}

export interface HubClientOptions {
  baseUrl?: string;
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

export interface HubClient {
  request<T>(path: string, options?: HubRequestOptions): Promise<T>;
  getBootstrap(signal?: AbortSignal): Promise<BootstrapPayload>;
  sendOp(req: HubOpRequest, opId?: string, signal?: AbortSignal): Promise<HubOpResponse>;
  getTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity>;
  getTopicByNumber(num: number, signal?: AbortSignal): Promise<TopicEntity>;
  getTopicTurns(
    topicId: string,
    opts?: { beforeJobId?: string; limit?: number; foldWork?: boolean; signal?: AbortSignal },
  ): Promise<{ items: TurnEntity[]; has_more?: boolean }>;
  getTurnSteps(
    jobKey: string,
    afterSeq?: number,
    signal?: AbortSignal,
  ): Promise<{ items: TurnStepEntity[] }>;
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

export function createHubClient(options: HubClientOptions = {}): HubClient {
  const baseUrl = options.baseUrl ?? '';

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

    const res = await fetch(joinUrl(baseUrl, path), {
      method,
      headers,
      body,
      credentials: 'same-origin',
      signal: init.signal,
    });

    const contentType = res.headers.get('content-type') ?? '';
    const isJson = contentType.includes('application/json');
    let parsed: unknown = null;
    if (res.status !== 204) {
      const text = await res.text();
      if (text) {
        if (isJson) {
          try {
            parsed = JSON.parse(text);
          } catch {
            parsed = { message: text };
          }
        } else {
          parsed = { message: text };
        }
      }
    }

    if (!res.ok) {
      const apiError = normalizeHubApiError(parsed, res.status, res.statusText);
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

    return parsed as T;
  }

  return {
    request,

    getBootstrap(signal?: AbortSignal): Promise<BootstrapPayload> {
      return request<BootstrapPayload>(BOOTSTRAP_PATH, { method: 'GET', signal });
    },

    sendOp(req: HubOpRequest, opId?: string, signal?: AbortSignal): Promise<HubOpResponse> {
      if (!isWriteOpKind(req.kind)) {
        throw new HubRequestError(400, {
          code: 'unsupported_op',
          message: `不支持的写操作类型：${String(req.kind)}`,
        });
      }
      const resolvedOpId = opId && opId.trim() ? opId.trim() : generateOpId();
      return request<HubOpResponse>(OPS_PATH, {
        method: 'POST',
        body: req,
        opId: resolvedOpId,
        signal,
      });
    },

    getTopic(topicId: string, signal?: AbortSignal): Promise<TopicEntity> {
      return request<TopicEntity>(`${API_PREFIX}/topics/${encodeURIComponent(topicId)}`, {
        method: 'GET',
        signal,
      });
    },

    getTopicByNumber(num: number, signal?: AbortSignal): Promise<TopicEntity> {
      const cleanNum = Math.trunc(num);
      return request<TopicEntity>(`${API_PREFIX}/topics/by-number/${cleanNum}`, {
        method: 'GET',
        signal,
      });
    },

    getTopicTurns(
      topicId: string,
      opts?: { beforeJobId?: string; limit?: number; foldWork?: boolean; signal?: AbortSignal },
    ): Promise<{ items: TurnEntity[]; has_more?: boolean }> {
      const qs = new URLSearchParams();
      if (opts?.beforeJobId) qs.set('before_job_id', opts.beforeJobId);
      if (opts?.limit !== undefined) qs.set('limit', String(opts.limit));
      if (opts?.foldWork) qs.set('fold_work', '1');
      const suffix = qs.toString() ? `?${qs.toString()}` : '';
      return request<{ items: TurnEntity[]; has_more?: boolean }>(
        `${API_PREFIX}/topics/${encodeURIComponent(topicId)}/turns${suffix}`,
        { method: 'GET', signal: opts?.signal },
      );
    },

    getTurnSteps(
      jobKey: string,
      afterSeq?: number,
      signal?: AbortSignal,
    ): Promise<{ items: TurnStepEntity[] }> {
      const suffix = afterSeq !== undefined ? `?after_seq=${Math.max(0, Math.trunc(afterSeq))}` : '';
      return request<{ items: TurnStepEntity[] }>(
        `${API_PREFIX}/turns/${encodeURIComponent(jobKey)}/steps${suffix}`,
        { method: 'GET', signal },
      );
    },

    getProject(projectId: string, signal?: AbortSignal): Promise<ProjectEntity> {
      return request<ProjectEntity>(`${API_PREFIX}/projects/${encodeURIComponent(projectId)}`, {
        method: 'GET',
        signal,
      });
    },

    getQuestion(token: string, signal?: AbortSignal): Promise<QuestionEntity> {
      return request<QuestionEntity>(`${API_PREFIX}/questions/${encodeURIComponent(token)}`, {
        method: 'GET',
        signal,
      });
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
      return request<SearchResponse>(`${API_PREFIX}/search?${qs.toString()}`, {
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
