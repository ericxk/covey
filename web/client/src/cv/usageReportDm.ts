/**
 * 网页战报图一键发到本人飞书私聊（数据约定 v104，usage_report_dm）：
 * - 入口双条件：settings.ops 含 usage_report_dm 且 settings.feishu_enabled 为真；
 * - 校验当前海报 PNG 非空、类型为 image/png、大小不超过 USAGE_REPORT_PNG_MAX_BYTES（10 MB），
 *   经现有 /api/uploads 分段上传，再构造只含 { files: [SayFile] }、不带话题和专项的发件请求；
 * - 回执处理：done 提示已发私聊，failed 原样显示后端 message，超时和网络失败走 opWords 统一口径；
 * - 一张图一单，按站点、账号和图的摘要记在 localStorage（UsageReportDmPending）：上传前先认领（定下 op_id 和认领的页面），
 *   上传完核对还是自己的才发；认领、核对、改记录几个标签页排成一队（navigator.locks，没有时写完再读一遍核对）；
 *   发起页从认领前到有结果一直拿着这张图的发送锁（站点、账号、图的摘要），别的页抢不到就不发，查到“查无此单”时
 *   只要它还拿着就不算没送到；浏览器没有 navigator.locks 时只能靠 localStorage 认出别的页，存不下就不发；
 *   刷新、重新进页面、别的标签页打开时接着等原来的 op_id，不再新发一单；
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
import type { OpResult } from './sendOp';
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
/** 这张图另一个页面正在发（抢不到这张图的发送锁，或记录里还有它的一单）：这页不发 */
export const DM_BUSY_TEXT = '另一个页面正在把这张图发到飞书，等它有结果再看';
/** 浏览器没有 navigator.locks、又存不下发送记录：认不出别的页是不是也在发这张图，这次不发 */
export const DM_NO_STORE_TEXT = '这个浏览器存不下发送记录，认不出别的页面是不是也在发这张图，这次没有发。清理一下浏览器的网站数据再试，或者先「保存高清图」';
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
const samePicture = (e: UsageReportDmPending, site: string, who: string, digest: string): boolean =>
  sameScope(e, site, who) && e.digest === digest;

/* 几个标签页之间的锁（Web Locks API；有的浏览器、不是 https 的页面没有 navigator.locks）：
 * - 改发送记录（先读再写）排成一队，免得一页读完还没写，另一页写的被它盖掉；
 * - 同一站点、账号、同一张图一把发送锁：发起页认领前拿到，到这一单有结果、改完记录才放开，页面关了浏览器自动放开。
 *   别的页抢不到就知道这张图有页面正在发，不用读那页的记录（那页可能根本存不下）；跟着等的页据此分得清
 *   “发起页还在提交”和“发起页已经不在了”。 */
const webLocks = (): LockManager | null => (typeof navigator !== 'undefined' && navigator.locks ? navigator.locks : null);
const STORE_LOCK = `${DM_PENDING_KEY}.store`;
const pictureLock = (p: Pick<UsageReportDmPending, 'site' | 'who' | 'digest'>): string =>
  `${DM_PENDING_KEY}.send.${JSON.stringify([p.site, p.who, p.digest])}`;
/** 没有 navigator.locks 时，写完隔这么久再读一遍核对：几个页同时写，后写的盖掉先写的，晚一点读到的才是最后留下的 */
export const DM_RECHECK_MS = 150;
const pause = (ms: number): Promise<void> => new Promise<void>((r: () => void) => setTimeout(r, ms));

async function inStoreLock<T>(fn: () => T | Promise<T>): Promise<T> {
  const locks: LockManager | null = webLocks();
  return locks ? locks.request(STORE_LOCK, async () => fn()) : fn();
}

/** 拿这张图的发送锁：ok 为 false 是别的页正拿着（这页不发）；locked 为 false 是这个浏览器没有锁可用，
 *  只能靠 localStorage 里的记录认出别的页，存不下记录就不能发 */
export type DmSendHold = { ok: true; locked: boolean; release: () => void } | { ok: false };

