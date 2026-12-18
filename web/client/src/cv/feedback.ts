/**
 * 一键反馈 v1 前端纯逻辑（数据约定 v107）：
 * - 分类/状态/来源/转交文案与状态色映射（不含 DOM / React 依赖，便于 Node 直跑单测）
 * - 表单与截图校验、发件 payload 构造、旧服务端 400 降级判定
 * - /api/uploads 分段上传 + POST /api/outbox?wait=8 + GET /api/outbox/:opId?wait=8 轮询编排
 * - 将回执 data.feedback 乐观插到「我的反馈」缓存顶部并去重
 */
import {
  FEEDBACK_CATEGORIES,
  FEEDBACK_LIMITS,
  FEEDBACK_STATES,
  type FeedbackCategory,
  type FeedbackData,
  type FeedbackItem,
  type FeedbackResponse,
  type FeedbackState,
  type FeedbackSubmitPayload,
  type FeedbackSubmitResult,
  type FeedbackVia,
  type OutboxRequest,
  type OutboxResponse,
  type OutboxStatus,
  type SayFile,
  type SettingsTab,
  type UploadDoneResponse,
  type UploadPartRequest,
  type UploadStartRequest,
  type UploadStartResponse,
} from '@shared/api.interface';
import type { FeedbackFetchResult } from '@client/src/api/workbench';
import { canDo } from './webOps';
import { errorText } from './format';
import { plainReceipt } from './opWords';
import { pollGap } from './opTrack';
import {
  isRetryableUploadError,
  partBytesOf,
  partRange,
  sleepWithSignal,
  uploadRetryDelayMs,
} from './uploadParts';

export const FEEDBACK_TAB: SettingsTab = { key: 'feedback', label: '我的反馈' };

export const FEEDBACK_WAIT_S = 8;
export const FEEDBACK_TIMEOUT_MS = 65_000;
export const FEEDBACK_LIST_MAX = 50;

export const DEFAULT_FEEDBACK_CATEGORIES: readonly { key: FeedbackCategory; words: string }[] = [
  { key: 'bug', words: '出错了' },
  { key: 'stuck', words: '停住了' },
  { key: 'slow', words: '太慢' },
  { key: 'ux', words: '不好用' },
  { key: 'idea', words: '建议' },
  { key: 'other', words: '其他' },
];

export const FEEDBACK_CATEGORY_WORDS: Readonly<Record<FeedbackCategory, string>> = {
  bug: '出错了',
  stuck: '停住了',
  slow: '太慢',
  ux: '不好用',
  idea: '建议',
  other: '其他',
};

export const FEEDBACK_STATE_WORDS: Readonly<Record<FeedbackState, string>> = {
  received: '已收到',
  investigating: '排查中',
  concluded: '有结论',
  merged: '修复已合入',
  released: '已上线',
  wontfix: '不修',
};

export const FEEDBACK_VIA_WORDS: Readonly<Record<FeedbackVia, string>> = {
  card: '任务卡',
  slash: '飞书 /反馈',
  web: '网页',
};

export const FEEDBACK_HANDED_NOTE: Readonly<Record<string, string>> = {
  sending: '正在转给管家安排排查…',
  no_butler: '已记下反馈，但管家未开启，暂未转出排查',
  failed: '已记下反馈，但转给管家时出错，暂未自动重试',
  uncertain: '已记下反馈，转给管家的结果不确定',
  not_queued: '已记下反馈，暂未排入管家队列',
};

/** 反馈状态徽标语义档位：遵循 UI 规范（橙只给等你/可能卡住、红只给停住了），这里仅用中性灰/蓝/品牌/绿 */
export type FeedbackBadgeTone = 'muted' | 'active' | 'brand' | 'ok';

export function feedbackStateTone(state: FeedbackState): FeedbackBadgeTone {
  if (state === 'investigating') return 'active';
  if (state === 'concluded') return 'brand';
  if (state === 'merged' || state === 'released') return 'ok';
  return 'muted';
}

export function isFeedbackTerminal(state: FeedbackState): boolean {
  return state === 'released' || state === 'wontfix';
}

