/**
 * 按话题隔离的内存草稿仓（不写 localStorage）：
 * - 切话题再切回时保留各话题未发完的草稿；
 * - 发送返回时仅在草稿内容未变化时清空，保护发送途中新打的字；
 * - 停并重改跨话题完成时只写回原话题草稿，绝不串填当前话题输入框。
 */
import * as React from 'react';
import { mergeRecalledText } from './composerLogic';

export class TopicDraftStore {
  private readonly drafts = new Map<string, string>();
  private readonly listeners = new Map<string, Set<() => void>>();

  get(topicId: string): string {
    if (!topicId) return '';
    return this.drafts.get(topicId) ?? '';
  }

  set(topicId: string, nextText: string): void {
    if (!topicId) return;
    const prev = this.drafts.get(topicId) ?? '';
    if (prev === nextText) return;
    if (nextText) {
      this.drafts.set(topicId, nextText);
    } else {
      this.drafts.delete(topicId);
    }
    this.emit(topicId);
  }

  /** 仅当原话题草稿仍与发出瞬间完全一致时清空，避免误清发送途中新打的字。 */
  clearIfUnchanged(topicId: string, sentSnapshot: string): boolean {
    if (!topicId) return false;
    if (this.get(topicId) !== sentSnapshot) return false;
    this.set(topicId, '');
    return true;
  }

  /** 将停止后的原话写回原话题草稿（原话题已有草稿时置前保留）。 */
  restoreRecalled(topicId: string, recalledText: string): string {
    if (!topicId) return '';
    const merged = mergeRecalledText(this.get(topicId), recalledText);
    this.set(topicId, merged);
    return merged;
  }

  subscribe(topicId: string, cb: () => void): () => void {
    if (!topicId) return () => undefined;
    let set = this.listeners.get(topicId);
    if (!set) {
      set = new Set();
      this.listeners.set(topicId, set);
    }
    set.add(cb);
    return () => {
      const bucket = this.listeners.get(topicId);
      if (!bucket) return;
      bucket.delete(cb);
      if (bucket.size === 0) {
        this.listeners.delete(topicId);
      }
    };
  }

  private emit(topicId: string): void {
    const bucket = this.listeners.get(topicId);
    if (!bucket) return;
    for (const cb of bucket) {
      cb();
    }
  }
}

export const topicDraftStore = new TopicDraftStore();

export function useTopicDraft(topicId: string): readonly [string, (next: string) => void] {
  const subscribe = React.useCallback(
    (cb: () => void) => topicDraftStore.subscribe(topicId, cb),
    [topicId],
  );
  const getSnapshot = React.useCallback(() => topicDraftStore.get(topicId), [topicId]);
  const value = React.useSyncExternalStore(subscribe, getSnapshot);
  const setValue = React.useCallback(
    (next: string) => {
      topicDraftStore.set(topicId, next);
    },
    [topicId],
  );
  return [value, setValue] as const;
}