/** 认领前拿这张图的发送锁，抢不到马上返回（不排队，排到了也是那一单已经发完）；拿到的一直拿着，有了结果再 release */
export function holdDmPicture(p: Pick<UsageReportDmPending, 'site' | 'who' | 'digest'>): Promise<DmSendHold> {
  const locks: LockManager | null = webLocks();
  if (!locks) return Promise.resolve({ ok: true, locked: false, release: () => undefined });
  return new Promise<DmSendHold>((done: (h: DmSendHold) => void) => {
    locks.request(pictureLock(p), { ifAvailable: true }, (lock: Lock | null) => {
      if (!lock) {
        done({ ok: false });
        return undefined;
      }
      return new Promise<void>((release: () => void) => done({ ok: true, locked: true, release }));
    }).catch((e: unknown) => {
      console.error('[usageReportDm] 拿不到这张图的发送锁，按没有锁处理（存不下发送记录就不发）', e);
      done({ ok: true, locked: false, release: () => undefined });
    });
  });
}

/** 有没有页面正在发这张图：busy 有页面拿着发送锁；idle 没有（有了结果，或页面关了）；unknown 是认不出来（没有 navigator.locks） */
export async function dmSenderState(p: Pick<UsageReportDmPending, 'site' | 'who' | 'digest'>): Promise<'busy' | 'idle' | 'unknown'> {
  const locks: LockManager | null = webLocks();
  if (!locks) return 'unknown';
  try {
    const q: LockManagerSnapshot = await locks.query();
    return (q.held ?? []).some((l: LockInfo) => l.name === pictureLock(p)) ? 'busy' : 'idle';
  } catch (e) {
    console.error('[usageReportDm] 查不了发送锁', e);
    return 'unknown';
  }
}

/** 这个站点、账号下还算数的几单 */
export function dmPendingOf(site: string, who: string, nowMs: number): UsageReportDmPending[] {
  return readAll().filter((e) => sameScope(e, site, who) && alive(e, nowMs));
}

export type DmClaim = { ok: true; stored: boolean } | { ok: false; holder?: UsageReportDmPending };

/**
 * 上传前认领这张图（调用前先 holdDmPicture 拿上这张图的发送锁）：这张图已经有一单（刷新前发的在等回执、可能已发到）就不认领，
 * 返回那一单。认领了返回 stored（有没有存进 localStorage）：有发送锁时存不进照样发（别的页抢不到锁），但要提示别刷新；
 * 没有锁时存不进就不能发（别的页认不出来）。几个标签页排着队认领；没有 navigator.locks 时写完隔一会儿再读一遍，
 * 自己那条还在、这张图没有别的页的才算认领到。上传完还要 confirmDmClaim 核对一次。
 */
export async function claimDmPending(entry: UsageReportDmPending): Promise<DmClaim> {
  const { site, who, digest } = entry;
  const claim: DmClaim = await inStoreLock((): DmClaim => {
    const all: UsageReportDmPending[] = readAll();
    const holder: UsageReportDmPending | undefined = all.find((e) => samePicture(e, site, who, digest) && alive(e, entry.at));
    if (holder) return { ok: false, holder };
    return { ok: true, stored: writeAll([...all, entry], entry.at) };
  });
  if (!claim.ok || webLocks()) return claim;
  await pause(DM_RECHECK_MS);
  const now: UsageReportDmPending[] = readAll().filter((e) => samePicture(e, site, who, digest) && alive(e, entry.at));
  const other: UsageReportDmPending | undefined = now.find((e) => e.opId !== entry.opId);
  if (!other && now.some((e) => e.opId === entry.opId)) return claim;
  await forgetDmPending(site, who, entry.opId);
  return other ? { ok: false, holder: other } : { ok: false };
}

/** 上传完、发出前核对：这张图那一单还是这一页认领的（op_id 和认领的页面都对得上）才写上发件请求，mine 为 true；
 *  中途被别的页盖掉了（认领过期后别的页认领了）mine 为 false，这一页不发。stored 是写上发件请求时存没存进 localStorage
 *  （存不进时这一页照样锁着，但刷新、别的页认不出这单已经发出，要提示别刷新）。没有 navigator.locks 时写完再读一遍核对 */
