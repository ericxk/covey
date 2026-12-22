/**
 * Covey 2.0 聊天框附件与引用预览仓（按话题隔离内存态，不写 localStorage）：
 * - 统一承载本地文件/图片上传项（遵循 9 个上限与 20 MiB 体积限制，调用真实 /api/v1/uploads，绝不伪造上传成功）
 *   与来自 # 面板的真实产物/提交/文件引用标签；
 * - 支持单点移除与切换话题隔离；图片移除或清理时主动释放 ObjectURL；
 * - 发送前统一拼装可随 Step-1 say 送达的引用正文，存在未上传或上传失败的本地文件时拦截静默丢失。
 */
import * as React from 'react';
import { countTrimmedChars, SAY_TEXT_MAX_CHARS } from '@v2/shared';

export const MAX_ATTACHMENTS = 9 as const;
export const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;

export type FileAttachmentStatus = 'uploading' | 'uploaded' | 'unsupported' | 'failed';

export interface FileAttachmentItem {
  readonly id: string;
  readonly kind: 'file';
  readonly name: string;
  readonly mime: string;
  readonly size: number;
  readonly isImage: boolean;
  readonly previewUrl?: string;
  readonly status: FileAttachmentStatus;
  readonly blobId?: string;
  readonly error?: string;
}

export type ReferenceAttachmentKind = 'artifact' | 'commit' | 'file' | 'repo';

export interface ReferenceAttachmentItem {
  readonly id: string;
  readonly kind: 'ref';
  readonly refKind: ReferenceAttachmentKind;
  readonly key: string;
  readonly label: string;
  readonly detail: string;
  readonly textToken: string;
}

export type ComposerAttachment = FileAttachmentItem | ReferenceAttachmentItem;

export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb >= 100 ? Math.round(kb) : Math.round(kb * 10) / 10} KB`;
  const mb = kb / 1024;
  return `${mb >= 100 ? Math.round(mb) : Math.round(mb * 10) / 10} MB`;
}

export function validatePendingFile(
  file: { name: string; size: number },
  currentCount: number,
): string | null {
  if (currentCount >= MAX_ATTACHMENTS) {
    return `一条消息最多附带 ${MAX_ATTACHMENTS} 项附件或引用`;
  }
  if (file.size <= 0) {
    return `文件「${file.name || '未命名'}」内容为空，未添加`;
  }
  if (file.size > MAX_ATTACHMENT_BYTES) {
    return `文件「${file.name || '未命名'}」超过 20 MB 上限`;
  }
  return null;
}

export type ComposeAttachmentResult =
  | { readonly ok: true; readonly text: string }
  | { readonly ok: false; readonly reason: string };

/**
 * 拼装随 Step-1 `say` 发出的最终文本：
 * - 后端 `say` 暂不支持附件字段，任何本地文件（上传中、失败、未开放上传、甚至存储已收下）均明确阻断，
 *   绝不在正文拼一串 blob 编号后假称已送达并清掉文件；
 * - 来自 `#` 面板的真实引用标签整理成清晰引用行，随用户输入一起经 `say` 送出并校验 20,000 字上限。
 */
export function composeMessageWithAttachments(
  rawText: string,
  attachments: readonly ComposerAttachment[],
): ComposeAttachmentResult {
  const cleanText = rawText.trim();
  const uploading = attachments.filter((a) => a.kind === 'file' && a.status === 'uploading');
  if (uploading.length > 0) {
    return { ok: false, reason: '附件仍在上传中，请稍候或先移除后再发送' };
  }
  const files = attachments.filter((a) => a.kind === 'file');
  if (files.length > 0) {
    const hasFailed = files.some((a) => a.status === 'failed');
    const hasUnsupported = files.some((a) => a.status === 'unsupported');
    if (hasUnsupported) {
      return {
        ok: false,
        reason: '直连服务暂未开放文件上传，无法随本条消息发出；请先移除本地文件，或前往旧页面带附件发送',
      };
    }
    if (hasFailed) {
      return {
        ok: false,
        reason: '存在上传失败的附件，请重试或移除后再发送',
      };
    }
    return {
      ok: false,
      reason: '当前直连发话接口暂不支持携带本地文件附件，请先移除本地文件再发话，或前往旧页面带附件发送',
    };
  }

  const refLines: string[] = [];
  for (const item of attachments) {
    if (item.kind === 'ref') {
      refLines.push(item.textToken);
    }
  }

  const combined =
    cleanText && refLines.length > 0
      ? `${cleanText}\n\n${refLines.join('\n')}`
      : cleanText || refLines.join('\n');

  if (!combined.trim()) {
    return { ok: false, reason: '消息内容不能为空' };
  }
  const charCount = countTrimmedChars(combined);
  if (charCount > SAY_TEXT_MAX_CHARS) {
    return {
      ok: false,
      reason: `含引用后的消息正文不能超过 ${SAY_TEXT_MAX_CHARS} 字（当前 ${charCount} 字）`,
    };
  }
  return { ok: true, text: combined };
}