/** 列表筛选档位：全部 / 处理中（非终态）/ 已结束（已上线或不修） */
export type FeedbackListFilter = 'all' | 'open' | 'done';

export function filterFeedbackItems(items: readonly FeedbackItem[], filter: FeedbackListFilter): FeedbackItem[] {
  if (filter === 'open') return items.filter((x) => !isFeedbackTerminal(x.state));
  if (filter === 'done') return items.filter((x) => isFeedbackTerminal(x.state));
  return [...items];
}

export function feedbackListVisible(ops: readonly string[] | null | undefined, result?: FeedbackFetchResult): boolean {
  if (result && !result.supported) return false;
  return canDo(ops, 'feedback_submit');
}

/** 与后端一致的 Unicode 码点计数（汉字与表情不拆半个） */
export const countChars = (s: string): number => Array.from(s).length;

/** 把 TurnView.job_id（字符串或数字）解析成后端要求的正整数任务号 */
export function parsePositiveJobId(raw: string | number | null | undefined): number | undefined {
  if (typeof raw === 'number') return Number.isInteger(raw) && raw > 0 ? raw : undefined;
  if (typeof raw !== 'string') return undefined;
  const trimmed: string = raw.trim();
  if (!/^[1-9]\d{0,11}$/u.test(trimmed)) return undefined;
  const n: number = Number(trimmed);
  return Number.isSafeInteger(n) && n > 0 ? n : undefined;
}

export interface FeedbackLimits {
  text: number;
  images: number;
  image_bytes: number;
  image_mimes: readonly string[];
}

export function resolveFeedbackLimits(data?: FeedbackData | null): FeedbackLimits {
  const lim = data?.limits;
  if (!lim) return FEEDBACK_LIMITS;
  return {
    text: lim.text > 0 ? lim.text : FEEDBACK_LIMITS.text,
    images: lim.images > 0 ? lim.images : FEEDBACK_LIMITS.images,
    image_bytes: lim.image_bytes > 0 ? lim.image_bytes : FEEDBACK_LIMITS.image_bytes,
    image_mimes: Array.isArray(lim.image_mimes) && lim.image_mimes.length ? lim.image_mimes : FEEDBACK_LIMITS.image_mimes,
  };
}

export function resolveFeedbackCategories(data?: FeedbackData | null): { key: FeedbackCategory; words: string }[] {
  const list = data?.categories;
  if (!Array.isArray(list) || !list.length) return [...DEFAULT_FEEDBACK_CATEGORIES];
  const valid = list
    .filter((c): c is { key: FeedbackCategory; words: string } =>
      Boolean(c) && (FEEDBACK_CATEGORIES as readonly string[]).includes(c.key),
    )
    .map((c) => ({
      key: c.key,
      words: c.words && c.words !== c.key ? c.words : FEEDBACK_CATEGORY_WORDS[c.key],
    }));
  return valid.length ? valid : [...DEFAULT_FEEDBACK_CATEGORIES];
}

export interface FeedbackDraftShape {
  category: FeedbackCategory;
  text: string;
  topicKey: string;
  jobId?: number;
  imageCount: number;
  masked: boolean;
}

export function validateFeedbackFile(
  file: { name: string; type: string; size: number },
  currentCount: number,
  limits: FeedbackLimits = FEEDBACK_LIMITS,
): string {
  if (currentCount >= limits.images) return `一次最多带 ${limits.images} 张截图`;
  if (!limits.image_mimes.includes(file.type)) return '截图只支持 PNG、JPEG 或 WebP 图片';
  if (!file.size || file.size <= 0) return '这张截图是空的，请换一张再试';
  if (file.size > limits.image_bytes) {
    const mb: number = Math.round((limits.image_bytes / 1024 / 1024) * 10) / 10;
    return `单张截图不能超过 ${mb} MB`;
  }
  if (!file.name || countChars(file.name) > 200) return '截图文件名过长，请重命名后再试';
  return '';
}

