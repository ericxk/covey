/**
 * 网页战报图一键发到本人飞书私聊（数据约定 v104，usage_report_dm）：
 * - 入口双条件：settings.ops 含 usage_report_dm 且 settings.feishu_enabled 为真；
 * - 校验当前海报 PNG 非空、类型为 image/png、大小不超过 USAGE_REPORT_PNG_MAX_BYTES（10 MB），
 *   经现有 /api/uploads 分段上传，再构造只含 { files: [SayFile] }、不带话题和专项的发件请求；
 * - 回执处理：done 提示已发私聊，failed 原样显示后端 message，超时和网络失败走 opWords 统一口径。
 */
import {
  USAGE_REPORT_PNG_MAX_BYTES,
  type OutboxRequest,
  type SayFile,
  type UploadDoneResponse,
  type UploadPartRequest,
  type UploadStartRequest,
  type UploadStartResponse,
} from '@shared/api.interface';
import { opWords, plainReceipt, type OpPhase } from './opWords';
import { isRetryableUploadError, partBytesOf, partRange, sleepWithSignal, uploadRetryDelayMs } from './uploadParts';
import { canDo } from './webOps';

const UPLOAD_RETRIES = 2;
const B64_CHUNK_BYTES = 0x8000;

export interface UsageReportUploadApi {
  start: (body: UploadStartRequest, signal?: AbortSignal) => Promise<UploadStartResponse>;
  part: (id: string, body: UploadPartRequest, signal?: AbortSignal) => Promise<void>;
  done: (id: string, signal?: AbortSignal) => Promise<UploadDoneResponse>;
}

export interface UsageReportDmOutcome {
  tone: 'ok' | 'warn' | 'err';
  text: string;
}

/** 仅在 Covey 声明支持 usage_report_dm 且启用了飞书渠道时展示「发到飞书」按钮 */
export function canSendUsageReportToFeishu(
  settings: { ops?: readonly string[] | null; feishu_enabled?: boolean } | null | undefined,
): boolean {
  return Boolean(settings && settings.feishu_enabled === true && canDo(settings.ops, 'usage_report_dm'));
}

/** 将二进制切片编码为 base64（浏览器优先走 FileReader，Node 单测环境回落到 arrayBuffer） */
export async function blobToBase64(blob: Blob): Promise<string> {
  if (typeof FileReader !== 'undefined') {
    return new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const result: string = String(reader.result ?? '');
        resolve(result.slice(result.indexOf(',') + 1));
      };
      reader.onerror = () => reject(reader.error ?? new Error('读不了这张战报图'));
      reader.readAsDataURL(blob);
    });
  }
  const bytes = new Uint8Array(await blob.arrayBuffer());
  let binary = '';
  for (let i = 0; i < bytes.length; i += B64_CHUNK_BYTES) {
    binary += String.fromCharCode(...bytes.subarray(i, i + B64_CHUNK_BYTES));
  }
  return btoa(binary);
}

async function withUploadRetry<T>(fn: () => Promise<T>, signal?: AbortSignal): Promise<T> {
  let last: unknown;
  for (let attempt = 0; attempt <= UPLOAD_RETRIES; attempt += 1) {
    if (signal?.aborted) {
      const err = new Error('上传已取消');
      err.name = 'AbortError';
      throw err;
    }
    try {
      return await fn();
    } catch (err) {
      last = err;
      if (signal?.aborted || !isRetryableUploadError(err) || attempt === UPLOAD_RETRIES) throw err;
      await sleepWithSignal(uploadRetryDelayMs(err, attempt), signal);
    }
  }
  throw last;
}

/** 校验并经 /api/uploads 分段上传当前战报 PNG，返回只含标准四字段的 SayFile */
export async function uploadPngParts(
  blob: Blob,
  filename: string,
  api: UsageReportUploadApi,
  signal?: AbortSignal,
): Promise<SayFile> {
  if (!blob || blob.size <= 0) {
    throw new Error('生成的战报图为空，请稍后重试');
  }
  if (blob.size > USAGE_REPORT_PNG_MAX_BYTES) {
    throw new Error('这张战报图超过 10 MB 上限，暂时发不了飞书');
  }
  if (blob.type && blob.type !== 'image/png') {
    throw new Error('战报图不是 PNG 格式，没发出去');
  }
  const cleanName = filename.trim() || 'covey-usage-report.png';
  const started = await withUploadRetry(
    () => api.start({ name: cleanName, mime: 'image/png', size: blob.size }, signal),
    signal,
  );
  const each: number = partBytesOf(started, blob.size);
  for (let n = 0; n < started.parts; n += 1) {
    const [from, to] = partRange(n, each, blob.size);
    const data: string = await blobToBase64(blob.slice(from, to));
    await withUploadRetry(() => api.part(started.id, { n, data }, signal), signal);
  }
  const uploaded: SayFile = await withUploadRetry(() => api.done(started.id, signal), signal);
  return {
    id: uploaded.id,
    name: uploaded.name,
    mime: uploaded.mime || 'image/png',
    size: uploaded.size,
  };
}

/** 严格按 v104 契约构造 usage_report_dm 发件请求：不带话题与专项，payload 只留单张 files */
export function buildUsageReportDmRequest(opId: string, file: SayFile): OutboxRequest {
  return {
    op_id: opId,
    kind: 'usage_report_dm',
    payload: {
      files: [{
        id: file.id,
        name: file.name,
        mime: file.mime,
        size: file.size,
      }],
    },
  };
}

/** 整理 usage_report_dm 回执提示：成功提示已发私聊，failed 原样显示后端 message */
export function formatUsageReportDmOutcome(
  result: { phase: Extract<OpPhase, 'done' | 'failed' | 'unsent' | 'timeout'>; message?: string | null },
): UsageReportDmOutcome {
  if (result.phase === 'done') {
    return {
      tone: 'ok',
      text: plainReceipt(result.message) || '已发到你和机器人的飞书私聊',
    };
  }
  if (result.phase === 'failed') {
    const raw = String(result.message ?? '').trim();
    return {
      tone: 'err',
      text: raw || opWords('failed', result.message),
    };
  }
  if (result.phase === 'timeout') {
    return {
      tone: 'warn',
      text: opWords('timeout'),
    };
  }
  return {
    tone: 'err',
    text: opWords('unsent', result.message),
  };
}
