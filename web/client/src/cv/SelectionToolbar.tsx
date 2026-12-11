/**
 * 通用划词轻工具条（话题页与大厅/负责人对话共用）：
 * - 在话题页（mode === 'topic'）与大厅房间页（room）均可触发；
 * - 提供「追问这段」「记入笔记」「复制」三项克制动作（按只读/场景动态隐藏不可用项）；
 * - 坐标自动夹紧在视口安全范围内，避免桌面窄分屏与手机 390px 被裁切。
 */
import React from 'react';
import { BookmarkPlus, Copy, MessageSquarePlus } from 'lucide-react';
import { cleanNodeText, extractSelectionText, extractTurnContextFromElement } from './noteExcerptCtx';
import { clampSelectionCoords } from './noteModel';

export { clampSelectionCoords, extractSelectionText };

export interface SelectionPopoverState {
  x: number;
  y: number;
  text: string;
  seq?: number;
  origSeq?: number;
  topicKey?: string;
  roomKey?: string;
  heading?: string;
}

/** 从当前浏览器 Selection 解析单条消息内的有效选区；跨消息或在笔记/输入框内返回 null */
export function resolveFeedSelection(
  sel: Selection | null,
  feedRoot: Element | null,
  viewport: { width: number; height: number },
): SelectionPopoverState | null {
  if (!sel || sel.isCollapsed || !sel.rangeCount) return null;
  const text: string = extractSelectionText(sel);
  if (!text) return null;

  const anchorNode: Node | null = sel.anchorNode;
  const focusNode: Node | null = sel.focusNode;
  if (!anchorNode || !focusNode) return null;

  const toEl = (n: Node): Element | null => (n.nodeType === 1 ? (n as Element) : n.parentElement);
  const anchorEl: Element | null = toEl(anchorNode);
  const focusEl: Element | null = toEl(focusNode);
  if (!anchorEl || !focusEl) return null;
  if (feedRoot && (!feedRoot.contains(anchorEl) || !feedRoot.contains(focusEl))) return null;
  if (anchorEl.closest('[data-note-ui="1"], input, textarea, [contenteditable="true"]')) return null;

  const host: Element | null = anchorEl.closest('[data-room-key], [data-seq], [data-canvas-host]');
  if (!host || !host.contains(focusEl)) return null;

  const rect: DOMRect = sel.getRangeAt(0).getBoundingClientRect();
  if (rect.width <= 0 && rect.height <= 0) return null;

  const coords = clampSelectionCoords(rect, { ...viewport, top: feedRoot?.getBoundingClientRect().top ?? 0 });
  const ctx = extractTurnContextFromElement(anchorEl);
  const roomKey: string | undefined = host.getAttribute('data-room-key') || undefined;
  const blockEl: Element | null = anchorEl.closest('p, h1, h2, h3, h4, li, blockquote, td, th');
  const heading: string | undefined = ctx.heading || (blockEl && /^H[1-6]$/u.test(blockEl.tagName) ? cleanNodeText(blockEl) : undefined);

  return {
    x: coords.x,
    y: coords.y,
    text,
    ...(ctx.seq ? { seq: ctx.seq } : {}),
    ...(ctx.origSeq ? { origSeq: ctx.origSeq } : {}),
    ...(ctx.topicKey ? { topicKey: ctx.topicKey } : {}),
    ...(roomKey ? { roomKey } : {}),
    ...(heading ? { heading } : {}),
  };
}

export interface SelectionToolbarProps {
  selection: SelectionPopoverState;
  onAsk?: () => void;
  onNote?: () => void;
  onCopy: () => void;
}

export const SelectionToolbar: React.FC<SelectionToolbarProps> = ({ selection, onAsk, onNote, onCopy }) => (
  <div
    className="sel-bar"
    role="toolbar"
    aria-label="划词操作"
    data-testid="selection-toolbar"
    data-note-ui="1"
    style={{ left: selection.x, top: selection.y }}
    onMouseDown={(e: React.MouseEvent) => e.preventDefault()}
  >
    {onAsk ? (
      <button
        type="button"
        className="sel-bar-btn"
        data-testid="sel-ask-btn"
        onClick={onAsk}
      >
        <MessageSquarePlus strokeWidth={1.6} aria-hidden="true" />
        <span>追问这段</span>
      </button>
    ) : null}
    {onNote ? (
      <button
        type="button"
        className="sel-bar-btn"
        data-testid="sel-note-btn"
        onClick={onNote}
      >
        <BookmarkPlus strokeWidth={1.6} aria-hidden="true" />
        <span>记入笔记</span>
      </button>
    ) : null}
    <button
      type="button"
      className="sel-bar-btn"
      data-testid="sel-copy-btn"
      onClick={onCopy}
    >
      <Copy strokeWidth={1.6} aria-hidden="true" />
      <span>复制</span>
    </button>
  </div>
);
