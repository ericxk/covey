/* 更早话题与外部直答话题自动载入（topic_fetch）的纯状态推导、超时计算与文案生成。
 * 无 DOM 与定时器依赖，由 ArchiveFetch.tsx 消费，单测在 scripts/archive-fetch.test.mjs。 */
import { plainReceipt } from './opWords';
import { topicKeyOf } from './topicSlot';

/** 等待 Covey 返回 topic_fetch 操作结果的超时上限（常态实测 0.15–1.3 秒） */
export const ARCHIVE_FETCH_RECEIPT_TIMEOUT_MS = 30_000;
/** 收到完成信号后等待对话落入网页的超时上限（常态实测 0.6–1.4 秒） */
export const ARCHIVE_FETCH_SYNC_TIMEOUT_MS = 25_000;
/** 从发起载入到对话打开的总超时硬上限，避免过久转圈 */
export const ARCHIVE_FETCH_TOTAL_TIMEOUT_MS = 45_000;

export type ArchiveFetchOrigin = 'direct' | 'search' | 'chat';

export type ArchiveFetchStage =
  | 'checking'
  | 'unsupported'
  | 'requesting'
  | 'syncing'
  | 'receipt_timeout'
  | 'sync_timeout'
  | 'unsent'
  | 'failed';

export type ArchiveFetchTone = 'neutral' | 'loading' | 'warn' | 'error';

export interface TopicHint {
  number: number | null;
  title: string;
}

export interface ArchiveFetchResultLike {
  phase: 'done' | 'failed' | 'unsent' | 'timeout';
  message?: string;
}

export interface ArchiveFetchSnapshot {
  requested: boolean;
  startedAt: number | null;
  doneAt: number | null;
  result: ArchiveFetchResultLike | null;
}

export interface ArchiveFetchView {
  stage: ArchiveFetchStage;
  tone: ArchiveFetchTone;
  title: string;
  detail: string;
  primaryAction: 'retry' | null;
  primaryLabel: string;
  showBoardLink: boolean;
  showSearchLink: boolean;
  busy: boolean;
}

/** 外边界一次校验：从路由 state 中提取可选的话题编号与标题提示 */
export function parseTopicHint(state: unknown): TopicHint | null {
  if (!state || typeof state !== 'object') return null;
  const raw: unknown = (state as { topicHint?: unknown }).topicHint;
  if (!raw || typeof raw !== 'object') return null;
  const rec = raw as { number?: unknown; title?: unknown };
  const num: number | null = typeof rec.number === 'number' && Number.isInteger(rec.number) && rec.number > 0
    ? rec.number
    : null;
  const title: string = typeof rec.title === 'string' ? rec.title.trim().slice(0, 160) : '';
  if (num === null && !title) return null;
  return { number: num, title };
}

/** 外边界一次校验：从链接 data-topic-number / data-topic-title 提取话题提示（供 Alt+点击分屏打开复用） */
export function parseTopicHintFromDataset(
  dataset: { topicNumber?: string; topicTitle?: string } | null | undefined,
): TopicHint | null {
  if (!dataset) return null;
  const parsedNum: number = dataset.topicNumber ? Number(dataset.topicNumber) : NaN;
  const num: number | null = Number.isInteger(parsedNum) && parsedNum > 0 ? parsedNum : null;
  const title: string = typeof dataset.topicTitle === 'string' ? dataset.topicTitle.trim().slice(0, 160) : '';
  if (num === null && !title) return null;
  return { number: num, title };
}

/** 生成载入中话题的友好页签标题，避免在页签栏裸露 32 位十六进制话题 key */
export function formatUnsyncedTabTitle(
  hint: TopicHint | null | undefined,
  origin: ArchiveFetchOrigin = 'direct',
): string {
  const num: number | null = hint?.number ?? null;
  const title: string = hint?.title?.trim() ?? '';
  if (num !== null && title) return `T${num} ${title}`;
  if (num !== null) return `T${num}`;
  if (title) return title;
  if (origin === 'chat') return '直答话题';
  return '话题';
}

const MAX_TOPIC_HINTS = 64;
const rememberedHints = new Map<string, TopicHint>();

/** 跨路由与分屏打开临时记住话题编号与标题提示（有界 LRU，供 Alt+点击或重挂状态页复用） */
export function rememberTopicHint(topicKey: string, hint: TopicHint | null): void {
  const key: string = topicKey.trim();
  if (!key || !hint || (hint.number === null && !hint.title.trim())) return;
  if (rememberedHints.has(key)) rememberedHints.delete(key);
  rememberedHints.set(key, { number: hint.number, title: hint.title.trim().slice(0, 160) });
  while (rememberedHints.size > MAX_TOPIC_HINTS) {
    const oldest: string | undefined = rememberedHints.keys().next().value;
    if (!oldest) break;
    rememberedHints.delete(oldest);
  }
}

export function readTopicHint(topicKey: string): TopicHint | null {
  const key: string = topicKey.trim();
  if (!key) return null;
  return rememberedHints.get(key) ?? null;
}

export function clearRememberedTopicHints(): void {
  rememberedHints.clear();
}

/** 计算收到完成信号后剩余可等待对话打开的毫秒数（同时受窗口与总超时约束） */
export function remainingSyncTimeoutMs(
  startedAt: number | null,
  doneAt: number | null,
  now: number,
  syncTimeoutMs: number = ARCHIVE_FETCH_SYNC_TIMEOUT_MS,
  totalTimeoutMs: number = ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
): number | null {
  if (doneAt === null) return null;
  const syncLeft: number = syncTimeoutMs - Math.max(0, now - doneAt);
  const totalLeft: number = startedAt !== null
    ? totalTimeoutMs - Math.max(0, now - startedAt)
    : syncLeft;
  return Math.max(0, Math.min(syncLeft, totalLeft));
}