export async function confirmDmClaim(
  site: string,
  who: string,
  owner: string,
  req: OutboxRequest,
  nowMs: number,
): Promise<{ mine: boolean; stored: boolean }> {
  let digest = '';
  const res = await inStoreLock((): { mine: boolean; stored: boolean } => {
    const list: UsageReportDmPending[] = readAll();
    const mine: UsageReportDmPending | undefined = list.find((e) => sameScope(e, site, who) && e.opId === req.op_id && e.owner === owner && !e.req);
    if (!mine) return { mine: false, stored: true };
    digest = mine.digest;
    if (list.some((e) => e !== mine && samePicture(e, site, who, digest) && alive(e, nowMs))) return { mine: false, stored: true };
    return { mine: true, stored: writeAll(list.map((e) => (e === mine ? { ...e, req, at: nowMs } : e)), nowMs) };
  });
  if (!res.mine || webLocks()) return res;
  await pause(DM_RECHECK_MS);
  const now: UsageReportDmPending[] = readAll().filter((e) => samePicture(e, site, who, digest) && alive(e, nowMs));
  const kept: boolean = now.length === 1 && now[0].opId === req.op_id && Boolean(now[0].req);
  return kept ? res : { mine: false, stored: res.stored };
}

/** 等满了还没确认：留着记录，标成可能已发到；返回存没存进 localStorage（存不进时调用方提示别刷新） */
export async function markDmUnconfirmed(site: string, who: string, opId: string): Promise<boolean> {
  return inStoreLock((): boolean => {
    const list: UsageReportDmPending[] = readAll();
    if (!list.some((e) => sameScope(e, site, who) && e.opId === opId)) return true;
    return writeAll(list.map((e) => (sameScope(e, site, who) && e.opId === opId ? { ...e, unconfirmed: true } : e)), Date.now());
  });
}

/** 有了结论（办好、拒收、没送到）、上传没成功，或用户明确要再发一次：删掉这一单；返回存没存进 localStorage */
export async function forgetDmPending(site: string, who: string, opId: string): Promise<boolean> {
  return inStoreLock((): boolean => {
    const list: UsageReportDmPending[] = readAll();
    const rest: UsageReportDmPending[] = list.filter((e) => !(sameScope(e, site, who) && e.opId === opId));
    return rest.length === list.length || writeAll(rest, Date.now());
  });
}

/**
 * 别的页发的（或刷新前这一页发的）一单，这一页接着等它的结果（resume：按原 op_id 和发出时间查回执）：
 * - 发起页还拿着这张图的发送锁（还在提交，POST 可能还在路上）：不查、不动记录，等它放开（有了结果，或页面关了）再看；
 *   它有了结果会自己改记录，记录没了、标成可能已发出了就返回 null，这一页什么都不用做；
 * - 发起页已经不在了：照 resume 的结果办，查无此单满 10 秒算没送到（那页关的时候 POST 没出去）；
 * - 认不出发起页在不在（没有 navigator.locks）：查无此单不算没送到，按等满没确认处理（可能已发出，只留「仍要再发一次」）。
 */
export async function followDmPending(entry: UsageReportDmPending, resume: () => Promise<OpResult>): Promise<OpResult | null> {
  for (;;) {
    const sender = await dmSenderState(entry);
    if (sender === 'busy') {
      const locks: LockManager | null = webLocks();
      if (locks) await locks.request(pictureLock(entry), () => undefined);
      const still: UsageReportDmPending | undefined = readAll().find((e) => sameScope(e, entry.site, entry.who) && e.opId === entry.opId);
      if (!still?.req || still.unconfirmed) return null;
      continue;
    }
    const res: OpResult = await resume();
    if (sender === 'unknown' && res.phase === 'unsent' && res.status === 404) return { phase: 'timeout', message: '' };
    return res;
  }
}
