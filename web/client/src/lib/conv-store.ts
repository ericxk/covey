import { useSyncExternalStore } from 'react';

/** 每个对话在页面里的小状态：滚动位置、草稿、刚发出还没回来的话。切换对话不丢；草稿另存进 localStorage。 */

export interface ScrollState {
  top: number;
  bottom: boolean;
}
const scrolls = new Map<string, ScrollState>();
export const getScroll = (key: string): ScrollState | undefined => scrolls.get(key);
export const setScroll = (key: string, s: ScrollState): void => {
  scrolls.set(key, s);
};

/** 草稿（T616）：内存里一份，另存进 localStorage，切换对话、刷新页面、关了再开都在；发出去或清空就删。
 *  T1081：放进 composerStore（按话题订阅、合并着写盘），这里转一下，老的调用照旧 */
export { getDraft, setDraft, useDraft, flushDrafts } from './composerStore';

/** 每个会话只发一次 seen */
const seenSent = new Set<string>();
export const markSeenSent = (key: string): boolean => {
  if (seenSent.has(key)) return false;
  seenSent.add(key);
  return true;
};

export interface Pending {
  id: string;
  text: string;
  at: number;
  /** 发出时这个话题已有的最大 seq；之后出现同文的 owner 轮就算回来了 */
  baseSeq: number;
  phase: 'sending' | 'sent' | 'failed';
  error?: string;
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
const localListeners = new Set<() => void>();
export const localImagesOf = (files: PendingFile[] | undefined): LocalImage[] =>
  (files ?? []).filter((f: PendingFile) => !!f.src).map((f: PendingFile) => ({ id: '', kind: 'sent' as const, src: f.src as string, w: f.w, h: f.h }));
export function keepLocalImages(turnKey: string, imgs: LocalImage[]): void {
  if (!imgs.length || locals.get(turnKey) === imgs) return;
  locals.set(turnKey, imgs);
  if (locals.size > 60) locals.delete(locals.keys().next().value as string);
  localListeners.forEach((l: () => void) => l());
}
export function useLocalImages(turnKey: string): LocalImage[] {
  return useSyncExternalStore(
    (cb: () => void) => {
      localListeners.add(cb);
      return () => localListeners.delete(cb);
    },
    () => locals.get(turnKey) ?? NO_LOCAL,
  );
}

const EMPTY: Pending[] = [];
const pending = new Map<string, Pending[]>();
const listeners = new Set<() => void>();
const emit = (): void => listeners.forEach((l: () => void) => l());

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
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => pending.get(key) ?? EMPTY,
  );
}
