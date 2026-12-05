import { useSyncExternalStore } from 'react';
import { createSubscribers } from '@client/src/lib/subscribers';
import { SEEN_INTENT_MS, type SeenIntent } from '@client/src/data/topicSeen';

/** 每个对话在页面里的小状态：滚动位置、草稿、刚发出还没回来的话。切换对话、重载与保活切回都不丢；草稿与滚动位置另存进 localStorage。 */

export interface ScrollState {
  top: number;
  bottom: boolean;
  /** 离开时向上展开过的末屏窗口大小（仅历史位置持久化，刷新后恢复同窗口与同位置） */
  win?: number;
  /** 最近写入时间戳（ms），用于本地 LRU 淘汰 */
  at?: number;
}
const SCROLL_KEY = 'covey.scroll.v1';
const SCROLL_MAX = 120;
const SCROLL_WIN_MAX = 200;
const scrolls = new Map<string, ScrollState>();
const feedWins = new Map<string, number>();
let scrollLoaded = false;
let scrollSaveTimer = 0;

function ensureScrollLoaded(): void {
  if (scrollLoaded) return;
  scrollLoaded = true;
  if (typeof window === 'undefined' || !window.localStorage) return;
  try {
    const raw: string | null = window.localStorage.getItem(SCROLL_KEY);
    if (!raw) return;
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return;
    const entries: [string, ScrollState][] = [];
    for (const [k, v] of Object.entries(parsed as Record<string, unknown>)) {
      if (!v || typeof v !== 'object') continue;
      const rec = v as { top?: unknown; bottom?: unknown; win?: unknown; at?: unknown };
      if (typeof rec.top !== 'number' || !Number.isFinite(rec.top) || typeof rec.bottom !== 'boolean') continue;
      const win: number | undefined = typeof rec.win === 'number' && Number.isFinite(rec.win) && rec.win > 8
        ? Math.min(Math.round(rec.win), SCROLL_WIN_MAX)
        : undefined;
      entries.push([k, {
        top: Math.max(0, rec.top),
        bottom: rec.bottom,
        ...(win !== undefined ? { win } : {}),
        at: typeof rec.at === 'number' ? rec.at : 0,
      }]);
    }
    entries.sort((a, b) => (a[1].at ?? 0) - (b[1].at ?? 0));
    for (const [k, s] of entries.slice(-SCROLL_MAX)) scrolls.set(k, s);
  } catch {
    // 忽略损坏的本地缓存
  }
}

export function flushScroll(): void {
  if (typeof window === 'undefined' || !window.localStorage) return;
  if (scrollSaveTimer) {
    window.clearTimeout(scrollSaveTimer);
    scrollSaveTimer = 0;
  }
  try {
    const out: Record<string, ScrollState> = {};
    for (const [k, s] of scrolls.entries()) out[k] = s;
    window.localStorage.setItem(SCROLL_KEY, JSON.stringify(out));
  } catch {
    // 存储配额满或隐私模式时静默退回内存态
  }
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener('pagehide', flushScroll);
}

export const getFeedWin = (key: string): number | undefined => {
  const mem: number | undefined = feedWins.get(key);
  if (mem !== undefined) return mem;
  const s: ScrollState | undefined = getScroll(key);
  return s && !s.bottom && s.win ? s.win : undefined;
};
export const setFeedWin = (key: string, n: number): void => {
  feedWins.set(key, Math.min(Math.max(1, Math.round(n)), SCROLL_WIN_MAX));
};

export const getScroll = (key: string): ScrollState | undefined => {
  ensureScrollLoaded();
  return scrolls.get(key);
};
export const setScroll = (key: string, s: ScrollState, immediate = false): void => {
  ensureScrollLoaded();
  scrolls.delete(key);
  const winRaw: number | undefined = !s.bottom ? (s.win ?? feedWins.get(key)) : undefined;
  const win: number | undefined = winRaw && winRaw > 8 ? Math.min(Math.round(winRaw), SCROLL_WIN_MAX) : undefined;
  scrolls.set(key, {
    top: Math.max(0, Math.round(s.top)),
    bottom: s.bottom,
    ...(win !== undefined ? { win } : {}),
    at: Date.now(),
  });
  while (scrolls.size > SCROLL_MAX) {
    const oldest: string | undefined = scrolls.keys().next().value;
    if (!oldest) break;
    scrolls.delete(oldest);
  }
  if (immediate) {
    flushScroll();
    return;
  }
  if (typeof window !== 'undefined' && !scrollSaveTimer) {
    scrollSaveTimer = window.setTimeout(flushScroll, 180);
  }
};

/** 草稿（T616）：内存里一份，另存进 localStorage，切换对话、刷新页面、关了再开都在；发出去或清空就删。
 *  T1081：放进 composerStore（按话题订阅、合并着写盘），这里转一下，老的调用照旧 */
