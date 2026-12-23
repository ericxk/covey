/**
 * 按话题隔离的内存草稿仓（不写 localStorage）：
 * - 切话题再切回时保留各话题未发完的草稿；
 * - 发送返回时仅在草稿内容未变化时清空，保护发送途中新打的字；
 * - 停并重改跨话题完成时只写回原话题草稿，绝不串填当前话题输入框。
 */
import * as React from 'react';
import {
  composeMessageWithAttachments,
  topicAttachmentStore,
  type TopicAttachmentStore,
} from './composerAttachments';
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

  /**
   * 仅当原话题草稿（忽略首尾空白）与刚重试成功发送的正文一致时清空；
   * 若用户已改为别的新内容则保留。
   */
  clearIfMatchesText(topicId: string, sentText: string): boolean {
    if (!topicId) return false;
    const cleanSent = sentText.trim();
    if (!cleanSent) return false;
    if (this.get(topicId).trim() !== cleanSent) return false;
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

/**
 * 失败回执条重试发话（kind === 'say'）成功后的统一草稿清理入口：
 * - 输入框草稿（或含引用标签拼装后的正文）与刚重试成功的那条一致时自动清空；
 * - 若用户已修改为新内容或调整了引用则完整保留，绝不误清。
 */
export function clearDraftAfterRetriedOp(
  retried: {
    readonly kind: string;
    readonly topicId: string;
    readonly payload?: Readonly<Record<string, unknown>>;
  },
  drafts: TopicDraftStore = topicDraftStore,
  attachments: TopicAttachmentStore = topicAttachmentStore,
): boolean {
  if (retried.kind !== 'say' || !retried.topicId) return false;
  const sentText = typeof retried.payload?.text === 'string' ? retried.payload.text.trim() : '';
  if (!sentText) return false;

  const currentAtts = attachments.get(retried.topicId);
  if (currentAtts.length === 0) {
    return drafts.clearIfMatchesText(retried.topicId, sentText);
  }

  const composed = composeMessageWithAttachments(drafts.get(retried.topicId), currentAtts);
  if (!composed.ok || composed.text.trim() !== sentText) {
    return false;
  }
  drafts.set(retried.topicId, '');
  attachments.removeByIds(
    retried.topicId,
    currentAtts.map((item) => item.id),
  );
  return true;
}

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
