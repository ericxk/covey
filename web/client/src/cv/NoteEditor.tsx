/**
 * 旁栏精读笔记正文编辑器：
 * - 支持 TipTap 3 所见即所得富文本与 </> Markdown 源码双模式无损切换；
 * - 复用 RichStarterKit / CjkMarkdown / CjkMarkdownInput / MarkdownTable / sanitizeTiptapDoc / applyMarkdownPaste
 *   以及富链接转 Markdown（htmlLinksToMarkdown）；
 * - 关闭 TipTap 默认样式注入并加载进层基础样式 editor-base.css；
 * - 点击锚点块（↩ 第 N 轮 · §要点）委托触发原回答定位与 1.2s 高亮。
 */
import React, { useEffect, useLayoutEffect, useRef } from 'react';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import type { JSONContent } from '@tiptap/core';
import type { Transaction } from '@tiptap/pm/state';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { toast } from 'sonner';
import { applyTextPaste, htmlLinksToMarkdown } from './composerText';
import { looksLikeMarkdown, tidyMarkdown } from './markdownCjk';
import { applyMarkdownPaste, revertMarkdownPasteToPlain } from './richPaste';
import { CjkMarkdown, CjkMarkdownInput, MarkdownTable } from './RichText';
import { NOTE_STARTER_OPTIONS, NoteAnchor, NoteArchive, NoteRichStarterKit, NoteSentMark } from './noteExtensions';
import { shouldSyncRichEditor, tidyNoteMarkdown, type NoteAnchorInfo } from './noteModel';
import './editor-base.css';

const SERIALIZE_MS = 180;

export { shouldSyncRichEditor };

export interface NoteEditorProps {
  value: string;
  externalRev: number;
  sourceMode: boolean;
  readOnly?: boolean;
  placeholder?: string;
  onChange: (markdown: string, opts?: { preserveTrailing?: boolean }) => void;
  onBlurFlush?: () => void;
  onJumpAnchor: (anchor: NoteAnchorInfo) => void;
}