export function validateFeedbackForm(draft: FeedbackDraftShape, limits: FeedbackLimits = FEEDBACK_LIMITS): string {
  if (!(FEEDBACK_CATEGORIES as readonly string[]).includes(draft.category)) return '请选择一个反馈分类';
  const trimmed: string = draft.text.trim();
  if (countChars(trimmed) > limits.text) return `描述最多 ${limits.text} 字（当前 ${countChars(trimmed)} 字）`;
  if (!trimmed && !draft.topicKey.trim()) return '未关联话题时，请写一句遇到了什么问题';
  if (draft.imageCount > limits.images) return `一次最多带 ${limits.images} 张截图`;
  if (draft.imageCount > 0 && !draft.masked) return '带截图提交前，请先涂掉密钥、账号并勾选确认';
  return '';
}

export function buildFeedbackOutboxRequest(
  opId: string,
  draft: Omit<FeedbackDraftShape, 'imageCount'>,
  files: readonly SayFile[],
): OutboxRequest {
  const topicKey: string = draft.topicKey.trim();
  const payload: FeedbackSubmitPayload = {
    category: draft.category,
    text: draft.text.trim(),
  };
  if (topicKey && draft.jobId && Number.isInteger(draft.jobId) && draft.jobId > 0) {
    payload.job_id = draft.jobId;
  }
  if (files.length > 0) {
    payload.files = files.map((f) => ({ id: f.id, name: f.name, mime: f.mime, size: f.size }));
    if (draft.masked) payload.masked = true;
  }
  const req: OutboxRequest = {
    op_id: opId,
    kind: 'feedback_submit',
    payload: payload as unknown as Record<string, unknown>,
  };
  if (topicKey) req.topic_key = topicKey;
  return req;
}

export interface FeedbackClassifiedError {
  unsupported: boolean;
  status?: number;
  message: string;
}

const UNSUPPORTED_KIND_RE = /kind\s*不合法|不认识的操作|暂不支持/u;

export function classifyFeedbackError(err: unknown): FeedbackClassifiedError {
  const status: number | undefined = (err as { response?: { status?: number }; status?: number } | null)?.response?.status
    ?? (err as { status?: number } | null)?.status;
  const raw: string = plainReceipt(errorText(err)).trim();
  if (status === 400 && (raw === 'kind 不合法' || UNSUPPORTED_KIND_RE.test(raw))) {
    return {
      unsupported: true,
      status,
      message: '当前网页服务端版本还不支持提交反馈，升级网页服务并刷新后再试。',
    };
  }
  if (status === 404 || status === 501) {
    return {
      unsupported: true,
      status,
      message: '当前网页服务端版本还不支持提交反馈，升级网页服务并刷新后再试。',
    };
  }
  if (status === 409) {
    return { unsupported: false, status, message: raw || '这条反馈已经提交过，请查看「我的反馈」。' };
  }
  if (status && status >= 400 && status < 500) {
    return { unsupported: false, status, message: raw || '提交信息未通过校验，请检查后重试。' };
  }
  return {
    unsupported: false,
    status,
    message: raw ? `没发出去：${raw}` : '网络连接失败，请检查网络后重试。',
  };
}

/** 从发件回执 data 提取 FeedbackItem（形状不符返回 null，交由下一次 GET /api/feedback 校准） */
export function extractFeedbackSubmitItem(data: unknown): FeedbackItem | null {
  if (!data || typeof data !== 'object') return null;
  const fb = (data as Partial<FeedbackSubmitResult>).feedback;
  if (!fb || typeof fb !== 'object') return null;
  if (typeof fb.id !== 'string' || !fb.id) return null;
  if (!(FEEDBACK_STATES as readonly string[]).includes(fb.state)) return null;
  return fb;
}

/** 网页界面不用 emoji 当图标：去掉 Covey 飞书回执开头自带的邮筒 emoji，保留完整中文回执 */
export function stripFeedbackReceiptIcon(message: string): string {
  return plainReceipt(message).replace(/^📮\s*/u, '').trim();
}

