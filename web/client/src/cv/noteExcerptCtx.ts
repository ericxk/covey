/**
 * 对话正文摘录上下文：供 Md.tsx（段落/标题）、MdTable.tsx（表格）与 AnswerFoot.tsx（整轮）无闭包耦合地读取，
 * 避免破坏 Md.tsx 的模块级 LRU 渲染缓存。
 */
import React from 'react';

export interface NoteExcerptRequest {
  text: string;
  seq?: number;
  topicKey?: string;
  heading?: string;
  kind: 'selection' | 'paragraph' | 'table';
}

export interface NoteExcerptContextValue {
  onExcerpt: (req: NoteExcerptRequest) => void;
}

export const NoteExcerptCtx = React.createContext<NoteExcerptContextValue | null>(null);

/** 从正文内任意元素向上读取所属轮次的 seq 与 topicKey，并尽量找同段前方的最近标题作为 §锚点名 */
export function extractTurnContextFromElement(el: Element | null): {
  seq?: number;
  topicKey?: string;
  heading?: string;
} {
  if (!el) return {};
  const turnHost: Element | null = el.closest('[data-seq]');
  const rawSeq: string = turnHost?.getAttribute('data-seq') ?? '';
  const seqNum: number = Number(rawSeq);
  const seq: number | undefined = Number.isFinite(seqNum) && seqNum > 0 ? seqNum : undefined;
  const topicKey: string | undefined = turnHost?.getAttribute('data-topic-key') || undefined;

  let heading: string | undefined;
  if (/^H[1-6]$/u.test(el.tagName)) {
    heading = cleanNodeText(el);
  } else {
    const prose: Element | null = el.closest('.prose');
    if (prose) {
      let cur: Element | null = el;
      while (cur && cur.parentElement && cur.parentElement !== prose) {
        cur = cur.parentElement;
      }
      let prev: Element | null = cur?.previousElementSibling ?? null;
      while (prev) {
        if (/^H[1-6]$/u.test(prev.tagName)) {
          heading = cleanNodeText(prev);
          break;
        }
        prev = prev.previousElementSibling;
      }
    }
  }
  return { ...(seq ? { seq } : {}), ...(topicKey ? { topicKey } : {}), ...(heading ? { heading } : {}) };
}

/** 提取元素纯文本，跳过摘录按钮自身（data-note-ui="1"） */
export function cleanNodeText(el: Element): string {
  const clone = el.cloneNode(true) as Element;
  clone.querySelectorAll('[data-note-ui="1"]').forEach((n: Element) => n.remove());
  return (clone.textContent ?? '').replace(/\s+/gu, ' ').trim();
}