/** 计算请求发出后的剩余总超时毫秒数（作为等待兜底上限） */
export function remainingTotalTimeoutMs(
  startedAt: number | null,
  now: number,
  totalTimeoutMs: number = ARCHIVE_FETCH_TOTAL_TIMEOUT_MS,
): number | null {
  if (startedAt === null) return null;
  return Math.max(0, totalTimeoutMs - Math.max(0, now - startedAt));
}

/** 汇总需在快照裁剪时豁免的话题 key：当前直达路由、在屏载入页与正在载入的话题 */
export function collectPreservedTopicKeys(
  locPathname: string,
  mountedUnsyncedKeys: ReadonlySet<string>,
  fetchingKeys: ReadonlySet<string>,
): ReadonlySet<string> {
  const out = new Set<string>();
  const routeKey: string = topicKeyOf(locPathname);
  if (routeKey) out.add(routeKey);
  for (const k of mountedUnsyncedKeys) {
    if (k) out.add(k);
  }
  for (const k of fetchingKeys) {
    if (k) out.add(k);
  }
  return out;
}

const OFFLINE_TITLE = '运行 Covey 的机器现在连不上，对话暂时打不开';
const OFFLINE_DETAIL = '运行 Covey 的机器可能暂时不在线或正在重启。你可以再试一次，或先返回看板。';
const LOADING_TITLE = '正在载入对话…';
const LOADING_DETAIL = '通常需要几秒，载入完成后会自动打开。';

/** 根据当前能力、入口来源、请求状态与时钟推导出用户可见的页面状态与动作 */
export function resolveArchiveFetchView(input: {
  opsReady: boolean;
  able: boolean;
  origin: ArchiveFetchOrigin;
  state: ArchiveFetchSnapshot;
  now: number;
  syncTimeoutMs?: number;
  totalTimeoutMs?: number;
}): ArchiveFetchView {
  const { opsReady, able, origin, state, now } = input;
  const syncTimeoutMs: number = input.syncTimeoutMs ?? ARCHIVE_FETCH_SYNC_TIMEOUT_MS;
  const totalTimeoutMs: number = input.totalTimeoutMs ?? ARCHIVE_FETCH_TOTAL_TIMEOUT_MS;

  if (!opsReady) {
    return {
      stage: 'checking',
      tone: 'loading',
      title: LOADING_TITLE,
      detail: LOADING_DETAIL,
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink: false,
      busy: true,
    };
  }

  if (!able) {
    return {
      stage: 'unsupported',
      tone: 'warn',
      title: origin === 'chat' ? '当前版本暂不支持在网页打开这条直答话题' : '当前版本暂不支持在网页打开这个话题',
      detail: origin === 'chat'
        ? '请升级 Covey 后再试。'
        : '请升级 Covey 后再试，原对话在飞书里照常可以查看。',
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  if (state.result?.phase === 'unsent') {
    const reason: string = plainReceipt(state.result.message);
    return {
      stage: 'unsent',
      tone: 'error',
      title: '暂时连不上网页服务',
      detail: reason
        ? `请求没能送到网页服务（${reason}），请检查网络连接后再试一次。`
        : '请检查网络连接后再试一次。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  if (state.result?.phase === 'failed') {
    const reason: string = plainReceipt(state.result.message);
    return {
      stage: 'failed',
      tone: 'error',
      title: '对话暂时打不开',
      detail: reason
        ? `没能载入这个话题的对话（${reason}）。你可以再试一次，或在飞书原话题串里查看。`
        : '没能载入这个话题的对话，你可以再试一次，或在飞书原话题串里查看。',
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  if (state.result?.phase === 'timeout') {
    return {
      stage: 'receipt_timeout',
      tone: 'warn',
      title: OFFLINE_TITLE,
      detail: OFFLINE_DETAIL,
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  if (state.result?.phase === 'done') {
    const left: number | null = remainingSyncTimeoutMs(state.startedAt, state.doneAt, now, syncTimeoutMs, totalTimeoutMs);
    if (left !== null && left <= 0) {
      return {
        stage: 'sync_timeout',
        tone: 'warn',
        title: OFFLINE_TITLE,
        detail: OFFLINE_DETAIL,
        primaryAction: 'retry',
        primaryLabel: '再试一次',
        showBoardLink: true,
        showSearchLink: false,
        busy: false,
      };
    }
    return {
      stage: 'syncing',
      tone: 'loading',
      title: LOADING_TITLE,
      detail: LOADING_DETAIL,
      primaryAction: null,
      primaryLabel: '',
      showBoardLink: true,
      showSearchLink: false,
      busy: true,
    };
  }

  const totalLeft: number | null = remainingTotalTimeoutMs(state.startedAt, now, totalTimeoutMs);
  if (totalLeft !== null && totalLeft <= 0) {
    return {
      stage: 'receipt_timeout',
      tone: 'warn',
      title: OFFLINE_TITLE,
      detail: OFFLINE_DETAIL,
      primaryAction: 'retry',
      primaryLabel: '再试一次',
      showBoardLink: true,
      showSearchLink: false,
      busy: false,
    };
  }

  return {
    stage: 'requesting',
    tone: 'loading',
    title: LOADING_TITLE,
    detail: LOADING_DETAIL,
    primaryAction: null,
    primaryLabel: '',
    showBoardLink: true,
    showSearchLink: false,
    busy: true,
  };
}