/** 把刚提交成功的 FeedbackItem 插到「我的反馈」缓存最前并按 id 去重，维持最近 50 条上限 */
export function mergeFeedbackItem(prev: FeedbackFetchResult | undefined, item: FeedbackItem): FeedbackFetchResult {
  if (prev && !prev.supported) return prev;
  const existingData: FeedbackData | undefined = prev?.supported ? prev.response?.data : undefined;
  const existingItems: readonly FeedbackItem[] = existingData?.items ?? [];
  const had: boolean = existingItems.some((x) => x.id === item.id);
  const nextItems: FeedbackItem[] = [item, ...existingItems.filter((x) => x.id !== item.id)].slice(0, FEEDBACK_LIST_MAX);
  const nextTotal: number = Math.max(
    nextItems.length,
    (existingData?.total ?? existingItems.length) + (had ? 0 : 1),
  );
  const response: FeedbackResponse = {
    rev: prev?.supported && prev.response?.rev ? prev.response.rev : `local-${item.id}-${item.updated_at}`,
    at: new Date().toISOString(),
    data: {
      items: nextItems,
      total: nextTotal,
      categories: existingData?.categories?.length ? existingData.categories : [...DEFAULT_FEEDBACK_CATEGORIES],
      limits: existingData?.limits ?? {
        text: FEEDBACK_LIMITS.text,
        images: FEEDBACK_LIMITS.images,
        image_bytes: FEEDBACK_LIMITS.image_bytes,
        image_mimes: [...FEEDBACK_LIMITS.image_mimes],
      },
    },
  };
  return { supported: true, response };
}

export function bytesToBase64(bytes: Uint8Array): string {
  let bin = '';
  const CHUNK = 8192;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    bin += String.fromCharCode(...bytes.subarray(i, Math.min(i + CHUNK, bytes.length)));
  }
  return btoa(bin);
}

export interface FeedbackUploadApi {
  uploadStart: (body: UploadStartRequest, signal?: AbortSignal) => Promise<UploadStartResponse>;
  uploadPart: (id: string, body: UploadPartRequest, signal?: AbortSignal) => Promise<void>;
  uploadDone: (id: string, signal?: AbortSignal) => Promise<UploadDoneResponse>;
}

const UPLOAD_MAX_ATTEMPTS = 3;

async function withRetry<T>(fn: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  let lastErr: unknown;
  for (let attempt = 0; attempt < UPLOAD_MAX_ATTEMPTS; attempt += 1) {
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');
    try {
      return await fn();
    } catch (err: unknown) {
      lastErr = err;
      if (attempt >= UPLOAD_MAX_ATTEMPTS - 1 || !isRetryableUploadError(err)) throw err;
      await sleepWithSignal(uploadRetryDelayMs(err, attempt), signal);
    }
  }
  throw lastErr;
}

/** 经 /api/uploads 三段式上传单张已打码截图，返回精确的 SayFile {id, name, mime, size} */
export async function uploadFeedbackFile(
  file: Blob & { name: string; type: string; size: number },
  api: FeedbackUploadApi,
  signal?: AbortSignal,
): Promise<SayFile> {
  const start = await withRetry(
    () => api.uploadStart({ name: file.name, mime: file.type, size: file.size }, signal),
    signal,
  );
  const partBytes: number = partBytesOf(start, file.size);
  const totalParts: number = Math.max(1, start.parts || Math.ceil(file.size / partBytes));
  for (let n = 0; n < totalParts; n += 1) {
    const [lo, hi] = partRange(n, partBytes, file.size);
    const slice: Blob = file.slice(lo, hi);
    const buf: ArrayBuffer = await slice.arrayBuffer();
    const b64: string = bytesToBase64(new Uint8Array(buf));
    await withRetry(() => api.uploadPart(start.id, { n, data: b64 }, signal), signal);
  }
  return withRetry(() => api.uploadDone(start.id, signal), signal);
}

export interface FeedbackSubmitApi {
  postOutbox: (body: OutboxRequest, wait?: number, signal?: AbortSignal) => Promise<OutboxResponse>;
  fetchOutboxStatus: (opId: string, wait?: number, signal?: AbortSignal) => Promise<OutboxStatus>;
}

export type FeedbackSubmitOutcome =
  | { phase: 'done'; opId: string; message: string; item: FeedbackItem | null }
  | { phase: 'failed'; opId: string; message: string }
  | { phase: 'unsupported'; message: string }
  | { phase: 'unsent'; message: string }
  | { phase: 'timeout'; opId: string; message: string };