export { getDraft, setDraft, useDraft, flushDrafts } from './composerStore';

/** 每个话题的每一版结果只发一次 seen；换了新一轮结果后允许再次发送，发失败时清理重试 */
const seenSent = new Map<string, string>();
export const markSeenSent = (key: string, token = ''): boolean => {
  if (seenSent.get(key) === token) return false;
  seenSent.set(key, token);
  return true;
};
export const clearSeenSent = (key: string, token?: string): void => {
  if (token === undefined || seenSent.get(key) === token) seenSent.delete(key);
};

/** 正在生效的已读意图：防止并发快照轮询或侧栏鼠标悬停冻结把未读蓝点冲回来 */
let seenIntents: ReadonlyMap<string, SeenIntent> = new Map();
const seenListeners = createSubscribers();
export const seenIntentsNow = (): ReadonlyMap<string, SeenIntent> => seenIntents;
export const getSeenIntent = (key: string): SeenIntent | undefined => seenIntents.get(key);
export function putSeenIntent(key: string, v: SeenIntent | null, nowMs: number = Date.now()): void {
  const next = new Map<string, SeenIntent>();
  for (const [k, it] of seenIntents.entries()) {
    if (k !== key && nowMs - it.t < SEEN_INTENT_MS) next.set(k, it);
  }
  if (v) next.set(key, v);
  seenIntents = next;
  seenListeners.emit();
}
export function useSeenIntents(): ReadonlyMap<string, SeenIntent> {
  return useSyncExternalStore(
    (cb: () => void) => seenListeners.subscribe(cb),
    () => seenIntents,
  );
}

export interface Pending {
  id: string;
  text: string;
  at: number;
  /** 发出时这个话题已有的最大 seq；之后出现同文的 owner 轮就算回来了 */
  baseSeq: number;
  phase: 'sending' | 'sent' | 'failed';
  error?: string;
  /** v71：按排队模式发出（先画在输入框上方的待执行队列条，不混进当前运行轮气泡） */
  delivery?: 'steer' | 'queue';
  /** v20：带的附件（气泡里列名字）；图片另带本地地址和尺寸（T933：发出就看得到图，不等 Covey 传上来） */
  files?: PendingFile[];
}

export interface PendingFile {
  name: string;
  mime: string;
  src?: string;
  w?: number;
  h?: number;
}

/** 你那一行回来了、Covey 的图还没到时先画的本地图：轮次 key -> 图；Covey 的图一到那一行就用它的（chatTurn） */
export interface LocalImage {
  id: string;
  kind: 'sent';
  src: string;
  w?: number;
  h?: number;
}
const NO_LOCAL: LocalImage[] = [];
const locals = new Map<string, LocalImage[]>();
const localListeners = createSubscribers();
export const localImagesOf = (files: PendingFile[] | undefined): LocalImage[] =>
  (files ?? []).filter((f: PendingFile) => !!f.src).map((f: PendingFile) => ({ id: '', kind: 'sent' as const, src: f.src as string, w: f.w, h: f.h }));
export function keepLocalImages(turnKey: string, imgs: LocalImage[]): void {
  if (!imgs.length || locals.get(turnKey) === imgs) return;
  locals.set(turnKey, imgs);
  if (locals.size > 60) locals.delete(locals.keys().next().value as string);
  localListeners.emit();
}
export function useLocalImages(turnKey: string): LocalImage[] {
  return useSyncExternalStore(
    (cb: () => void) => localListeners.subscribe(cb),
    () => locals.get(turnKey) ?? NO_LOCAL,
  );
}

const EMPTY: Pending[] = [];
const pending = new Map<string, Pending[]>();
const listeners = createSubscribers();
const emit = (): void => listeners.emit();

export function addPending(key: string, p: Pending): void {
  pending.set(key, [...(pending.get(key) ?? EMPTY), p]);
  emit();
}
export function patchPending(key: string, id: string, patch: Partial<Pending>): void {
  const cur: Pending[] = pending.get(key) ?? EMPTY;
  pending.set(
    key,
    cur.map((p: Pending) => (p.id === id ? { ...p, ...patch } : p)),
  );
  emit();
}
export function removePending(key: string, ids: string[]): void {
  const cur: Pending[] = pending.get(key) ?? EMPTY;
  const next: Pending[] = cur.filter((p: Pending) => !ids.includes(p.id));
  if (next.length === cur.length) return;
  pending.set(key, next);
  emit();
}

export function usePending(key: string): Pending[] {
  return useSyncExternalStore(
    (cb: () => void) => listeners.subscribe(cb),
    () => pending.get(key) ?? EMPTY,
  );
}
