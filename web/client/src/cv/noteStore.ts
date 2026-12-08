/**
 * 旁栏精读笔记前端状态仓库与同步引擎（Zustand + idb-keyval）：
 * - 按站点 + 登录身份 + scope + key（topic:<id> / project:<id>）严格隔离，互不串台；
 * - 未载入远端基线前禁止编辑、不写本地草稿，摘录自动排队等待 fetchNote 完成后再顺序合入，彻底杜绝首条摘录假冲突与草稿覆写；
 * - 0ms 本地秒存（IndexedDB 优先，受限环境与切后台/关页同步回落 localStorage），刷新/断网/Bridge 重启零丢字；
 * - 800ms 防抖 + 单通道串行保存队列，远端内容一致按成功处理，超时与缺 data 回执自动重拉对齐版本；
 * - 飞书文档联动入口即置忙防重、超时延长至 100s 并引导去飞书确认，不误导重复追加或建重复文档；
 * - 桌面端按窗格隔离的开关态、360–480px 拖拽宽度记忆，以及专项话题内默认当前话题、一键切「专项总记」。
 */
import { create } from 'zustand';
import { del as idbDel, get as idbGet, set as idbSet } from 'idb-keyval';
import type { QueryClient } from '@tanstack/react-query';
import {
  NOTE_MAX_BYTES,
  type NoteMeta,
  type NoteOpConflict,
  type NoteOpDoc,
  type NoteOpPayload,
  type NoteOpResult,
  type NoteScope,
  type NoteSyncMode,
  type OutboxRequest,
} from '@shared/api.interface';
import { bootWho, hash, siteOf } from '@client/src/data/snapCache';
import type { OpResult } from './sendOp';
import {
  NOTE_DEBOUNCE_MS,
  NOTE_WIDTH_DEFAULT,
  appendNoteBlock,
  clampNoteWidth,
  mergeLocalAndRemoteMarkdown,
  noteKeyOf,
  scanNoteBlocks,
  tidyNoteMarkdown,
} from './noteModel';