const EMPTY_ATTACHMENTS: readonly ComposerAttachment[] = Object.freeze([]);

function revokePreviewIfNeeded(item: ComposerAttachment): void {
  if (
    item.kind === 'file' &&
    item.previewUrl &&
    item.previewUrl.startsWith('blob:') &&
    typeof URL !== 'undefined' &&
    typeof URL.revokeObjectURL === 'function'
  ) {
    URL.revokeObjectURL(item.previewUrl);
  }
}

export class TopicAttachmentStore {
  private readonly itemsByTopic = new Map<string, readonly ComposerAttachment[]>();
  private readonly listeners = new Map<string, Set<() => void>>();

  get(topicId: string): readonly ComposerAttachment[] {
    if (!topicId) return EMPTY_ATTACHMENTS;
    return this.itemsByTopic.get(topicId) ?? EMPTY_ATTACHMENTS;
  }

  add(topicId: string, item: ComposerAttachment): boolean {
    if (!topicId) return false;
    const prev = this.get(topicId);
    if (prev.length >= MAX_ATTACHMENTS) return false;
    if (item.kind === 'ref' && prev.some((cur) => cur.kind === 'ref' && cur.key === item.key)) {
      return false;
    }
    this.itemsByTopic.set(topicId, Object.freeze([...prev, item]));
    this.emit(topicId);
    return true;
  }

  updateFile(
    topicId: string,
    id: string,
    patch: Partial<Pick<FileAttachmentItem, 'status' | 'blobId' | 'error'>>,
  ): void {
    if (!topicId) return;
    const prev = this.get(topicId);
    const idx = prev.findIndex((item) => item.id === id && item.kind === 'file');
    if (idx < 0) return;
    const cur = prev[idx] as FileAttachmentItem;
    const nextList = prev.slice();
    nextList[idx] = { ...cur, ...patch };
    this.itemsByTopic.set(topicId, Object.freeze(nextList));
    this.emit(topicId);
  }

  remove(topicId: string, id: string): void {
    if (!topicId) return;
    const prev = this.get(topicId);
    const target = prev.find((item) => item.id === id);
    if (!target) return;
    revokePreviewIfNeeded(target);
    const next = prev.filter((item) => item.id !== id);
    if (next.length === 0) {
      this.itemsByTopic.delete(topicId);
    } else {
      this.itemsByTopic.set(topicId, Object.freeze(next));
    }
    this.emit(topicId);
  }

  clear(topicId: string): void {
    if (!topicId) return;
    const prev = this.get(topicId);
    if (prev.length === 0) return;
    for (const item of prev) revokePreviewIfNeeded(item);
    this.itemsByTopic.delete(topicId);
    this.emit(topicId);
  }

  removeByIds(topicId: string, ids: readonly string[]): boolean {
    if (!topicId || ids.length === 0) return false;
    const prev = this.get(topicId);
    if (prev.length === 0) return false;
    const idSet = new Set(ids);
    let removed = false;
    const next: ComposerAttachment[] = [];
    for (const item of prev) {
      if (idSet.has(item.id)) {
        revokePreviewIfNeeded(item);
        removed = true;
      } else {
        next.push(item);
      }
    }
    if (!removed) return false;
    if (next.length === 0) {
      this.itemsByTopic.delete(topicId);
    } else {
      this.itemsByTopic.set(topicId, Object.freeze(next));
    }
    this.emit(topicId);
    return true;
  }

  clearIfIdsMatch(topicId: string, sentIds: readonly string[]): boolean {
    if (!topicId) return false;
    const cur = this.get(topicId);
    if (cur.length !== sentIds.length) return false;
    for (let i = 0; i < cur.length; i += 1) {
      if (cur[i].id !== sentIds[i]) return false;
    }
    this.clear(topicId);
    return true;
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
      if (bucket.size === 0) this.listeners.delete(topicId);
    };
  }

  private emit(topicId: string): void {
    const bucket = this.listeners.get(topicId);
    if (!bucket) return;
    for (const cb of bucket) cb();
  }
}

export const topicAttachmentStore = new TopicAttachmentStore();

export function useTopicAttachments(topicId: string): readonly ComposerAttachment[] {
  const subscribe = React.useCallback(
    (cb: () => void) => topicAttachmentStore.subscribe(topicId, cb),
    [topicId],
  );
  const getSnapshot = React.useCallback(() => topicAttachmentStore.get(topicId), [topicId]);
  return React.useSyncExternalStore(subscribe, getSnapshot);
}
