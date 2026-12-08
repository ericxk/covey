/**
 * 旁栏精读笔记前端状态仓库与同步引擎（Zustand + idb-keyval）：
 * - 按 scope + key（topic:<id> / project:<id>）严格隔离，互不串台；
 * - 0ms 本地秒存（IndexedDB 优先，受限环境自动回落 localStorage），刷新/断网/Bridge 重启零丢字；
 * - 800ms 防抖同步 note_op:save，内置在途写锁与并发合并，避免连续敲字丢尾部改动；
 * - 乐观锁 base_rev 冲突拦截（local_rev_mismatch）与三选一化解（保留本地强盖、采用远端、合并两版）；
 * - 飞书文档探测、一键创建、关联、默认安全追加与覆盖前体检/冲突状态托管；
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
const DRAFT_KEY_PREFIX = 'covey.note.v1:';
const NOTE_OP_WAIT_MS = 25_000;
const FEISHU_OP_WAIT_MS = 45_000;

export type NoteSyncStatus = 'idle' | 'loading' | 'saving' | 'saved' | 'conflict' | 'error';

export interface LocalDraftRecord {
  markdown: string;
  baseRev: string;
  updatedAt: number;
  dirty: boolean;
  lastSentAt?: number;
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

function defaultPersistence(): NoteDraftPersistence {
  const lsGet = (k: string): LocalDraftRecord | undefined => {
    if (typeof window === 'undefined') return undefined;
    try {
      const raw: string | null = window.localStorage.getItem(k);
      if (!raw) return undefined;
      const parsed = JSON.parse(raw) as Partial<LocalDraftRecord>;
      if (typeof parsed.markdown !== 'string') return undefined;
      return {
        markdown: parsed.markdown,
        baseRev: typeof parsed.baseRev === 'string' ? parsed.baseRev : '',
        updatedAt: typeof parsed.updatedAt === 'number' ? parsed.updatedAt : Date.now(),
        dirty: parsed.dirty === true,
        ...(typeof parsed.lastSentAt === 'number' ? { lastSentAt: parsed.lastSentAt } : {}),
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
      if (typeof indexedDB !== 'undefined') {
        try {
          const val = await idbGet<LocalDraftRecord>(key);
          if (val && typeof val.markdown === 'string') return val;
        } catch {
          /* 受限 WebView 回退 localStorage */
        }
      }
      return lsGet(key);
    },
    set: async (key: string, value: LocalDraftRecord): Promise<void> => {
      if (typeof indexedDB !== 'undefined') {
        try {
          await idbSet(key, value);
          return;
        } catch {
          /* 回退 localStorage */
        }
      }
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

let draftStorage: NoteDraftPersistence = defaultPersistence();
let noteOpRunner: NoteOpRunner = defaultNoteOpRunner;
let debounceDelayMs: number = NOTE_DEBOUNCE_MS;

const saveTimers = new Map<string, ReturnType<typeof setTimeout>>();
const savingInFlight = new Map<string, Promise<boolean>>();
const pendingFlushAfterSave = new Set<string>();
const fetchingInFlight = new Map<string, Promise<NoteEntryState>>();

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

function persistLocalDraftNow(scope: NoteScope, key: string, record: LocalDraftRecord): void {
  const storageKey = `${DRAFT_KEY_PREFIX}${noteKeyOf(scope, key)}`;
  void draftStorage.set(storageKey, record);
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

export function setNoteRailWidth(width: number, persist = true): void {
  const clamped: number = clampNoteWidth(width);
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

/* ---------- 拉取、0ms 本地秒存与 800ms 防抖保存 ---------- */

export async function fetchNote(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; readOnly?: boolean },
): Promise<NoteEntryState> {
  if (!key) return emptyEntry(scope, key);
  const id: string = noteKeyOf(scope, key);
  const running = fetchingInFlight.get(id);
  if (running && !opts?.force) return running;

  const task = (async (): Promise<NoteEntryState> => {
    const existing: NoteEntryState = getEntry(scope, key);
    patchEntry(scope, key, { loading: true, syncStatus: existing.loaded ? existing.syncStatus : 'loading', syncError: '' });

    // 1. 先立即从本地 IndexedDB 恢复草稿（0ms 呈现，断网/刷页/Bridge 重启零丢字）
    const storageKey = `${DRAFT_KEY_PREFIX}${id}`;
    const localDraft: LocalDraftRecord | undefined = await draftStorage.get(storageKey);
    if (localDraft && localDraft.dirty && !getEntry(scope, key).dirty) {
      const counts = scanNoteBlocks(localDraft.markdown);
      patchEntry(scope, key, {
        markdown: localDraft.markdown,
        serverRev: localDraft.baseRev,
        dirty: true,
        itemCount: counts.itemCount,
        unsentCount: counts.unsentCount,
        externalRev: getEntry(scope, key).externalRev + 1,
      });
    }

    // 2. 向后端拉取权威版本与本机飞书登录探测状态
    const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, { action: 'fetch', scope });
    const res: OpResult = await noteOpRunner(req, qc, NOTE_OP_WAIT_MS);
    if (res.phase !== 'done') {
      return patchEntry(scope, key, {
        loaded: true,
        loading: false,
        syncStatus: getEntry(scope, key).dirty ? 'error' : 'error',
        syncError: res.message || '暂时没读到远端笔记，已保留本地草稿',
      });
    }

    const data: NoteOpResult | undefined = asNoteResult(res.data);
    const remoteMd: string = tidyNoteMarkdown(typeof data?.markdown === 'string' ? data.markdown : '');
    const remoteMeta: NoteMeta | null = data?.meta ?? null;
    const remoteRev: string = remoteMeta?.rev ?? (remoteMd ? '' : '');
    const feishuReady: boolean | null = typeof data?.feishu_ready === 'boolean' ? data.feishu_ready : getEntry(scope, key).feishuReady;
    const feishuHint: string = typeof data?.feishu_hint === 'string' ? data.feishu_hint : getEntry(scope, key).feishuHint;

    const latest: NoteEntryState = getEntry(scope, key);
    const hasLocalUnsynced: boolean = latest.dirty || Boolean(localDraft?.dirty);
    const candidateLocalMd: string = latest.dirty ? latest.markdown : (localDraft?.markdown ?? '');
    const candidateBaseRev: string = latest.dirty ? latest.serverRev : (localDraft?.baseRev ?? '');

    if (hasLocalUnsynced && tidyNoteMarkdown(candidateLocalMd) !== remoteMd) {
      // 远端没变（baseRev 匹配）→ 保留本地草稿并自动补推，零丢字
      if (candidateBaseRev === remoteRev) {
        const counts = scanNoteBlocks(candidateLocalMd);
        const next = patchEntry(scope, key, {
          markdown: candidateLocalMd,
          serverRev: remoteRev,
          loaded: true,
          loading: false,
          dirty: true,
          meta: remoteMeta,
          itemCount: counts.itemCount,
          unsentCount: counts.unsentCount,
          feishuReady,
          feishuHint,
          localConflict: null,
          syncError: '',
        });
        if (!opts?.readOnly) scheduleDebouncedSave(scope, key, qc);
        return next;
      }
      // 远端也发生了变化 → 暴露结构化冲突，不静默覆盖任何一方
      const counts = scanNoteBlocks(candidateLocalMd);
      return patchEntry(scope, key, {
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
        localConflict: {
          remoteMarkdown: remoteMd,
          remoteRev,
          message: '这份笔记在别处已更新，且你本机有尚未同步的草稿，请先选择保留哪一版或合并',
        },
      });
    }

    const counts = scanNoteBlocks(remoteMd);
    persistLocalDraftNow(scope, key, {
      markdown: remoteMd,
      baseRev: remoteRev,
      updatedAt: Date.now(),
      dirty: false,
    });
    return patchEntry(scope, key, {
      markdown: remoteMd,
      serverRev: remoteRev,
      loaded: true,
      loading: false,
      dirty: false,
      syncStatus: 'saved',
      syncError: '',
      meta: remoteMeta,
      itemCount: remoteMeta?.item_count ?? counts.itemCount,
      unsentCount: remoteMeta?.unsent_count ?? counts.unsentCount,
      feishuReady,
      feishuHint,
      localConflict: null,
      externalRev: latest.externalRev + 1,
    });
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
  clearSaveTimer(id);
  const timer = setTimeout(() => {
    saveTimers.delete(id);
    void flushNoteSave(scope, key, qc);
  }, debounceDelayMs);
  saveTimers.set(id, timer);
}

/** 0ms 更新内存与 IndexedDB 本地草稿，并启动 800ms 防抖同步 */
export function updateNoteMarkdown(
  scope: NoteScope,
  key: string,
  markdown: string,
  qc: QueryClient | null,
  opts?: { external?: boolean; readOnly?: boolean; immediate?: boolean; lastSentAt?: number },
): NoteEntryState {
  const cleaned: string = tidyNoteMarkdown(markdown);
  const cur: NoteEntryState = getEntry(scope, key);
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

/** 将一条带回跳锚点的摘录追加到指定笔记，自动完成 0ms 本地秒存与 800ms 同步 */
export function appendExcerptToNote(
  scope: NoteScope,
  key: string,
  excerptMarkdown: string,
  qc: QueryClient | null,
  opts?: { paneId?: string; readOnly?: boolean },
): NoteEntryState {
  const cur: NoteEntryState = getEntry(scope, key);
  const nextMd: string = appendNoteBlock(cur.markdown, excerptMarkdown);
  if (opts?.paneId) setNoteRailOpen(opts.paneId, true);
  return updateNoteMarkdown(scope, key, nextMd, qc, { external: true, readOnly: opts?.readOnly });
}

/** 立即将当前本地草稿刷到后端（支持强制覆盖与记录 last_sent_at） */
export async function flushNoteSave(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { force?: boolean; lastSentAt?: number },
): Promise<boolean> {
  if (!key) return false;
  const id: string = noteKeyOf(scope, key);
  clearSaveTimer(id);

  const inFlight = savingInFlight.get(id);
  if (inFlight) {
    pendingFlushAfterSave.add(id);
    await inFlight;
    if (!opts?.force && !opts?.lastSentAt && !getEntry(scope, key).dirty) return true;
  }

  const run = (async (): Promise<boolean> => {
    const snap: NoteEntryState = getEntry(scope, key);
    if (!snap.dirty && !opts?.force && opts?.lastSentAt === undefined) return true;
    if (snap.localConflict && !opts?.force) return false;

    const sentMarkdown: string = snap.markdown;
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
      ...(opts?.force ? { force: true } : {}),
      ...(opts?.lastSentAt !== undefined ? { last_sent_at: opts.lastSentAt } : {}),
    };
    const req: OutboxRequest = buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload);
    const res: OpResult = await noteOpRunner(req, qc, NOTE_OP_WAIT_MS);
    if (res.phase !== 'done') {
      patchEntry(scope, key, {
        syncStatus: 'error',
        syncError: res.message || '同步未完成，内容已保存在本机，可稍后重试',
      });
      return false;
    }

    const data: NoteOpResult | undefined = asNoteResult(res.data);
    if (data?.conflict && data.conflict.kind === 'local_rev_mismatch') {
      const remoteMd: string = tidyNoteMarkdown(typeof data.markdown === 'string' ? data.markdown : '');
      const remoteRev: string = String(data.conflict.remote_rev ?? data.meta?.rev ?? '');
      // 远端为空文件且本地以空 base_rev 首次保存时，不弹出误报冲突，自动对齐空版本后重试一次
      if (!remoteMd && !sentBaseRev && remoteRev && !opts?.force) {
        patchEntry(scope, key, { serverRev: remoteRev });
        const retryPayload: NoteOpPayload = {
          ...payload,
          base_rev: remoteRev,
        };
        const retryRes: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, retryPayload), qc, NOTE_OP_WAIT_MS);
        const retryData: NoteOpResult | undefined = retryRes.phase === 'done' ? asNoteResult(retryRes.data) : undefined;
        if (retryRes.phase === 'done' && !retryData?.conflict) {
          const nextMeta: NoteMeta | null = retryData?.meta ?? null;
          const nextRev: string = nextMeta?.rev ?? (sentMarkdown.trim() === '' ? EMPTY_NOTE_REV : remoteRev);
          const latest: NoteEntryState = getEntry(scope, key);
          const stillDirty: boolean = latest.markdown !== sentMarkdown;
          persistLocalDraftNow(scope, key, {
            markdown: latest.markdown,
            baseRev: nextRev,
            updatedAt: Date.now(),
            dirty: stillDirty,
          });
          patchEntry(scope, key, {
            serverRev: nextRev,
            meta: nextMeta,
            dirty: stillDirty,
            syncStatus: stillDirty ? 'saving' : 'saved',
            syncError: '',
            localConflict: null,
            lastSavedAt: Date.now(),
          });
          if (stillDirty) scheduleDebouncedSave(scope, key, qc);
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

    const nextMeta: NoteMeta | null = data?.meta ?? null;
    const nextRev: string = nextMeta?.rev ?? (sentMarkdown.trim() === '' ? EMPTY_NOTE_REV : sentBaseRev);
    const latest: NoteEntryState = getEntry(scope, key);
    const stillDirty: boolean = latest.markdown !== sentMarkdown;

    persistLocalDraftNow(scope, key, {
      markdown: latest.markdown,
      baseRev: nextRev,
      updatedAt: Date.now(),
      dirty: stillDirty,
    });
    patchEntry(scope, key, {
      serverRev: nextRev,
      meta: nextMeta,
      dirty: stillDirty,
      syncStatus: stillDirty ? 'saving' : 'saved',
      syncError: '',
      localConflict: null,
      lastSavedAt: Date.now(),
    });
    if (stillDirty) {
      scheduleDebouncedSave(scope, key, qc);
    }
    return true;
  })();

  savingInFlight.set(id, run);
  try {
    const ok: boolean = await run;
    if (pendingFlushAfterSave.delete(id) && getEntry(scope, key).dirty && !getEntry(scope, key).localConflict) {
      scheduleDebouncedSave(scope, key, qc);
    }
    return ok;
  } finally {
    if (savingInFlight.get(id) === run) savingInFlight.delete(id);
  }
}

/** 解决本地 note.md 的 base_rev 冲突：保留我的草稿覆盖（后端自动留存 .bak）、采用远端或合并两版 */
export async function resolveLocalNoteConflict(
  scope: NoteScope,
  key: string,
  choice: 'keep_mine' | 'use_remote' | 'merge',
  qc: QueryClient | null,
): Promise<boolean> {
  const cur: NoteEntryState = getEntry(scope, key);
  const conflict: LocalNoteConflict | null = cur.localConflict;
  if (!conflict) return true;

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

/* ---------- 飞书文档联动动作（创建 / 关联 / 安全追加 / 覆盖体检与确认） ---------- */

export async function createFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  qc: QueryClient | null,
  opts?: { title?: string; parentToken?: string; fallbackBot?: boolean },
): Promise<{ ok: boolean; message: string; doc?: NoteOpDoc }> {
  const cur: NoteEntryState = getEntry(scope, key);
  if (cur.dirty && !cur.localConflict) {
    const saved: boolean = await flushNoteSave(scope, key, qc);
    if (!saved) {
      return { ok: false, message: getEntry(scope, key).syncError || '请先解决本地保存冲突再同步到飞书' };
    }
  }
  patchEntry(scope, key, { feishuBusy: true, feishuError: '', feishuConflict: null });
  const payload: NoteOpPayload = {
    action: 'doc_create',
    scope,
    ...(opts?.title?.trim() ? { title: opts.title.trim() } : {}),
    ...(opts?.parentToken?.trim() ? { parent_token: opts.parentToken.trim() } : {}),
    ...(opts?.fallbackBot ? { fallback_bot: true } : {}),
  };
  const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
  if (res.phase !== 'done') {
    const msg: string = res.message || '创建飞书文档失败';
    patchEntry(scope, key, { feishuBusy: false, feishuError: msg });
    return { ok: false, message: msg };
  }
  const data: NoteOpResult | undefined = asNoteResult(res.data);
  patchEntry(scope, key, {
    feishuBusy: false,
    feishuError: '',
    ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
    ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
    ...(typeof data?.feishu_hint === 'string' ? { feishuHint: data.feishu_hint } : {}),
    ...(data?.doc?.mode === 'bot_copy' ? { lastExportedCopy: data.doc } : {}),
  });
  return { ok: true, message: res.message || '已创建飞书文档', doc: data?.doc };
}

export async function bindFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  docUrl: string,
  qc: QueryClient | null,
): Promise<{ ok: boolean; message: string; doc?: NoteOpDoc }> {
  patchEntry(scope, key, { feishuBusy: true, feishuError: '', feishuConflict: null });
  const payload: NoteOpPayload = {
    action: 'doc_bind',
    scope,
    doc_url: docUrl.trim(),
  };
  const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
  if (res.phase !== 'done') {
    const msg: string = res.message || '关联飞书文档失败';
    patchEntry(scope, key, { feishuBusy: false, feishuError: msg });
    return { ok: false, message: msg };
  }
  const data: NoteOpResult | undefined = asNoteResult(res.data);
  patchEntry(scope, key, {
    feishuBusy: false,
    feishuError: '',
    ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
    ...(typeof data?.feishu_ready === 'boolean' ? { feishuReady: data.feishu_ready } : {}),
  });
  return { ok: true, message: res.message || '已关联飞书文档', doc: data?.doc };
}

export async function syncFeishuNoteDoc(
  scope: NoteScope,
  key: string,
  syncMode: NoteSyncMode,
  qc: QueryClient | null,
  appendMarkdown?: string,
): Promise<{ ok: boolean; message: string; conflict?: NoteOpConflict; doc?: NoteOpDoc }> {
  const cur: NoteEntryState = getEntry(scope, key);
  if (cur.dirty && !cur.localConflict) {
    const saved: boolean = await flushNoteSave(scope, key, qc);
    if (!saved) {
      return { ok: false, message: getEntry(scope, key).syncError || '请先完成本地保存后再同步到飞书' };
    }
  }
  patchEntry(scope, key, { feishuBusy: true, feishuError: '', feishuConflict: null });
  const payload: NoteOpPayload = {
    action: 'doc_sync',
    scope,
    sync_mode: syncMode,
    ...(appendMarkdown?.trim() ? { append_markdown: appendMarkdown.trim() } : {}),
  };
  const res: OpResult = await noteOpRunner(buildNoteOutboxRequest(makeNoteOpId(), scope, key, payload), qc, FEISHU_OP_WAIT_MS);
  if (res.phase !== 'done') {
    const msg: string = res.message || '同步飞书文档失败';
    patchEntry(scope, key, { feishuBusy: false, feishuError: msg });
    return { ok: false, message: msg };
  }
  const data: NoteOpResult | undefined = asNoteResult(res.data);
  if (data?.conflict) {
    patchEntry(scope, key, {
      feishuBusy: false,
      feishuError: '',
      ...(data.meta ? { meta: data.meta } : {}),
      feishuConflict: data.conflict,
    });
    return { ok: false, message: data.conflict.message || res.message, conflict: data.conflict };
  }
  patchEntry(scope, key, {
    feishuBusy: false,
    feishuError: '',
    feishuConflict: null,
    ...(data?.meta ? { meta: data.meta, serverRev: data.meta.rev } : {}),
  });
  return { ok: true, message: res.message || '已同步到飞书文档', doc: data?.doc };
}

export function clearFeishuNoteConflict(scope: NoteScope, key: string): void {
  patchEntry(scope, key, { feishuConflict: null, feishuError: '' });
}

/* ---------- 内部驱动注入（供单测在无浏览器/无网络环境中验证状态机） ---------- */

export function configureNoteRuntimeForTest(opts: {
  storage?: NoteDraftPersistence;
  runner?: NoteOpRunner;
  debounceMs?: number;
}): void {
  if (opts.storage) draftStorage = opts.storage;
  if (opts.runner) noteOpRunner = opts.runner;
  if (typeof opts.debounceMs === 'number') debounceDelayMs = opts.debounceMs;
}

export function resetNoteStoreForTest(): void {
  for (const t of saveTimers.values()) clearTimeout(t);
  saveTimers.clear();
  savingInFlight.clear();
  pendingFlushAfterSave.clear();
  fetchingInFlight.clear();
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
