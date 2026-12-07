/**
 * 富文本编辑器 Markdown 粘贴与「改为纯文本」撤销分组隔离核心：
 * - 粘贴前通过 closeHistory 切断与 500ms 内刚键入内容的撤销分组；
 * - 点击「改为纯文本」时 undo 只撤回本次粘贴、不连带删掉粘贴前刚打的字，且回填纯文本前再次切断分组保证后续撤销同样隔离。
 */
import type { JSONContent } from '@tiptap/core';
import { closeHistory } from '@tiptap/pm/history';
import type { Node as PmNode } from '@tiptap/pm/model';
import type { Transaction } from '@tiptap/pm/state';

export interface PasteEditorLike {
  readonly isEmpty: boolean;
  readonly state: { readonly doc: PmNode; readonly tr: Transaction };
  readonly view: { dispatch: (tr: Transaction) => void };
  readonly commands: {
    setContent: (content: JSONContent) => unknown;
    insertContent: (content: JSONContent | JSONContent[]) => unknown;
    focus: (position?: 'end') => unknown;
    undo: () => unknown;
  };
}

export interface MarkdownPasteSnapshot {
  wasEmptyBefore: boolean;
  pastedDoc: PmNode;
  plain: string;
}

/** 按 Markdown 解析结果粘贴进编辑器；非空编辑器先切断历史撤销分组，确保单步撤销与「改为纯文本」不吞掉粘贴前刚打的字 */
export function applyMarkdownPaste(
  ed: PasteEditorLike,
  parsed: JSONContent,
  plain: string,
): MarkdownPasteSnapshot | null {
  const blocks: JSONContent[] = Array.isArray(parsed.content) ? parsed.content : [];
  if (!blocks.length) return null;
  const wasEmptyBefore: boolean = ed.isEmpty;
  if (wasEmptyBefore) {
    ed.commands.setContent(parsed);
    ed.commands.focus('end');
  } else {
    ed.view.dispatch(closeHistory(ed.state.tr));
    if (blocks.length === 1 && blocks[0]?.type === 'paragraph' && Array.isArray(blocks[0].content)) {
      ed.commands.insertContent(blocks[0].content);
    } else {
      ed.commands.insertContent(blocks);
    }
  }
  return { wasEmptyBefore, pastedDoc: ed.state.doc, plain };
}

/** 将刚刚按 Markdown 粘贴的那一步还原为纯文本；若用户已继续编辑则不动文档并返回 'edited' */
export function revertMarkdownPasteToPlain(
  ed: PasteEditorLike,
  snap: MarkdownPasteSnapshot,
): 'reverted' | 'edited' {
  if (ed.state.doc !== snap.pastedDoc) return 'edited';
  const plainParas: JSONContent[] = snap.plain.replace(/\r\n?/gu, '\n').split('\n').map((line: string) => ({
    type: 'paragraph',
    ...(line ? { content: [{ type: 'text', text: line }] } : {}),
  }));
  if (snap.wasEmptyBefore) {
    ed.commands.setContent({ type: 'doc', content: plainParas });
    ed.commands.focus('end');
  } else {
    ed.commands.undo();
    ed.view.dispatch(closeHistory(ed.state.tr));
    if (plainParas.length === 1 && plainParas[0].content) {
      ed.commands.insertContent(plainParas[0].content);
    } else {
      ed.commands.insertContent(plainParas);
    }
  }
  return 'reverted';
}
