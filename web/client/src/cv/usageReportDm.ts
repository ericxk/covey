/**
 * 网页战报图一键发到本人飞书私聊（数据约定 v104，usage_report_dm）：
 * - 入口双条件：settings.ops 含 usage_report_dm 且 settings.feishu_enabled 为真；
 * - 校验当前海报 PNG 非空、类型为 image/png、大小不超过 USAGE_REPORT_PNG_MAX_BYTES（10 MB），
 *   经现有 /api/uploads 分段上传，再构造只含 { files: [SayFile] }、不带话题和专项的发件请求；
 * - 回执处理：done 提示已发私聊，failed 原样显示后端 message，超时和网络失败走 opWords 统一口径；
 * - 一张图一单，按站点、账号和图的摘要记在 localStorage（UsageReportDmPending）：上传前先认领（定下 op_id 和认领的页面），
 *   上传完核对还是自己的才发；刷新、重新进页面、别的标签页打开时接着等原来的 op_id，不再新发一单；
 *   第一次 POST 报 5xx、断连这类说不准收没收下的，也按原 op_id 查回执；等满还没确认的只说可能已经发到了，
 *   要再发得明确点「仍要再发一次」。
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
import { hash } from '@client/src/data/snapCache';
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

/* ---------- 一张图一单：上传前认领，刷新、重新进页面后接着等，不重复发 ---------- */

/** 发到飞书的一单。digest 是这张图的摘要（同一段 SVG 画出的 PNG 一样）；opId 认领时就定下，上传完用它发；
 *  owner 是认领它的页面（每次打开页面一个随机号），上传期间别的页不再发，上传完核对还是自己的才发；
 *  req 上传完、发出前写上（还在上传时没有）；at 是认领的时间，发出后改成发出的时间；
 *  unconfirmed：等满了还没确认，可能已经发到了，普通点击不再发 */
export interface UsageReportDmPending {
  site: string;
  who: string;
  digest: string;
  opId: string;
  owner: string;
  at: number;
  req?: OutboxRequest;
  unconfirmed?: boolean;
}

export const DM_PENDING_KEY = 'covey.usage-report-dm.pending';
/** 发出去的一单最多留 30 分钟，过了按没有记录处理（按钮照常可点） */
export const DM_PENDING_KEEP_MS = 30 * 60_000;
/** 认领了还在上传的一单最多算 1 分钟：那页中途关了、刷新了，别的页过一会儿就能发（真传了这么久的，上传完核对归属时会让开） */
export const DM_UPLOAD_CLAIM_MS = 60_000;
const DM_PENDING_MAX = 8;

/** 等满还没确认时那一行 */
export const DM_UNCONFIRMED_TEXT = '还没等到确认，这张图可能已经发到你和机器人的飞书私聊了，先去飞书看一眼；没收到再点「仍要再发一次」';
/** 浏览器存不下这一单时：这一页照样锁着，但刷新、换页后认不出来 */
export const DM_UNSAVED_TEXT = '这个浏览器存不下发送记录：这张图有结果之前别刷新或关掉页面，不然回来可能会再发一次';

/** 这张战报图的摘要：按画它的 SVG 算（cyrb53，只用来认出是不是同一张图） */
export const posterDigest = (svg: string): string => hash(svg);

/** POST 的结果说不准网页服务收没收下（5xx、断连、超时、409 已有这一单）：不能当没发出去，要按原 op_id 查回执；
 *  4xx（参数、权限、限流）是明确没收，可以照常再发 */
export const sendUncertain = (r: { phase: string; status?: number }): boolean =>
  r.phase === 'unsent' && (r.status === undefined || r.status >= 500 || r.status === 408 || r.status === 409);

const isPending = (x: unknown): x is UsageReportDmPending => {
  const e = x as Partial<UsageReportDmPending> | null;
  return Boolean(e && typeof e.site === 'string' && typeof e.who === 'string' && typeof e.digest === 'string' && e.digest
    && typeof e.opId === 'string' && e.opId && typeof e.owner === 'string' && e.owner
    && typeof e.at === 'number' && Number.isFinite(e.at)
    && (e.req === undefined || (e.req && e.req.op_id === e.opId && e.req.kind === 'usage_report_dm')));
};

/** 还算数的：发出去的留 DM_PENDING_KEEP_MS，还在上传的留 DM_UPLOAD_CLAIM_MS */
const alive = (e: UsageReportDmPending, nowMs: number): boolean => nowMs - e.at < (e.req ? DM_PENDING_KEEP_MS : DM_UPLOAD_CLAIM_MS);

