/**
 * 外部模块级 LRU 文档缓存（对抗 KeepAlivePool dynamicKeep.max = 6 淘汰）：
 * - 笔记精读正文与评论（上限 12 篇），切签被卸载后再切回零重复拉取；
 * - 按站点与登录身份前缀隔离，换文档 token 或退出登录时互不串台；
 * - 记录精读正文滚动位置，评论叠层或切签返回后保持原读处。
 */
import { useSyncExternalStore } from 'react';
import type { NoteDocComments, NoteDocView, NoteScope } from '@shared/api.interface';
import { Lru } from '@client/src/lib/lru';

export const NOTE_DOC_LRU_MAX = 12;

export interface CachedNoteDoc {
  scope: NoteScope;
  targetKey: string;
  docToken: string;
  view?: NoteDocView;
  comments?: NoteDocComments;
  viewFetchedAt?: number;
  commentsFetchedAt?: number;
  /** 追加摘录或编辑后标记精读缓存需按需刷新（保留旧正文先秒出，点刷新或切回时可重拉） */
  viewStale?: boolean;
  scrollTop?: number;
}

const noteDocLru = new Lru<string, CachedNoteDoc>(NOTE_DOC_LRU_MAX);
const listeners = new Set<() => void>();
let scopePrefix = 'default';

function emit(): void {
  listeners.forEach((fn: () => void) => fn());
}

export function noteDocCacheKey(scope: NoteScope, targetKey: string, docToken: string): string {
  return `${scopePrefix}:${scope}:${targetKey}:${docToken}`;
}

export function setNoteDocCacheScope(prefix: string): void {
  const clean: string = prefix || 'default';
  if (scopePrefix === clean) return;
  scopePrefix = clean;
  noteDocLru.clear();
  emit();
}

export function clearNoteDocCache(): void {
  if (noteDocLru.size === 0) return;
  noteDocLru.clear();
  emit();
}

export function getCachedNoteDoc(scope: NoteScope, targetKey: string, docToken: string): CachedNoteDoc | undefined {
  if (!targetKey || !docToken) return undefined;
  return noteDocLru.get(noteDocCacheKey(scope, targetKey, docToken));
}

export function setCachedNoteDocView(
  scope: NoteScope,
  targetKey: string,
  docToken: string,
  view: NoteDocView,
): CachedNoteDoc {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  const next: CachedNoteDoc = {
    ...(prev ?? { scope, targetKey, docToken }),
    view,
    viewFetchedAt: Date.now(),
    viewStale: false,
  };
  noteDocLru.set(k, next);
  emit();
  return next;
}

export function setCachedNoteDocComments(
  scope: NoteScope,
  targetKey: string,
  docToken: string,
  comments: NoteDocComments,
): CachedNoteDoc {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  const next: CachedNoteDoc = {
    ...(prev ?? { scope, targetKey, docToken }),
    comments,
    commentsFetchedAt: Date.now(),
  };
  noteDocLru.set(k, next);
  emit();
  return next;
}

export function markNoteDocViewStale(scope: NoteScope, targetKey: string, docToken: string): void {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  if (!prev || prev.viewStale) return;
  noteDocLru.set(k, { ...prev, viewStale: true });
  emit();
}

export function setCachedNoteDocScroll(scope: NoteScope, targetKey: string, docToken: string, scrollTop: number): void {
  const k: string = noteDocCacheKey(scope, targetKey, docToken);
  const prev: CachedNoteDoc | undefined = noteDocLru.get(k);
  if (!prev) return;
  // 滚动位置高频更新不触发全局订阅重渲染，直接原地更新
  prev.scrollTop = Math.max(0, Math.round(scrollTop));
}

export function getNoteDocCacheSize(): number {
  return noteDocLru.size;
}

export function useCachedNoteDoc(
  scope: NoteScope,
  targetKey: string,
  docToken: string | undefined,
): CachedNoteDoc | undefined {
  return useSyncExternalStore(
    (cb: () => void) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => (targetKey && docToken ? noteDocLru.get(noteDocCacheKey(scope, targetKey, docToken)) : undefined),
    () => undefined,
  );
}