export const NoteEditor: React.FC<NoteEditorProps> = ({
  value,
  externalRev,
  sourceMode,
  readOnly = false,
  placeholder = '选中对话文字点「记入笔记」，或直接写下精读要点…',
  onChange,
  onBlurFlush,
  onJumpAnchor,
}) => {
  const lastMd = useRef<string>(value);
  /** 仅追踪最近一次真正同步到或读出于 TipTap 实例的 Markdown，源码模式打字不改它，确保切回富文本必然重灌 */
  const editorSyncedMd = useRef<string>(value);
  const lastExtRev = useRef<number>(externalRev);
  const prevSourceMode = useRef<boolean>(sourceMode);
  const dirtyEdRef = useRef<boolean>(false);
  const edRef = useRef<Editor | null>(null);
  const plainPasteUntil = useRef<number>(0);
  const timer = useRef<number>(0);
  const hint = useRef<string>(placeholder);
  hint.current = placeholder;
  const cb = useRef({ onChange, onBlurFlush, onJumpAnchor, readOnly });
  cb.current = { onChange, onBlurFlush, onJumpAnchor, readOnly };

  const cancelTimer = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
  };

  const serializeNow = (ed: Editor | null): string => {
    cancelTimer();
    dirtyEdRef.current = false;
    if (!ed || ed.isDestroyed) return lastMd.current;
    const raw: string = ed.isEmpty ? '' : tidyNoteMarkdown(tidyMarkdown(ed.getMarkdown()));
    editorSyncedMd.current = raw;
    if (raw !== lastMd.current) {
      lastMd.current = raw;
      cb.current.onChange(raw);
    }
    return raw;
  };

  const editor: Editor | null = useEditor({
    extensions: [
      NoteRichStarterKit.configure(NOTE_STARTER_OPTIONS),
      TaskList,
      TaskItem.configure({ nested: true }),
      CjkMarkdownInput,
      MarkdownTable,
      NoteAnchor,
      NoteSentMark,
      NoteArchive,
      CjkMarkdown.configure({ indentation: { style: 'space', size: 2 } }),
      Placeholder.configure({ placeholder: () => hint.current }),
    ],
    editable: !readOnly,
    content: value,
    contentType: 'markdown',
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    injectCSS: false,
    editorProps: {
      attributes: {
        class: 'nr-rich prose max-w-none',
        'aria-label': '精读笔记正文',
        'aria-multiline': 'true',
        role: 'textbox',
        spellcheck: 'false',
        'data-testid': 'note-rich-editor',
      },
      handleDOMEvents: {
        blur: () => {
          // 仅在富文本确实发生过未落盘编辑时才序列化，单纯点进点出绝不改写原笔记
          if (timer.current || dirtyEdRef.current) {
            serializeNow(edRef.current);
          }
          cb.current.onBlurFlush?.();
          return false;
        },
      },
      handleKeyDown: (_view, e: KeyboardEvent): boolean => {
        if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'v') {
          plainPasteUntil.current = Date.now() + 500;
        }
        return false;
      },
      handlePaste: (view, e: ClipboardEvent): boolean => {
        if (cb.current.readOnly) return false;
        const shiftPaste: boolean =
          Boolean((view as unknown as { input?: { shiftKey?: boolean } }).input?.shiftKey)
          || Date.now() <= plainPasteUntil.current;
        plainPasteUntil.current = 0;
        if (shiftPaste) return false;

        const html: string = e.clipboardData?.getData('text/html') ?? '';
        const plain: string = e.clipboardData?.getData('text/plain') ?? '';
        const ed: Editor | null = edRef.current;
        if (!ed || ed.isDestroyed || !ed.markdown || ed.isActive('codeBlock')) return false;

        // 1. 优先复用飞书/网页富链接转 Markdown（[标题](url)）
        const linkedMd: string | null = html ? htmlLinksToMarkdown(html, plain) : null;
        if (linkedMd) {
          try {
            const parsed: JSONContent = ed.markdown.parse(linkedMd);
            const snap = applyMarkdownPaste(ed, parsed, plain || linkedMd);
            if (snap) {
              e.preventDefault();
              toast.message('已转换富链接为 Markdown', {
                duration: 3800,
                action: {
                  label: '改为纯文本',
                  onClick: () => {
                    const curEd: Editor | null = edRef.current;
                    if (!curEd || curEd.isDestroyed) return;
                    revertMarkdownPasteToPlain(curEd, snap);
                  },
                },
              });
              return true;
            }
          } catch {
            return false;
          }
        }

        // 2. 纯文本像 Markdown 时复用非空粘贴 Schema 清洗与回退
        if (html || !plain || !looksLikeMarkdown(plain)) return false;
        let parsed: JSONContent;
        try {
          parsed = ed.markdown.parse(plain);
        } catch {
          return false;
        }
        const pasteSnap = applyMarkdownPaste(ed, parsed, plain);
        if (!pasteSnap) return false;
        e.preventDefault();
        toast.message('已按 Markdown 格式粘贴', {
          duration: 4200,
          action: {
            label: '改为纯文本',
            onClick: () => {
              const curEd: Editor | null = edRef.current;
              if (!curEd || curEd.isDestroyed) return;
              if (revertMarkdownPasteToPlain(curEd, pasteSnap) === 'edited') {
                toast.message('内容已继续编辑，可用撤销键退回');
              }
            },
          },
        });
        return true;
      },
    },
    // 切换可编辑、只聚焦（文末是引用块或列表时 StarterKit 会追加一个空段落）也会发 update，这些不是用户改的，不整篇序列化
    onUpdate: ({ transaction }: { transaction: Transaction }) => {
      if (cb.current.readOnly || !transaction.docChanged) return;
      dirtyEdRef.current = true;
      if (!timer.current) {
        timer.current = window.setTimeout(() => serializeNow(edRef.current), SERIALIZE_MS);
      }
    },
  });

  edRef.current = editor;

  useEffect(() => {
    if (editor && !editor.isDestroyed) {
      editor.setEditable(!readOnly);
    }
  }, [editor, readOnly]);

  useEffect(() => () => {
    if (timer.current || dirtyEdRef.current) serializeNow(edRef.current);
  }, []);

  // 切换为源码模式前先把编辑器里还没到防抖节拍的修改序列化出来；切回富文本时在下方 useLayoutEffect 重灌 TipTap
  useLayoutEffect(() => {
    const wasSource: boolean = prevSourceMode.current;
    prevSourceMode.current = sourceMode;
    if (sourceMode) {
      if (!wasSource && (timer.current || dirtyEdRef.current)) {
        serializeNow(edRef.current);
      }
      return;
    }
    if (!editor || editor.isDestroyed) return;
    const needSync: boolean = shouldSyncRichEditor({
      value,
      externalRev,
      editorSyncedMd: editorSyncedMd.current,
      lastExtRev: lastExtRev.current,
      returningFromSource: wasSource,
    });
    if (!needSync) return;
    cancelTimer();
    dirtyEdRef.current = false;
    lastExtRev.current = externalRev;
    lastMd.current = value;
    editorSyncedMd.current = value;
    if (value) {
      editor.commands.setContent(value, { contentType: 'markdown', emitUpdate: false });
    } else {
      editor.commands.clearContent(false);
    }
  }, [editor, value, externalRev, sourceMode]);

  const handleContainerClick = (e: React.MouseEvent<HTMLDivElement>): void => {
    const target = e.target as Element | null;
    const anchorHost: Element | null | undefined = target?.closest('[data-note-anchor-seq]');
    if (anchorHost) {
      e.preventDefault();
      e.stopPropagation();
      const seq: number = Number(anchorHost.getAttribute('data-note-anchor-seq') ?? 0);
      if (seq > 0) {
        cb.current.onJumpAnchor({
          seq,
          topicKey: anchorHost.getAttribute('data-note-anchor-topic') || undefined,
          label: anchorHost.getAttribute('data-note-anchor-label') || `第 ${seq} 轮`,
          snippet: anchorHost.getAttribute('data-note-anchor-snippet') || '',
        });
      }
    }
  };

  const handleSourcePaste = (e: React.ClipboardEvent<HTMLTextAreaElement>): void => {
    if (readOnly) return;
    const html: string = e.clipboardData?.getData('text/html') ?? '';
    const plain: string = e.clipboardData?.getData('text/plain') ?? '';
    if (!html) return;
    const linkedMd: string | null = htmlLinksToMarkdown(html, plain);
    if (!linkedMd) return;
    const ta = e.currentTarget;
    e.preventDefault();
    const edit = applyTextPaste(ta.value, ta.selectionStart ?? ta.value.length, ta.selectionEnd ?? ta.value.length, linkedMd);
    lastMd.current = edit.value;
    onChange(edit.value, { preserveTrailing: true });
    window.requestAnimationFrame(() => {
      ta.setSelectionRange(edit.start, edit.end);
    });
  };

  if (sourceMode) {
    return (
      <div className="nr-src-wrap" data-sheet-no-drag="1">
        <textarea
          className="nr-src"
          data-testid="note-source-editor"
          aria-label="精读笔记 Markdown 源码"
          value={value}
          readOnly={readOnly}
          placeholder={placeholder}
          spellCheck={false}
          onPaste={handleSourcePaste}
          onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => {
            lastMd.current = e.target.value;
            onChange(e.target.value, { preserveTrailing: true });
          }}
          onBlur={() => onBlurFlush?.()}
        />
      </div>
    );
  }

  return (
    <div
      className="nr-rich-wrap"
      data-sheet-no-drag="1"
      onClick={handleContainerClick}
    >
      <EditorContent editor={editor} />
    </div>
  );
};