/** 发送 feedback_submit 并长轮询回执（POST ?wait=8 → GET ?wait=8），识别旧服务端 400 并提取一次性 data.feedback */
export async function submitFeedbackOp(
  api: FeedbackSubmitApi,
  req: OutboxRequest,
  opts?: { signal?: AbortSignal; timeoutMs?: number; waitSec?: number },
): Promise<FeedbackSubmitOutcome> {
  const waitSec: number = opts?.waitSec ?? FEEDBACK_WAIT_S;
  const timeoutMs: number = opts?.timeoutMs ?? FEEDBACK_TIMEOUT_MS;
  const signal: AbortSignal | undefined = opts?.signal;
  const deadline: number = Date.now() + timeoutMs;

  let posted: OutboxResponse | null = null;
  let dupMessage = '';
  try {
    posted = await api.postOutbox(req, waitSec, signal);
  } catch (err: unknown) {
    if (signal?.aborted) return { phase: 'unsent', message: '已取消提交' };
    const classified = classifyFeedbackError(err);
    // 409 说明同 op_id 已进发件箱（如超时/断网后用同一草稿号重试）：直接转 GET 续查回执，不重复建单
    if (classified.status !== 409) {
      return classified.unsupported
        ? { phase: 'unsupported', message: classified.message }
        : { phase: 'unsent', message: classified.message };
    }
    dupMessage = classified.message;
  }

  const opId: string = posted?.op_id || req.op_id;
  if (posted?.state === 'failed') {
    return { phase: 'failed', opId, message: stripFeedbackReceiptIcon(posted.message) || '提交未完成，请稍后重试' };
  }
  const postedItem: FeedbackItem | null = posted ? extractFeedbackSubmitItem(posted.data) : null;
  if (posted?.state === 'done' && postedItem) {
    return { phase: 'done', opId, message: stripFeedbackReceiptIcon(posted.message) || '已收到你的反馈', item: postedItem };
  }

  for (let i = 0; Date.now() < deadline; i += 1) {
    if (signal?.aborted) return { phase: 'unsent', message: '已取消提交' };
    const gap: number = posted === null && i === 0 ? 0 : pollGap(i);
    if (gap > 0) {
      try {
        await sleepWithSignal(Math.min(gap, Math.max(0, deadline - Date.now())), signal);
      } catch {
        return { phase: 'unsent', message: '已取消提交' };
      }
    }
    if (Date.now() >= deadline) break;
    const remSec: number = Math.max(1, Math.min(waitSec, Math.ceil((deadline - Date.now()) / 1000)));
    try {
      const st = await api.fetchOutboxStatus(opId, posted?.state === 'done' ? 0 : remSec, signal);
      if (st.state === 'done') {
        return {
          phase: 'done',
          opId,
          message: stripFeedbackReceiptIcon(st.message || posted?.message || '') || '已收到你的反馈',
          item: extractFeedbackSubmitItem(st.data) ?? postedItem,
        };
      }
      if (st.state === 'failed') {
        return { phase: 'failed', opId, message: stripFeedbackReceiptIcon(st.message) || '提交未完成，请稍后重试' };
      }
    } catch (err: unknown) {
      if (signal?.aborted) return { phase: 'unsent', message: '已取消提交' };
      const stCode: number | undefined = (err as { response?: { status?: number }; status?: number } | null)?.response?.status
        ?? (err as { status?: number } | null)?.status;
      if (stCode === 404 && posted?.state === 'done') {
        return { phase: 'done', opId, message: stripFeedbackReceiptIcon(posted.message) || '已收到你的反馈', item: postedItem };
      }
      if (stCode === 404 && posted === null) {
        return { phase: 'unsent', message: dupMessage || '这条反馈已经提交过，请查看「我的反馈」。' };
      }
    }
  }

  return {
    phase: 'timeout',
    opId,
    message: 'Covey 还没回音：反馈已留在发件箱里，可直接再点“提交反馈”继续查回执（不会重复建单）。',
  };
}

let seq = 0;
export function newFeedbackOpId(): string {
  seq += 1;
  return `fb-${Date.now()}-${seq}`;
}

export function formatFeedbackBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