/** 存不进 localStorage 的（配额满、无痕模式禁用）：这一页内存里记着，照样锁住这一页，按 op_id */
const unsaved = new Map<string, UsageReportDmPending>();

function readStored(): UsageReportDmPending[] {
  try {
    const raw: string | null = window.localStorage.getItem(DM_PENDING_KEY);
    const list: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(list) ? list.filter(isPending) : [];
  } catch (e) {
    // 读不了（无痕模式禁用存储、记录坏了）：只剩这一页内存里的
    console.error('[usageReportDm] 读不了发送记录', e);
    return [];
  }
}

/** 存下的和这一页内存里的合在一起（同一单以内存里的为准） */
function readAll(): UsageReportDmPending[] {
  const stored: UsageReportDmPending[] = readStored().filter((e) => !unsaved.has(e.opId));
  return [...stored, ...unsaved.values()];
}

/** 写回 localStorage；写不进去的这一页内存里记着（返回 false，调用方提示别刷新） */
function writeAll(list: readonly UsageReportDmPending[], nowMs: number): boolean {
  const kept: UsageReportDmPending[] = list.filter((e) => alive(e, nowMs)).slice(-DM_PENDING_MAX);
  unsaved.clear();
  try {
    if (kept.length) window.localStorage.setItem(DM_PENDING_KEY, JSON.stringify(kept));
    else window.localStorage.removeItem(DM_PENDING_KEY);
    return true;
  } catch (e) {
    console.error('[usageReportDm] 存不下发送记录，刷新后认不出这一单', e);
    for (const x of kept) unsaved.set(x.opId, x);
    return false;
  }
}

const sameScope = (e: UsageReportDmPending, site: string, who: string): boolean => e.site === site && e.who === who;

/** 这个站点、账号下还算数的几单 */
export function dmPendingOf(site: string, who: string, nowMs: number): UsageReportDmPending[] {
  return readAll().filter((e) => sameScope(e, site, who) && alive(e, nowMs));
}

/**
 * 上传前认领这张图：这张图已经有一单（别的页在上传、在等回执、可能已发到）就不认领，返回那一单；
 * 认领了返回 stored（有没有存进 localStorage，存不进时这一页照样锁着，但要提示别刷新）。
 * 几个标签页同时认领时后写的会盖掉先写的，所以上传完还要 confirmDmClaim 核对一次。
 */
export function claimDmPending(entry: UsageReportDmPending): { ok: true; stored: boolean } | { ok: false; holder: UsageReportDmPending } {
  const list: UsageReportDmPending[] = readAll().filter((e) => alive(e, entry.at));
  const holder: UsageReportDmPending | undefined = list.find((e) => sameScope(e, entry.site, entry.who) && e.digest === entry.digest);
  if (holder) return { ok: false, holder };
  return { ok: true, stored: writeAll([...list, entry], entry.at) };
}

/** 上传完、发出前核对：这张图那一单还是这一页认领的（op_id 和认领的页面都对得上）才写上发件请求、返回 true；
 *  中途被别的页盖掉了（认领过期后别的页认领了）返回 false，这一页不发 */
export function confirmDmClaim(site: string, who: string, owner: string, req: OutboxRequest, nowMs: number): boolean {
  const list: UsageReportDmPending[] = readAll();
  const mine: UsageReportDmPending | undefined = list.find((e) => sameScope(e, site, who) && e.opId === req.op_id && e.owner === owner && !e.req);
  if (!mine) return false;
  const digestTaken: boolean = list.some((e) => e !== mine && sameScope(e, site, who) && e.digest === mine.digest && alive(e, nowMs));
  if (digestTaken) return false;
  writeAll(list.map((e) => (e === mine ? { ...e, req, at: nowMs } : e)), nowMs);
  return true;
}

/** 等满了还没确认：留着记录，标成可能已发到 */
export function markDmUnconfirmed(site: string, who: string, opId: string): void {
  const list: UsageReportDmPending[] = readAll();
  if (!list.some((e) => sameScope(e, site, who) && e.opId === opId)) return;
  writeAll(list.map((e) => (sameScope(e, site, who) && e.opId === opId ? { ...e, unconfirmed: true } : e)), Date.now());
}

/** 有了结论（办好、拒收、没送到）、上传没成功，或用户明确要再发一次：删掉这一单 */
export function forgetDmPending(site: string, who: string, opId: string): void {
  const list: UsageReportDmPending[] = readAll();
  const rest: UsageReportDmPending[] = list.filter((e) => !(sameScope(e, site, who) && e.opId === opId));
  if (rest.length !== list.length) writeAll(rest, Date.now());
}