function makeNoteOpId(): string {
  const c = typeof globalThis !== 'undefined' ? (globalThis as { crypto?: { randomUUID?: () => string } }).crypto : undefined;
  if (c?.randomUUID) return `note-${c.randomUUID()}`;
  return `note-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/** 空字符串 SHA-256 前 16 位，与 covey/core/notes.py:content_rev("") 一致 */
export const EMPTY_NOTE_REV = 'e3b0c44298fc1c14';

const RAIL_WIDTH_STORAGE_KEY = 'covey.note.railWidth';
const DRAFT_KEY_PREFIX = 'covey.note.v2:';
const NOTE_OP_WAIT_MS = 25_000;
/** 服务端飞书文档单次操作超时上限 90s，前端等待放宽到 100s，避免服务端仍在落盘时前端误报超时 */
export const FEISHU_OP_WAIT_MS = 100_000;

export type NoteSyncStatus = 'idle' | 'loading' | 'saving' | 'saved' | 'conflict' | 'error';

/** 一条暂存摘录：id 让同一条在内存队列和本机草稿里只认一次 */
export interface StashedExcerpt {
  id: string;
  excerpt: string;
}

export interface LocalDraftRecord {
  markdown: string;
  baseRev: string;
  updatedAt: number;
  dirty: boolean;
  lastSentAt?: number;
  /** 未载入远端基线前排队等待合入的摘录，拉取失败或关页时持久化到本机防丢失 */
  pendingExcerpts?: StashedExcerpt[];
}

export interface LocalNoteConflict {
  remoteMarkdown: string;
  remoteRev: string;
  message: string;
}

export interface NoteEntryState {
  scope: NoteScope;
  key: string;
  markdown: string;
  serverRev: string;
  loaded: boolean;
  loading: boolean;
  dirty: boolean;
  syncStatus: NoteSyncStatus;
  syncError: string;
  meta: NoteMeta | null;
  itemCount: number;
  unsentCount: number;
  lastSavedAt: number | null;
  feishuReady: boolean | null;
  feishuHint: string;
  feishuBusy: boolean;
  feishuError: string;
  localConflict: LocalNoteConflict | null;
  feishuConflict: NoteOpConflict | null;
  lastExportedCopy: NoteOpDoc | null;
  /** 仅用于强制驱动编辑器接受远端/合并/归档写回，普通打字不递增 */
  externalRev: number;
}

export interface NoteDraftPersistence {
  get: (key: string) => Promise<LocalDraftRecord | undefined>;
  set: (key: string, value: LocalDraftRecord) => Promise<void>;
  del: (key: string) => Promise<void>;
  /** 可选同步写（供 pagehide / visibilitychange 关页前尽力落盘） */
  setSync?: (key: string, value: LocalDraftRecord) => void;
}

export type NoteOpRunner = (
  req: OutboxRequest,
  qc: QueryClient | null,
  waitMs: number,
) => Promise<OpResult>;

export interface NoteStoreState {
  openByPane: Record<string, boolean>;
  scopeByTopic: Record<string, NoteScope>;
  railWidth: number;
  sourceModeById: Record<string, boolean>;
  entries: Record<string, NoteEntryState>;
}

export function buildNoteOutboxRequest(
  opId: string,
  scope: NoteScope,
  key: string,
  payload: NoteOpPayload,
): OutboxRequest {
  if (scope === 'topic') {
    return { op_id: opId, kind: 'note_op', topic_key: key, payload: { ...payload } };
  }
  return { op_id: opId, kind: 'note_op', project_key: key, payload: { ...payload } };
}

function readStoredWidth(): number {
  if (typeof window === 'undefined') return NOTE_WIDTH_DEFAULT;
  try {
    const raw: string | null = window.localStorage.getItem(RAIL_WIDTH_STORAGE_KEY);
    if (!raw) return NOTE_WIDTH_DEFAULT;
    return clampNoteWidth(Number(raw));
  } catch {
    return NOTE_WIDTH_DEFAULT;
  }
}

function writeStoredWidth(width: number): void {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(RAIL_WIDTH_STORAGE_KEY, String(clampNoteWidth(width)));
  } catch {
    /* 隐身或禁用存储时静默退回内存 */
  }
}

/** 读本机草稿里的暂存摘录；旧版页面存的是纯文本，按位置和内容补一个 id */
function stashedExcerptsOf(raw: unknown): StashedExcerpt[] {
  if (!Array.isArray(raw)) return [];
  const out: StashedExcerpt[] = [];
  raw.forEach((x: unknown, i: number) => {
    if (typeof x === 'string') {
      if (x.trim()) out.push({ id: `legacy-${i}-${hash(x)}`, excerpt: x });
      return;
    }
    const item = x as Partial<StashedExcerpt> | null;
    if (typeof item?.id === 'string' && typeof item.excerpt === 'string' && item.excerpt.trim()) {
      out.push({ id: item.id, excerpt: item.excerpt });
    }
  });
  return out;
}

function defaultPersistence(): NoteDraftPersistence {
  const lsGet = (k: string): LocalDraftRecord | undefined => {
    if (typeof window === 'undefined') return undefined;
    try {
      const raw: string | null = window.localStorage.getItem(k);
      if (!raw) return undefined;
      const parsed = JSON.parse(raw) as Partial<LocalDraftRecord>;
      if (typeof parsed.markdown !== 'string') return undefined;
      const queuedExcerpts: StashedExcerpt[] = stashedExcerptsOf(parsed.pendingExcerpts);
      return {
        markdown: parsed.markdown,
        baseRev: typeof parsed.baseRev === 'string' ? parsed.baseRev : '',
        updatedAt: typeof parsed.updatedAt === 'number' ? parsed.updatedAt : Date.now(),
        dirty: parsed.dirty === true,
        ...(typeof parsed.lastSentAt === 'number' ? { lastSentAt: parsed.lastSentAt } : {}),
        ...(queuedExcerpts.length > 0 ? { pendingExcerpts: queuedExcerpts } : {}),
      };
    } catch {
      return undefined;
    }
  };
  const lsSet = (k: string, value: LocalDraftRecord): void => {
    if (typeof window === 'undefined') return;
    try {
      window.localStorage.setItem(k, JSON.stringify(value));
    } catch {
      /* 忽略配额错误 */
    }
  };
  const lsDel = (k: string): void => {
    if (typeof window === 'undefined') return;
    try {
      window.localStorage.removeItem(k);
    } catch {
      /* 忽略存储异常 */
    }
  };

  return {
    get: async (key: string): Promise<LocalDraftRecord | undefined> => {
      const syncCopy: LocalDraftRecord | undefined = lsGet(key);
      if (typeof indexedDB !== 'undefined') {
        try {
          const val = await idbGet<LocalDraftRecord>(key);
          if (val && typeof val.markdown === 'string') {
            // 关页时同步备份到 localStorage 的草稿若更新，则取较新一份，防止异步 IDB 没来得及写完
            if (syncCopy && syncCopy.updatedAt > val.updatedAt) return syncCopy;
            return val;
          }
        } catch {
          /* 受限 WebView 回退 localStorage */
        }
      }
      return syncCopy;
    },
    set: async (key: string, value: LocalDraftRecord): Promise<void> => {
      if (typeof indexedDB !== 'undefined') {
        try {
          await idbSet(key, value);
          // 已落 IDB 后清掉同步兜底副本，避免占用 localStorage 配额
          lsDel(key);
          return;
        } catch {
          /* 回退 localStorage */
        }
      }
      lsSet(key, value);
    },
    setSync: (key: string, value: LocalDraftRecord): void => {
      lsSet(key, value);
    },
    del: async (key: string): Promise<void> => {
      if (typeof indexedDB !== 'undefined') {
        try {
          await idbDel(key);
        } catch {
          /* 忽略 */
        }
      }
      lsDel(key);
    },
  };
}

const defaultNoteOpRunner: NoteOpRunner = async (req: OutboxRequest, qc: QueryClient | null, waitMs: number): Promise<OpResult> => {
  if (!qc) return { phase: 'unsent', message: '查询客户端未初始化' };
  const { sendOp } = await import('./sendOp');
  return sendOp(req, qc, undefined, undefined, waitMs);
};

interface PendingExcerptItem {
  id: string;
  excerpt: string;
  readOnly?: boolean;
}

interface QueuedSaveOpts {
  force?: boolean;
  lastSentAt?: number;
}

let draftStorage: NoteDraftPersistence = defaultPersistence();
let noteOpRunner: NoteOpRunner = defaultNoteOpRunner;
let debounceDelayMs: number = NOTE_DEBOUNCE_MS;
let explicitScopeTag: string | null = null;

const saveTimers = new Map<string, ReturnType<typeof setTimeout>>();
const saveLaneInFlight = new Map<string, Promise<boolean>>();
const queuedSaveOpts = new Map<string, QueuedSaveOpts>();
const fetchingInFlight = new Map<string, Promise<NoteEntryState>>();
const pendingExcerpts = new Map<string, PendingExcerptItem[]>();
/** 每条笔记 fetchNote 最近一次从本机读到的草稿（null 是读过但没有）；没载入的笔记关页刷盘写回它，不写界面上拼了暂存摘录的预览 */
const stagedDrafts = new Map<string, LocalDraftRecord | null>();
const needsReconcileIds = new Set<string>();
const inFlightSentMd = new Map<string, string>();
const uncertainSentMd = new Map<string, string>();
const feishuInFlight = new Set<string>();
const lastQueryClientById = new Map<string, QueryClient | null>();

function resolveDraftScopeTag(): string {
  if (explicitScopeTag) return explicitScopeTag;
  if (typeof window !== 'undefined' && window.location) {
    const site: string = siteOf(window.location);
    const who: string = bootWho() ?? 'anon';
    return hash(`${site}\u0000${who}`);
  }
  return 'default';
}

/** 绑定当前站点与登录身份哈希，保证不同妙搭应用或切换账号后的本地笔记草稿互不串台 */
export function setNoteDraftScope(site: string, who: string): void {
  const nextTag: string = hash(`${site}\u0000${who}`);
  if (explicitScopeTag === nextTag) return;
  const hadPrevious: boolean = explicitScopeTag !== null;
  explicitScopeTag = nextTag;
  if (hadPrevious) {
    // 切换身份时清空内存中的旧账号笔记缓存，避免跨账号残影
    clearRuntimeMaps();
    useNoteStore.setState((s: NoteStoreState) => ({ ...s, entries: {} }));
  }
}

/** 退出登录或会话失效（401/403）时清理内存中的笔记缓存与作用域 */
export function clearNoteDraftScope(): void {
  explicitScopeTag = null;
  clearRuntimeMaps();
  useNoteStore.setState((s: NoteStoreState) => ({ ...s, entries: {} }));
}

/** 计算指定笔记的本地草稿存储键（区分站点与身份） */
export function noteDraftKeyOf(scope: NoteScope, key: string): string {
  return `${DRAFT_KEY_PREFIX}${resolveDraftScopeTag()}:${noteKeyOf(scope, key)}`;
}

function clearRuntimeMaps(): void {
  for (const t of saveTimers.values()) clearTimeout(t);
  saveTimers.clear();
  saveLaneInFlight.clear();
  queuedSaveOpts.clear();
  fetchingInFlight.clear();
  pendingExcerpts.clear();
  stagedDrafts.clear();
  needsReconcileIds.clear();
  inFlightSentMd.clear();
  uncertainSentMd.clear();
  feishuInFlight.clear();
  lastQueryClientById.clear();
}

function emptyEntry(scope: NoteScope, key: string): NoteEntryState {
  return {
    scope,
    key,
    markdown: '',
    serverRev: '',
    loaded: false,
    loading: false,
    dirty: false,
    syncStatus: 'idle',
    syncError: '',
    meta: null,
    itemCount: 0,
    unsentCount: 0,
    lastSavedAt: null,
    feishuReady: null,
    feishuHint: '',
    feishuBusy: false,
    feishuError: '',
    localConflict: null,
    feishuConflict: null,
    lastExportedCopy: null,
    externalRev: 0,
  };
}

function asNoteResult(data: OpResult['data']): NoteOpResult | undefined {
  if (!data || typeof data !== 'object') return undefined;
  const o = data as Partial<NoteOpResult>;
  if (typeof o.action !== 'string' || typeof o.scope !== 'string') return undefined;
  return o as NoteOpResult;
}

function utf8Bytes(text: string): number {
  if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text).length;
  return text.length * 3;
}

export const useNoteStore = create<NoteStoreState>(() => ({
  openByPane: {},
  scopeByTopic: {},
  railWidth: readStoredWidth(),
  sourceModeById: {},
  entries: {},
}));

function getEntry(scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore.getState().entries[id] ?? emptyEntry(scope, key);
}

function patchEntry(scope: NoteScope, key: string, patch: Partial<NoteEntryState>): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  const cur: NoteEntryState = useNoteStore.getState().entries[id] ?? emptyEntry(scope, key);
  const next: NoteEntryState = { ...cur, ...patch };
  useNoteStore.setState((s: NoteStoreState) => ({
    entries: { ...s.entries, [id]: next },
  }));
  return next;
}

function clearSaveTimer(id: string): void {
  const t = saveTimers.get(id);
  if (t !== undefined) {
    clearTimeout(t);
    saveTimers.delete(id);
  }
}

function persistLocalDraftNow(scope: NoteScope, key: string, record: LocalDraftRecord, syncBackup = false): void {
  const storageKey: string = noteDraftKeyOf(scope, key);
  if (syncBackup) {
    draftStorage.setSync?.(storageKey, record);
  }
  void draftStorage.set(storageKey, record).catch(() => {
    /* 异步写入失败时尽力留存同步副本 */
    draftStorage.setSync?.(storageKey, record);
  });
}

/** 把暂存摘录连同草稿写进本机（同步留一份兜底）；草稿的正文、基线和脏标记由调用方给原样的那份 */
function persistStash(
  scope: NoteScope,
  key: string,
  draft: Omit<LocalDraftRecord, 'updatedAt' | 'pendingExcerpts'> | null,
  queue: PendingExcerptItem[],
): void {
  persistLocalDraftNow(
    scope,
    key,
    {
      markdown: draft?.markdown ?? '',
      baseRev: draft?.baseRev ?? '',
      updatedAt: Date.now(),
      dirty: Boolean(draft?.dirty),
      ...(draft?.lastSentAt !== undefined ? { lastSentAt: draft.lastSentAt } : {}),
      ...(queue.length > 0 ? { pendingExcerpts: queue.map(({ id, excerpt }) => ({ id, excerpt })) } : {}),
    },
    true,
  );
}

/* ---------- 界面开关、归属切换与宽度控制 ---------- */

export function setNoteRailOpen(paneId: string, open: boolean): void {
  useNoteStore.setState((s: NoteStoreState) => ({
    openByPane: { ...s.openByPane, [paneId]: open },
  }));
}

export function toggleNoteRail(paneId: string): boolean {
  const next = !useNoteStore.getState().openByPane[paneId];
  setNoteRailOpen(paneId, next);
  return next;
}

export function setNoteScopeForTopic(topicKey: string, scope: NoteScope): void {
  if (!topicKey) return;
  useNoteStore.setState((s: NoteStoreState) => ({
    scopeByTopic: { ...s.scopeByTopic, [topicKey]: scope },
  }));
}

export function setNoteRailWidth(width: number, persist = true, maxWidth?: number): void {
  const clamped: number = clampNoteWidth(width, maxWidth);
  useNoteStore.setState({ railWidth: clamped });
  if (persist) writeStoredWidth(clamped);
}

export function setNoteSourceMode(scope: NoteScope, key: string, sourceMode: boolean): void {
  const id: string = noteKeyOf(scope, key);
  useNoteStore.setState((s: NoteStoreState) => ({
    sourceModeById: { ...s.sourceModeById, [id]: sourceMode },
  }));
}

export function useNoteRailOpen(paneId: string): boolean {
  return useNoteStore((s: NoteStoreState) => Boolean(s.openByPane[paneId]));
}

export function useNoteScopeForTopic(topicKey: string, hasProject: boolean): NoteScope {
  return useNoteStore((s: NoteStoreState) => {
    if (!hasProject) return 'topic';
    return s.scopeByTopic[topicKey] ?? 'topic';
  });
}

export function useNoteRailWidth(): number {
  return useNoteStore((s: NoteStoreState) => s.railWidth);
}

export function useNoteSourceMode(scope: NoteScope, key: string): boolean {
  const id: string = noteKeyOf(scope, key);
  return useNoteStore((s: NoteStoreState) => Boolean(s.sourceModeById[id]));
}

const EMPTY_ENTRY_CACHE = new Map<string, NoteEntryState>();

function stableEmptyEntry(scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  let cached: NoteEntryState | undefined = EMPTY_ENTRY_CACHE.get(id);
  if (!cached) {
    if (EMPTY_ENTRY_CACHE.size >= 256) {
      const oldest: string | undefined = EMPTY_ENTRY_CACHE.keys().next().value;
      if (oldest !== undefined) EMPTY_ENTRY_CACHE.delete(oldest);
    }
    cached = emptyEntry(scope, key);
    EMPTY_ENTRY_CACHE.set(id, cached);
  }
  return cached;
}

/** 供 Zustand/useSyncExternalStore 安全订阅：未加载条目返回稳定引用，杜绝 React #185 死循环 */
export function selectNoteEntry(state: NoteStoreState, scope: NoteScope, key: string): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  return state.entries[id] ?? stableEmptyEntry(scope, key);
}

export function useNoteEntry(scope: NoteScope, key: string): NoteEntryState {
  return useNoteStore((s: NoteStoreState) => selectNoteEntry(s, scope, key));
}

/* ---------- 拉取、排队摘录合入、0ms 本地秒存与单通道串行保存 ---------- */

/** 发一次带“缺 data 自动重拉 1 次”的远端 fetch，杜绝补发回执缺 data 把有内容笔记覆写成空白 */
async function fetchRemoteWithDataRetry(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
): Promise<{ ok: true; data: NoteOpResult } | { ok: false; missingData: boolean; message: string }> {
  let lastMissingData = false;
  let lastMessage = '';
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, { action: 'fetch', scope });
    const res: OpResult = await noteOpRunner(req, qc, NOTE_OP_WAIT_MS);
    if (res.phase !== 'done') {
      return {
        ok: false,
        missingData: false,
        message: res.message || '暂时没读到远端笔记，已保留本地草稿',
      };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    if (data && typeof data.markdown === 'string') {
      return { ok: true, data };
    }
    lastMissingData = true;
    lastMessage = '拉取回执缺少笔记正文，已保持原内容不变，请点击重试';
  }
  return { ok: false, missingData: lastMissingData, message: lastMessage };
}

const ENCODING_HOLD_MESSAGE = '笔记文件不是 UTF-8 编码，请先重新加载或备份原文件后修复';

/**
 * 远端笔记文件不是 UTF-8 时后端读出来是空正文：这不是别处改过，不进冲突面板（那里的“采用远端最新”会清空正文和本机草稿），
 * 正文和脏标记原样留着，只亮编码提示，等用户重新载入或备份后修复
 */
function holdForEncoding(scope: NoteScope, key: string, meta: NoteMeta): void {
  patchEntry(scope, key, { meta, syncStatus: 'error', syncError: ENCODING_HOLD_MESSAGE, localConflict: null });
}

/** 将在未载入前排队的摘录按顺序无损合入已载入条目（兼容正常态与已有本地冲突态，编码异常时拦截不覆盖） */
function drainPendingExcerpts(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  fallbackReadOnly?: boolean,
  opts?: { keepError?: string },
): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  const queued: PendingExcerptItem[] | undefined = pendingExcerpts.get(id);
  if (!queued || queued.length === 0) return getEntry(scope, key);

  let cur: NoteEntryState = getEntry(scope, key);
  if (cur.meta?.encoding_error) {
    pendingExcerpts.delete(id);
    return patchEntry(scope, key, {
      syncStatus: 'error',
      syncError: '笔记文件不是 UTF-8 编码，请先重新加载或备份修复后再摘录',
    });
  }

  pendingExcerpts.delete(id);
  let nextMd: string = cur.markdown;
  let allReadOnly = true;
  for (const item of queued) {
    nextMd = appendNoteBlock(nextMd, item.excerpt);
    if (!item.readOnly) allReadOnly = false;
  }
  const effectiveReadOnly: boolean = Boolean(fallbackReadOnly && allReadOnly);
  const cleaned: string = tidyNoteMarkdown(nextMd);
  const counts = scanNoteBlocks(cleaned);
  const keepErr: string = opts?.keepError ?? '';
  cur = patchEntry(scope, key, {
    markdown: cleaned,
    loaded: true,
    loading: false,
    dirty: true,
    syncStatus: cur.localConflict ? 'conflict' : keepErr ? 'error' : 'saving',
    syncError: keepErr,
    itemCount: counts.itemCount,
    unsentCount: counts.unsentCount,
    externalRev: cur.externalRev + 1,
  });
  persistLocalDraftNow(scope, key, {
    markdown: cleaned,
    baseRev: cur.serverRev,
    updatedAt: Date.now(),
    dirty: true,
  });
  if (!effectiveReadOnly && !cur.localConflict) {
    scheduleDebouncedSave(scope, key, qc);
  }
  return cur;
}

/** 当前条目尚未合入的排队摘录条数（供单测与提示文案校验） */
export function pendingExcerptCountOf(scope: NoteScope, key: string): number {
  return pendingExcerpts.get(noteKeyOf(scope, key))?.length ?? 0;
}

export async function fetchNote(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; readOnly?: boolean },
): Promise<NoteEntryState> {
  if (!key) return emptyEntry(scope, key);
  const id: string = noteKeyOf(scope, key);
  lastQueryClientById.set(id, qc);
  const running = fetchingInFlight.get(id);
  if (running && !opts?.force) return running;

  const task = (async (): Promise<NoteEntryState> => {
    const existing: NoteEntryState = getEntry(scope, key);
    patchEntry(scope, key, {
      loading: true,
      syncStatus: existing.loaded ? existing.syncStatus : 'loading',
      syncError: '',
    });

    // 1. 读取本站点+身份下的本地未同步草稿与跨刷新暂存摘录（未载入远端基线前不标 loaded=true，编辑器保持只读）
    const storageKey: string = noteDraftKeyOf(scope, key);
    const localDraft: LocalDraftRecord | undefined = await draftStorage.get(storageKey);
    stagedDrafts.set(id, localDraft ?? null);
    // 本机存的暂存摘录和内存队列按 id 去重：拉取失败时存下的就是内存里这几条，点重试加载时不能再拼一遍
    const currentMem: PendingExcerptItem[] = pendingExcerpts.get(id) ?? [];
    const inMemory = new Set<string>(currentMem.map((item: PendingExcerptItem) => item.id));
    const restored: PendingExcerptItem[] = stashedExcerptsOf(localDraft?.pendingExcerpts)
      .filter((item: StashedExcerpt) => !inMemory.has(item.id))
      .map((item: StashedExcerpt) => ({ ...item, readOnly: opts?.readOnly }));
    if (restored.length > 0) {
      pendingExcerpts.set(id, [...restored, ...currentMem]);
    }

    // 2. 向后端拉取权威版本与本机飞书登录探测状态（补发回执缺 data 时自动重拉一次）
    const remoteRes = await fetchRemoteWithDataRetry(scope, key, qc);
    if (remoteRes.ok === false) {
      const latestBeforeFail: NoteEntryState = getEntry(scope, key);
      const queued: PendingExcerptItem[] | undefined = pendingExcerpts.get(id);
      // 若条目本身已载入且本次仅是手动/后台重拉失败，立即排空期间排队的新摘录，避免卡在内存队列里
      if (latestBeforeFail.loaded && queued && queued.length > 0) {
        return drainPendingExcerpts(scope, key, qc, opts?.readOnly, { keepError: remoteRes.message });
      }
      // 条目未载入但有排队摘录：持久化到本机草稿（不伪标 dirty 引发重连假冲突），并即时预览暂存摘录
      if (!latestBeforeFail.loaded && queued && queued.length > 0) {
        persistStash(scope, key, localDraft ?? null, queued);
        let stagedMd: string = localDraft?.dirty ? localDraft.markdown : '';
        for (const item of queued) {
          stagedMd = appendNoteBlock(stagedMd, item.excerpt);
        }
        const counts = scanNoteBlocks(stagedMd);
        return patchEntry(scope, key, {
          markdown: stagedMd,
          serverRev: localDraft?.baseRev ?? '',
          loaded: false,
          loading: false,
          dirty: Boolean(localDraft?.dirty),
          syncStatus: 'error',
          syncError: `暂时没读到远端笔记，已暂存 ${queued.length} 条摘录到本机，请点重试加载后自动合入`,
          itemCount: counts.itemCount,
          unsentCount: counts.unsentCount,
          externalRev: latestBeforeFail.externalRev + 1,
        });
      }
      // 拉取失败或回执缺 data 时绝不清空已有正文，也绝不把未载入的空条目误标为 loaded/saved
      if (!latestBeforeFail.loaded && localDraft && localDraft.dirty && !latestBeforeFail.markdown) {
        const counts = scanNoteBlocks(localDraft.markdown);
        return patchEntry(scope, key, {
          markdown: localDraft.markdown,
          serverRev: localDraft.baseRev,
          loaded: false,
          loading: false,
          dirty: true,
          syncStatus: 'error',
          syncError: remoteRes.message,
          itemCount: counts.itemCount,
          unsentCount: counts.unsentCount,
          externalRev: latestBeforeFail.externalRev + 1,
        });
      }
      return patchEntry(scope, key, {
        loaded: latestBeforeFail.loaded,
        loading: false,
        syncStatus: 'error',
        syncError: remoteRes.message,
      });
    }

    const data: NoteOpResult = remoteRes.data;
    const remoteMd: string = tidyNoteMarkdown(typeof data.markdown === 'string' ? data.markdown : '');
    const remoteMeta: NoteMeta | null = data.meta ?? null;
    const remoteRev: string = remoteMeta?.rev ?? (remoteMd ? '' : '');
    const remoteEncodingErr: boolean = Boolean(remoteMeta?.encoding_error);
    const feishuReady: boolean | null = typeof data.feishu_ready === 'boolean' ? data.feishu_ready : getEntry(scope, key).feishuReady;
    const feishuHint: string = typeof data.feishu_hint === 'string' ? data.feishu_hint : getEntry(scope, key).feishuHint;

    const latest: NoteEntryState = getEntry(scope, key);
    const hasLocalUnsynced: boolean = latest.dirty || Boolean(localDraft?.dirty);
    const candidateLocalMd: string = latest.dirty ? latest.markdown : (localDraft?.markdown ?? '');
    const candidateBaseRev: string = latest.dirty ? latest.serverRev : (localDraft?.baseRev ?? '');
    const ownInFlight: string | undefined = inFlightSentMd.get(id);
    const ownUncertain: string | undefined = uncertainSentMd.get(id);
    const remoteMatchesOwnSave: boolean =
      (ownInFlight !== undefined && remoteMd === ownInFlight)
      || (ownUncertain !== undefined && remoteMd === ownUncertain);

    if (hasLocalUnsynced && tidyNoteMarkdown(candidateLocalMd) !== remoteMd) {
      if (remoteEncodingErr && remoteMeta) {
        const counts = scanNoteBlocks(candidateLocalMd);
        patchEntry(scope, key, {
          markdown: candidateLocalMd,
          serverRev: candidateBaseRev,
          loaded: true,
          loading: false,
          dirty: true,
          itemCount: counts.itemCount,
          unsentCount: counts.unsentCount,
          feishuReady,
          feishuHint,
          ...(latest.loaded && latest.markdown === candidateLocalMd ? {} : { externalRev: latest.externalRev + 1 }),
        });
        holdForEncoding(scope, key, remoteMeta);
        return drainPendingExcerpts(scope, key, qc, opts?.readOnly);
      }
      // 远端没变（baseRev 匹配）或远端正是本机刚刚在途/超时发出的保存 → 推进基线不弹假冲突，继续保留并同步本地草稿
      if (candidateBaseRev === remoteRev || remoteMatchesOwnSave) {
        if (ownUncertain !== undefined && remoteMd === ownUncertain) {
          uncertainSentMd.delete(id);
          needsReconcileIds.delete(id);
        }
        const counts = scanNoteBlocks(candidateLocalMd);
        const needExtBump: boolean = !latest.loaded || latest.markdown !== candidateLocalMd;
        patchEntry(scope, key, {
          markdown: candidateLocalMd,
          serverRev: remoteRev,
          loaded: true,
          loading: false,
          dirty: true,
          syncStatus: remoteEncodingErr ? 'idle' : 'saving',
          meta: remoteMeta,
          itemCount: counts.itemCount,
          unsentCount: counts.unsentCount,
          feishuReady,
          feishuHint,
          localConflict: null,
          syncError: '',
          ...(needExtBump ? { externalRev: latest.externalRev + 1 } : {}),
        });
        const afterDrain: NoteEntryState = drainPendingExcerpts(scope, key, qc, opts?.readOnly);
        if (!remoteEncodingErr && !opts?.readOnly && !afterDrain.localConflict) {
          scheduleDebouncedSave(scope, key, qc);
        }
        return afterDrain;
      }
      // 远端也发生了变化 → 暴露结构化冲突，不静默覆盖任何一方
      const counts = scanNoteBlocks(candidateLocalMd);
      patchEntry(scope, key, {
        markdown: candidateLocalMd,
        serverRev: candidateBaseRev,
        loaded: true,
        loading: false,
        dirty: true,
        syncStatus: 'conflict',
        syncError: '',
        meta: remoteMeta,
        itemCount: counts.itemCount,
        unsentCount: counts.unsentCount,
        feishuReady,
        feishuHint,
        externalRev: latest.externalRev + 1,
        localConflict: {
          remoteMarkdown: remoteMd,
          remoteRev,
          message: '这份笔记在别处已更新，且你本机有尚未同步的草稿，请先选择保留哪一版或合并',
        },
      });
      return drainPendingExcerpts(scope, key, qc, opts?.readOnly);
    }

    // 页面开着时文件变成非 UTF-8：编辑器里还是上次读到的正文，不拿读不出来的空正文盖掉它和本机草稿
    if (remoteEncodingErr && remoteMeta && latest.loaded && latest.markdown) {
      patchEntry(scope, key, { loading: false, feishuReady, feishuHint });
      holdForEncoding(scope, key, remoteMeta);
      return drainPendingExcerpts(scope, key, qc, opts?.readOnly);
    }

    needsReconcileIds.delete(id);
    uncertainSentMd.delete(id);
    const counts = scanNoteBlocks(remoteMd);
    const hasInlineSentMark: boolean = /<!--\s*covey-sent\b/u.test(remoteMd);
    persistLocalDraftNow(scope, key, {
      markdown: remoteMd,
      baseRev: remoteRev,
      updatedAt: Date.now(),
      dirty: false,
    });
    patchEntry(scope, key, {
      markdown: remoteMd,
      serverRev: remoteRev,
      loaded: true,
      loading: false,
      dirty: false,
      syncStatus: 'saved',
      syncError: '',
      meta: remoteMeta,
      itemCount: remoteMeta?.item_count ?? counts.itemCount,
      unsentCount: hasInlineSentMark ? counts.unsentCount : (remoteMeta?.unsent_count ?? counts.unsentCount),
      feishuReady,
      feishuHint,
      localConflict: null,
      externalRev: latest.externalRev + 1,
    });
    return drainPendingExcerpts(scope, key, qc, opts?.readOnly);
  })();

  fetchingInFlight.set(id, task);
  try {
    return await task;
  } finally {
    if (fetchingInFlight.get(id) === task) fetchingInFlight.delete(id);
  }
}

function scheduleDebouncedSave(scope: NoteScope, key: string, qc: QueryClient | null): void {
  const id: string = noteKeyOf(scope, key);
  lastQueryClientById.set(id, qc);
  clearSaveTimer(id);
  const timer = setTimeout(() => {
    saveTimers.delete(id);
    void flushNoteSave(scope, key, qc);
  }, debounceDelayMs);
  saveTimers.set(id, timer);
}

/** 0ms 更新内存与本地草稿，并启动 800ms 防抖同步；未载入远端基线前拒绝写入，避免空基线覆写远端或本地草稿 */
export function updateNoteMarkdown(
  scope: NoteScope,
  key: string,
  markdown: string,
  qc: QueryClient | null,
  opts?: { external?: boolean; readOnly?: boolean; immediate?: boolean; lastSentAt?: number; preserveTrailing?: boolean },
): NoteEntryState {
  const id: string = noteKeyOf(scope, key);
  const cur: NoteEntryState = getEntry(scope, key);
  if (!cur.loaded || cur.meta?.encoding_error) {
    return cur;
  }
  lastQueryClientById.set(id, qc);
  const cleaned: string = tidyNoteMarkdown(markdown, { preserveTrailing: opts?.preserveTrailing });
  const counts = scanNoteBlocks(cleaned);
  const next: NoteEntryState = patchEntry(scope, key, {
    markdown: cleaned,
    loaded: true,
    dirty: true,
    syncStatus: cur.localConflict ? 'conflict' : 'saving',
    syncError: '',
    itemCount: counts.itemCount,
    unsentCount: counts.unsentCount,
    ...(opts?.external ? { externalRev: cur.externalRev + 1 } : {}),
  });
  persistLocalDraftNow(scope, key, {
    markdown: cleaned,
    baseRev: cur.serverRev,
    updatedAt: Date.now(),
    dirty: true,
    ...(opts?.lastSentAt !== undefined ? { lastSentAt: opts.lastSentAt } : {}),
  });
  if (opts?.readOnly || next.localConflict) return next;
  if (opts?.immediate) {
    void flushNoteSave(scope, key, qc, { lastSentAt: opts.lastSentAt });
  } else {
    scheduleDebouncedSave(scope, key, qc);
  }
  return next;
}

/** 将一条带回跳锚点的摘录追加到指定笔记：条目未载入时先等 fetchNote 拉回远端与旧草稿再顺序追加，不覆写也不弹假冲突 */
export function appendExcerptToNote(
  scope: NoteScope,
  key: string,
  excerptMarkdown: string,
  qc: QueryClient | null,
  opts?: { paneId?: string; readOnly?: boolean },
): NoteEntryState {
  if (!key || !excerptMarkdown.trim()) return getEntry(scope, key);
  const id: string = noteKeyOf(scope, key);
  lastQueryClientById.set(id, qc);
  if (opts?.paneId) setNoteRailOpen(opts.paneId, true);

  const cur: NoteEntryState = getEntry(scope, key);
  if (cur.meta?.encoding_error) {
    return cur;
  }
  if (!cur.loaded || cur.loading) {
    const queue: PendingExcerptItem[] = pendingExcerpts.get(id) ?? [];
    queue.push({ id: makeNoteOpId(), excerpt: excerptMarkdown, readOnly: opts?.readOnly });
    pendingExcerpts.set(id, queue);
    void fetchNote(scope, key, qc, { readOnly: opts?.readOnly });
    return getEntry(scope, key);
  }
  const nextMd: string = appendNoteBlock(cur.markdown, excerptMarkdown);
  return updateNoteMarkdown(scope, key, nextMd, qc, { external: true, readOnly: opts?.readOnly });
}

function finalizeSuccessfulSave(
  scope: NoteScope,
  key: string,
  sentMarkdown: string,
  nextRev: string,
  nextMeta: NoteMeta | null,
): void {
  const id: string = noteKeyOf(scope, key);
  needsReconcileIds.delete(id);
  uncertainSentMd.delete(id);
  const latest: NoteEntryState = getEntry(scope, key);
  const stillDirty: boolean = tidyNoteMarkdown(latest.markdown) !== sentMarkdown;

  persistLocalDraftNow(scope, key, {
    markdown: latest.markdown,
    baseRev: nextRev,
    updatedAt: Date.now(),
    dirty: stillDirty,
  });
  const resolvedMeta: NoteMeta | null = nextMeta
    ?? (latest.meta?.encoding_error ? null : latest.meta);
  patchEntry(scope, key, {
    serverRev: nextRev,
    meta: resolvedMeta,
    dirty: stillDirty,
    syncStatus: stillDirty ? 'saving' : 'saved',
    syncError: '',
    localConflict: null,
    lastSavedAt: Date.now(),
  });
}

/** 单次串行保存执行体（仅由 flushNoteSave 的单通道队列调用） */
async function executeOneSave(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts: QueuedSaveOpts,
): Promise<boolean> {
  const id: string = noteKeyOf(scope, key);
  let snap: NoteEntryState = getEntry(scope, key);
  if (!snap.loaded && !opts.force) return false;
  if (snap.meta?.encoding_error && !opts.force) {
    if (snap.syncStatus === 'saving') {
      patchEntry(scope, key, {
        syncStatus: 'error',
        syncError: ENCODING_HOLD_MESSAGE,
      });
    }
    return false;
  }
  if (!snap.dirty && !opts.force && opts.lastSentAt === undefined) return true;
  if (snap.localConflict && !opts.force) return false;

  // 若上一次保存发生超时或回执缺 data，下次保存前先重拉远端对齐基线，避免误撞冲突
  if (needsReconcileIds.has(id) && !opts.force) {
    const aligned = await fetchRemoteWithDataRetry(scope, key, qc);
    if (aligned.ok === false) {
      patchEntry(scope, key, {
        syncStatus: 'error',
        syncError: '未能确认远端版本，内容已保存在本机，可稍后重试',
      });
      return false;
    }
    const remoteMd: string = tidyNoteMarkdown(typeof aligned.data.markdown === 'string' ? aligned.data.markdown : '');
    const remoteMeta: NoteMeta | null = aligned.data.meta ?? null;
    if (remoteMeta?.encoding_error) {
      holdForEncoding(scope, key, remoteMeta);
      return false;
    }
    const remoteRev: string = remoteMeta?.rev ?? (remoteMd ? '' : '');
    const latestNow: NoteEntryState = getEntry(scope, key);
    const localTidied: string = tidyNoteMarkdown(latestNow.markdown);
    const prevUncertain: string | undefined = uncertainSentMd.get(id);

    needsReconcileIds.delete(id);
    if (remoteMd === localTidied) {
      const effectiveRev: string = remoteRev || (localTidied === '' ? EMPTY_NOTE_REV : latestNow.serverRev);
      finalizeSuccessfulSave(scope, key, localTidied, effectiveRev, remoteMeta);
      return true;
    }
    if (remoteRev === latestNow.serverRev) {
      // 远端还是原版本，说明上次超时确实未落盘，直接继续发送
      uncertainSentMd.delete(id);
    } else if (prevUncertain !== undefined && remoteMd === prevUncertain) {
      // 上次超时那次其实已写入远端，用户其后又继续编辑了新内容 → 推进 serverRev 基线后无缝继续保存
      uncertainSentMd.delete(id);
      snap = patchEntry(scope, key, {
        serverRev: remoteRev,
        ...(remoteMeta ? { meta: remoteMeta } : {}),
      });
    } else {
      uncertainSentMd.delete(id);
      patchEntry(scope, key, {
        syncStatus: 'conflict',
        syncError: '',
        ...(remoteMeta ? { meta: remoteMeta } : {}),
        localConflict: {
          remoteMarkdown: remoteMd,
          remoteRev,
          message: '这份笔记在别处已更新，请先确认保留哪一版或合并',
        },
      });
      return false;
    }
    snap = getEntry(scope, key);
  }

  const sentMarkdown: string = tidyNoteMarkdown(snap.markdown);
  if (utf8Bytes(sentMarkdown) > NOTE_MAX_BYTES) {
    patchEntry(scope, key, {
      syncStatus: 'error',
      syncError: '笔记内容超过 200 KB 上限，请精简后再保存',
    });
    return false;
  }

  const sentBaseRev: string = snap.serverRev;
  patchEntry(scope, key, { syncStatus: 'saving', syncError: '' });

  const payload: NoteOpPayload = {
    action: 'save',
    scope,
    markdown: sentMarkdown,
    base_rev: sentBaseRev,
    unsent_count: snap.unsentCount,
    ...(opts.force ? { force: true } : {}),
    ...(opts.lastSentAt !== undefined ? { last_sent_at: opts.lastSentAt } : {}),
  };
  const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload);
  inFlightSentMd.set(id, sentMarkdown);
  let res: OpResult;
  try {
    res = await noteOpRunner(req, qc, NOTE_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      needsReconcileIds.add(id);
      uncertainSentMd.set(id, sentMarkdown);
    }
  } finally {
    if (inFlightSentMd.get(id) === sentMarkdown) inFlightSentMd.delete(id);
  }

  if (res.phase === 'timeout') {
    patchEntry(scope, key, {
      syncStatus: 'error',
      syncError: '保存等待超时，内容可能已同步，下次保存或重试将先对齐远端版本',
    });
    return false;
  }

  if (res.phase !== 'done') {
    patchEntry(scope, key, {
      syncStatus: 'error',
      syncError: res.message || '同步未完成，内容已保存在本机，可稍后重试',
    });
    return false;
  }

  const data: NoteOpResult | undefined = asNoteResult(res.data);

  // 回执为 done 但缺 data（或非空正文保存回执既无 conflict 又缺新版本号）→ 按状态未知自动重拉对齐，绝不滞留旧 base_rev
  if (!data || (!data.conflict && sentMarkdown !== '' && !data.meta?.rev)) {
    const aligned = await fetchRemoteWithDataRetry(scope, key, qc);
    if (aligned.ok) {
      const remoteMd: string = tidyNoteMarkdown(typeof aligned.data.markdown === 'string' ? aligned.data.markdown : '');
      const remoteMeta: NoteMeta | null = aligned.data.meta ?? null;
      if (remoteMeta?.encoding_error) {
        holdForEncoding(scope, key, remoteMeta);
        return false;
      }
      const remoteRev: string = remoteMeta?.rev ?? (remoteMd === '' ? EMPTY_NOTE_REV : '');
      if (remoteMd === sentMarkdown && (remoteRev || sentMarkdown === '')) {
        finalizeSuccessfulSave(scope, key, sentMarkdown, remoteRev || EMPTY_NOTE_REV, remoteMeta);
        return true;
      }
      if (remoteRev && remoteRev !== sentBaseRev) {
        patchEntry(scope, key, {
          syncStatus: 'conflict',
          syncError: '',
          ...(remoteMeta ? { meta: remoteMeta } : {}),
          localConflict: {
            remoteMarkdown: remoteMd,
            remoteRev,
            message: '这份笔记在别处已更新，请先确认保留哪一版或合并',
          },
        });
        return false;
      }
    }
    needsReconcileIds.add(id);
    uncertainSentMd.set(id, sentMarkdown);
    patchEntry(scope, key, {
      syncStatus: 'error',
      syncError: '保存回执缺少版本信息，下次保存将先对齐远端版本',
    });
    return false;
  }

  if (data.conflict && data.meta?.encoding_error) {
    holdForEncoding(scope, key, data.meta);
    return false;
  }
  if (data.conflict && data.conflict.kind === 'local_rev_mismatch') {
    const remoteMd: string = tidyNoteMarkdown(typeof data.markdown === 'string' ? data.markdown : '');
    const remoteRev: string = String(data.conflict.remote_rev ?? data.meta?.rev ?? '');
    // 远端内容与刚发出的完全一致 → 按成功处理并推进版本号，不弹假冲突
    if (remoteMd === sentMarkdown) {
      const alignedRev: string = remoteRev || (sentMarkdown === '' ? EMPTY_NOTE_REV : sentBaseRev);
      finalizeSuccessfulSave(scope, key, sentMarkdown, alignedRev, data.meta ?? null);
      return true;
    }
    // 远端为空文件且本地以空 base_rev 首次保存时，不弹出误报冲突，自动对齐空版本后重试一次
    if (!remoteMd && !sentBaseRev && remoteRev && !opts.force) {
      patchEntry(scope, key, { serverRev: remoteRev });
      const retryPayload: NoteOpPayload = {
        ...payload,
        base_rev: remoteRev,
      };
      inFlightSentMd.set(id, sentMarkdown);
      let retryRes: OpResult;
      try {
        retryRes = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, retryPayload), qc, NOTE_OP_WAIT_MS);
      } finally {
        if (inFlightSentMd.get(id) === sentMarkdown) inFlightSentMd.delete(id);
      }
      const retryData: NoteOpResult | undefined = retryRes.phase === 'done' ? asNoteResult(retryRes.data) : undefined;
      if (retryRes.phase === 'done' && retryData && !retryData.conflict && (sentMarkdown === '' || retryData.meta?.rev)) {
        const nextMeta: NoteMeta | null = retryData.meta ?? null;
        const nextRev: string = nextMeta?.rev ?? (sentMarkdown === '' ? EMPTY_NOTE_REV : remoteRev);
        finalizeSuccessfulSave(scope, key, sentMarkdown, nextRev, nextMeta);
        return true;
      }
    }
    patchEntry(scope, key, {
      syncStatus: 'conflict',
      syncError: '',
      ...(data.meta ? { meta: data.meta } : {}),
      localConflict: {
        remoteMarkdown: remoteMd,
        remoteRev,
        message: data.conflict.message || '这份笔记在别处已更新，请先确认保留哪一版或合并',
      },
    });
    return false;
  }

  const nextMeta: NoteMeta | null = data.meta ?? null;
  const nextRev: string = nextMeta?.rev ?? (sentMarkdown === '' ? EMPTY_NOTE_REV : sentBaseRev);
  finalizeSuccessfulSave(scope, key, sentMarkdown, nextRev, nextMeta);
  return true;
}

function mergeQueuedSaveOpts(prev: QueuedSaveOpts | undefined, next: QueuedSaveOpts | undefined): QueuedSaveOpts {
  return {
    ...(prev?.force || next?.force ? { force: true } : {}),
    ...(next?.lastSentAt !== undefined
      ? { lastSentAt: next.lastSentAt }
      : prev?.lastSentAt !== undefined
        ? { lastSentAt: prev.lastSentAt }
        : {}),
  };
}

/** 单通道串行保存队列：同一笔记任意并发调用均严格串行排空，绝不同时发同 base_rev 的两份保存 */
export async function flushNoteSave(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; lastSentAt?: number },
): Promise<boolean> {
  if (!key) return false;
  const id: string = noteKeyOf(scope, key);
  lastQueryClientById.set(id, qc);
  clearSaveTimer(id);

  const merged: QueuedSaveOpts = mergeQueuedSaveOpts(queuedSaveOpts.get(id), opts);
  queuedSaveOpts.set(id, merged);

  const existingLane = saveLaneInFlight.get(id);
  if (existingLane) {
    const laneOk: boolean = await existingLane;
    // 若上一条通道退出后仍残留后续入队的保存请求，再启一条串行通道接力
    if (queuedSaveOpts.has(id) && !saveLaneInFlight.has(id)) {
      return flushNoteSave(scope, key, qc);
    }
    return laneOk;
  }

  const lane = (async (): Promise<boolean> => {
    let lastOk = true;
    while (queuedSaveOpts.has(id)) {
      const curOpts: QueuedSaveOpts = queuedSaveOpts.get(id) ?? {};
      queuedSaveOpts.delete(id);
      lastOk = await executeOneSave(scope, key, qc, curOpts);
      if (!lastOk) {
        queuedSaveOpts.delete(id);
        break;
      }
      // 本轮保存 RTT 期间若又有新编辑且无防抖定时器，直接串行再刷一轮或交给已有防抖定时器
      const after: NoteEntryState = getEntry(scope, key);
      if (after.dirty && !after.localConflict && !queuedSaveOpts.has(id) && !saveTimers.has(id)) {
        queuedSaveOpts.set(id, {});
      }
    }
    return lastOk;
  })();

  saveLaneInFlight.set(id, lane);
  try {
    return await lane;
  } finally {
    if (saveLaneInFlight.get(id) === lane) saveLaneInFlight.delete(id);
  }
}

/** 切后台（visibilitychange hidden）或关页（pagehide）时，将全部未落盘脏草稿与排队摘录同步刷盘并尽力发起保存 */
export function flushDirtyNotesOnHide(qc: QueryClient | null = null): number {
  const entries = useNoteStore.getState().entries;
  let flushed = 0;
  const flushedIds = new Set<string>();
  for (const [id, entry] of Object.entries(entries)) {
    if (!entry.loaded || !entry.dirty) continue;
    persistStash(
      entry.scope,
      entry.key,
      { markdown: entry.markdown, baseRev: entry.serverRev, dirty: true },
      pendingExcerpts.get(id) ?? [],
    );
    flushed += 1;
    flushedIds.add(id);
    if (!entry.localConflict && !entry.meta?.encoding_error) {
      const effectiveQc: QueryClient | null = qc ?? lastQueryClientById.get(id) ?? null;
      if (saveTimers.has(id) || !saveLaneInFlight.has(id)) {
        void flushNoteSave(entry.scope, entry.key, effectiveQc);
      }
    }
  }
  for (const [id, queued] of pendingExcerpts.entries()) {
    if (flushedIds.has(id) || queued.length === 0) continue;
    const sep: number = id.indexOf(':');
    if (sep <= 0) continue;
    const scope = id.slice(0, sep) as NoteScope;
    const key: string = id.slice(sep + 1);
    const entry: NoteEntryState | undefined = entries[id];
    // 没载入的笔记界面上是拼了暂存摘录的预览，写回去刷新后会再合入一遍，所以写 fetchNote 读到的原草稿。
    // 还没读到本机草稿（摘录刚点、拉取还没起步）时不写：这时写空正文会盖掉本机原有的草稿
    const draft: Omit<LocalDraftRecord, 'updatedAt' | 'pendingExcerpts'> | null | undefined = entry?.loaded
      ? { markdown: entry.markdown, baseRev: entry.serverRev, dirty: entry.dirty }
      : stagedDrafts.get(id);
    if (draft === undefined) continue;
    persistStash(scope, key, draft, queued);
    flushed += 1;
  }
  return flushed;
}

/** 解决本地 note.md 的 base_rev 冲突：保留我的草稿覆盖（后端自动留存 .bak）、采用远端或合并两版 */
export async function resolveLocalNoteConflict(
  scope: NoteScope,
  key: string,
  choice: 'keep_mine' | 'use_remote' | 'merge',
  qc: QueryClient | null,
): Promise<boolean> {
  const id: string = noteKeyOf(scope, key);
  const cur: NoteEntryState = getEntry(scope, key);
  const conflict: LocalNoteConflict | null = cur.localConflict;
  if (!conflict) return true;

  needsReconcileIds.delete(id);
  uncertainSentMd.delete(id);

  if (choice === 'use_remote') {
    const remoteMd: string = tidyNoteMarkdown(conflict.remoteMarkdown);
    const counts = scanNoteBlocks(remoteMd);
    persistLocalDraftNow(scope, key, {
      markdown: remoteMd,
      baseRev: conflict.remoteRev,
      updatedAt: Date.now(),
      dirty: false,
    });
    patchEntry(scope, key, {
      markdown: remoteMd,
      serverRev: conflict.remoteRev,
      dirty: false,
      syncStatus: 'saved',
      syncError: '',
      itemCount: counts.itemCount,
      unsentCount: counts.unsentCount,
      localConflict: null,
      externalRev: cur.externalRev + 1,
    });
    return true;
  }

  if (choice === 'merge') {
    const merged: string = mergeLocalAndRemoteMarkdown(cur.markdown, conflict.remoteMarkdown);
    const counts = scanNoteBlocks(merged);
    patchEntry(scope, key, {
      markdown: merged,
      serverRev: conflict.remoteRev,
      dirty: true,
      syncStatus: 'saving',
      syncError: '',
      itemCount: counts.itemCount,
      unsentCount: counts.unsentCount,
      localConflict: null,
      externalRev: cur.externalRev + 1,
    });
    persistLocalDraftNow(scope, key, {
      markdown: merged,
      baseRev: conflict.remoteRev,
      updatedAt: Date.now(),
      dirty: true,
    });
    return flushNoteSave(scope, key, qc);
  }

  // keep_mine：强制覆盖保存（后端先落本地 note.bak.<ts>.md 快照）
  patchEntry(scope, key, { localConflict: null, syncStatus: 'saving' });
  return flushNoteSave(scope, key, qc, { force: true });
}

/* ---------- 飞书文档联动动作（入口即置忙防重、超时延长至 100s 并引导去飞书确认） ---------- */

export async function createFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { title?: string; parentToken?: string; fallbackBot?: boolean },
): Promise<{ ok: boolean; timeout?: boolean; message: string; doc?: NoteOpDoc }> {
  const id: string = noteKeyOf(scope, key);
  if (feishuInFlight.has(id) || getEntry(scope, key).feishuBusy) {
    return { ok: false, message: '飞书文档操作正在处理，请稍候' };
  }
  feishuInFlight.add(id);
  patchEntry(scope, key, { feishuBusy: true, feishuError: '', feishuConflict: null });
  try {
    const cur: NoteEntryState = getEntry(scope, key);
    if (cur.dirty && !cur.localConflict) {
      const saved: boolean = await flushNoteSave(scope, key, qc);
      if (!saved) {
        const msg: string = getEntry(scope, key).syncError || '请先解决本地保存冲突再同步到飞书';
        patchEntry(scope, key, { feishuError: msg });
        return { ok: false, message: msg };
      }
    }
    const payload: NoteOpPayload = {
      action: 'doc_create',
      scope,
      ...(opts?.title?.trim() ? { title: opts.title.trim() } : {}),
      ...(opts?.parentToken?.trim() ? { parent_token: opts.parentToken.trim() } : {}),
      ...(opts?.fallbackBot ? { fallback_bot: true } : {}),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = '创建请求已提交但等待超时，文档可能已在飞书生成，请先去飞书云空间确认，避免重复创建';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '创建飞书文档失败';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    patchEntry(scope, key, {
      feishuError: '',
      ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
      ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
      ...(typeof data?.feishu_hint === 'string' ? { feishuHint: data.feishu_hint } : {}),
      ...(data?.doc?.mode === 'bot_copy' ? { lastExportedCopy: data.doc } : {}),
    });
    return { ok: true, message: res.message || '已创建飞书文档', doc: data?.doc };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

export async function bindFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  docUrl: string,
  qc: QueryClient | null,
): Promise<{ ok: boolean; timeout?: boolean; message: string; doc?: NoteOpDoc }> {
  const id: string = noteKeyOf(scope, key);
  if (feishuInFlight.has(id) || getEntry(scope, key).feishuBusy) {
    return { ok: false, message: '飞书文档操作正在处理，请稍候' };
  }
  feishuInFlight.add(id);
  patchEntry(scope, key, { feishuBusy: true, feishuError: '', feishuConflict: null });
  try {
    const payload: NoteOpPayload = {
      action: 'doc_bind',
      scope,
      doc_url: docUrl.trim(),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = '关联请求已提交但等待超时，请稍后刷新笔记或去飞书确认是否已生效';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '关联飞书文档失败';
      patchEntry(scope, key, { feishuError: msg });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    patchEntry(scope, key, {
      feishuError: '',
      ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
      ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
    });
    return { ok: true, message: res.message || '已关联飞书文档', doc: data?.doc };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

export async function syncFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  syncMode: NoteSyncMode,
  qc: QueryClient | null,
  appendMarkdown?: string,
  confirmToken?: string,
): Promise<{ ok: boolean; timeout?: boolean; message: string; conflict?: NoteOpConflict; doc?: NoteOpDoc }> {
  const id: string = noteKeyOf(scope, key);
  const beforeEntry: NoteEntryState = getEntry(scope, key);
  if (feishuInFlight.has(id) || beforeEntry.feishuBusy) {
    return { ok: false, message: '飞书文档正在同步，请稍候' };
  }
  const resolvedConfirmToken: string = syncMode === 'overwrite_force'
    ? (confirmToken ?? beforeEntry.feishuConflict?.confirm_token ?? '').trim()
    : '';
  feishuInFlight.add(id);
  patchEntry(scope, key, {
    feishuBusy: true,
    feishuError: '',
    ...(syncMode === 'overwrite_force' ? {} : { feishuConflict: null }),
  });
  try {
    const cur: NoteEntryState = getEntry(scope, key);
    if (cur.dirty && !cur.localConflict) {
      const saved: boolean = await flushNoteSave(scope, key, qc);
      if (!saved) {
        const msg: string = getEntry(scope, key).syncError || '请先完成本地保存后再同步到飞书';
        patchEntry(scope, key, { feishuError: msg });
        return { ok: false, message: msg };
      }
    }
    const payload: NoteOpPayload = {
      action: 'doc_sync',
      scope,
      sync_mode: syncMode,
      ...(appendMarkdown?.trim() ? { append_markdown: appendMarkdown.trim() } : {}),
      ...(resolvedConfirmToken ? { confirm_token: resolvedConfirmToken } : {}),
    };
    const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
    if (res.phase === 'timeout') {
      const msg = syncMode === 'append'
        ? '追加请求已提交但等待超时，内容可能已写入飞书文档，请先去飞书文档确认，避免重复追加'
        : '同步请求已提交但等待超时，请先去飞书文档确认当前内容是否已更新';
      patchEntry(scope, key, { feishuError: msg, feishuConflict: null });
      return { ok: false, timeout: true, message: msg };
    }
    if (res.phase !== 'done') {
      const msg: string = res.message || '同步飞书文档失败';
      patchEntry(scope, key, { feishuError: msg, feishuConflict: null });
      return { ok: false, message: msg };
    }
    const data: NoteOpResult | undefined = asNoteResult(res.data);
    if (data?.conflict) {
      patchEntry(scope, key, {
        feishuError: '',
        ...(data.meta ? { meta: data.meta } : {}),
        feishuConflict: data.conflict,
      });
      return { ok: false, message: data.conflict.message || res.message, conflict: data.conflict };
    }
    patchEntry(scope, key, {
      feishuError: '',
      feishuConflict: null,
      ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
    });
    return { ok: true, message: res.message || '已同步到飞书文档', doc: data?.doc };
  } finally {
    feishuInFlight.delete(id);
    patchEntry(scope, key, { feishuBusy: false });
  }
}

export function clearFeishuNoteConflict(scope: NoteScope, key: string): void {
  patchEntry(scope, key, { feishuConflict: null, feishuError: '' });
}

/* ---------- 内部驱动注入（供单测在无浏览器/无网络环境中验证状态机） ---------- */

export function configureNoteRuntimeForTest(opts: {
  storage?: NoteDraftPersistence;
  runner?: NoteOpRunner;
  debounceMs?: number;
  site?: string;
  who?: string;
}): void {
  if (opts.storage) draftStorage = opts.storage;
  if (opts.runner) noteOpRunner = opts.runner;
  if (typeof opts.debounceMs === 'number') debounceDelayMs = opts.debounceMs;
  if (opts.site !== undefined || opts.who !== undefined) {
    explicitScopeTag = hash(`${opts.site ?? ''}\u0000${opts.who ?? ''}`);
  }
}

export function resetNoteStoreForTest(): void {
  clearRuntimeMaps();
  explicitScopeTag = null;
  draftStorage = defaultPersistence();
  noteOpRunner = defaultNoteOpRunner;
  debounceDelayMs = NOTE_DEBOUNCE_MS;
  useNoteStore.setState({
    openByPane: {},
    scopeByTopic: {},
    railWidth: NOTE_WIDTH_DEFAULT,
    sourceModeById: {},
    entries: {},
  });
}
