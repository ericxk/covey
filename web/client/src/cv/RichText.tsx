import React, { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef } from 'react';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import type { SayDelivery } from '@shared/api.interface';
import { enterAction } from './composerText';
import { mentionAt, OBJ, type MentionTrigger } from './room';
import { Mention } from './MentionNode';
import type { MentionAttrs } from './mention';
import { isMentionListInteracting } from './mentionEnv';
import './editor-base.css';

/** 空段落在 Markdown 里是一串空行：代码块外连着的空行并成一个，结尾的空行去掉，同时清理编辑器给词中下划线多加的转义（发出去、存草稿都用这份） */
export function tidyMarkdown(md: string): string {
  const out: string[] = [];
  let fence = false;
  let blank = 0;
  for (const raw of md.split('\n')) {
    if (/^\s*(```|~~~)/u.test(raw)) fence = !fence;
    const line: string = fence
      ? raw
      : raw.split(/(`[^`]*`)/u).map((part: string) => (part.startsWith('`') ? part : part.replace(/(?<=[\p{L}\p{N}])\\_(?=[\p{L}\p{N}])/gu, '_'))).join('');
    if (!fence && !line.trim()) {
      blank += 1;
      if (blank > 1) continue;
    } else blank = 0;
    out.push(line);
  }
  return out.join('\n').replace(/\s+$/u, '');
}

/** 输入框的编辑区要给外面的：聚焦、拿到会滚动的那层（量高度用） */
export interface EditHandle {
  focus: () => void;
  box: () => HTMLElement | null;
  /** 在末尾插几个字（和打字一样触发 onChange） */
  insert: (s: string) => void;
  /** 插一枚 @ 胶囊：给了 range（正在打的“@查询词”）就换掉它，没给就插在光标处（没点过输入框时在末尾） */
  mention: (attrs: MentionAttrs, range?: Trigger) => void;
  /** 马上把编辑器里的字转成 Markdown 交出去（发送前要最新的一份）；返回这份 */
  flush?: () => string;
  /** 同步清空编辑器内容并取消待执行的节流序列化（发送后走显式命令，不靠 value 回弹反推） */
  clear: () => void;
  /** 外部填入或替换整段 Markdown，取消待执行的节流序列化 */
  setValue: (md: string) => void;
}

/** 打字时最多多久把整篇转一次 Markdown（T1081：以前每个按键都 getMarkdown 整篇序列化）；空和非空切换时马上转（发送钮马上能点） */
const SERIALIZE_MS = 150;

/** 光标前正在打的 @ / ＠：查询词、触发片段在文档里的位置，以及是否处于输入法组字态 */
export type Trigger = MentionTrigger;

/** 光标前这个段落里正在打的 @ / ＠；胶囊不算字母数字，组字态下命中 @ / ＠ 仍透出并标 composing=true */
function triggerOf(ed: Editor, ignoreComposing = false): Trigger | null {
  const { state, view } = ed;
  const sel = state.selection;
  if (!sel.empty) return null;
  const $from = sel.$from;
  if (!$from.parent.isTextblock) return null;
  let before = '';
  $from.parent.forEach((child, offset) => {
    if (offset >= $from.parentOffset) return;
    before += child.isText ? (child.text ?? '').slice(0, $from.parentOffset - offset) : OBJ;
  });
  const m = mentionAt(before, before.length);
  if (!m) return null;
  const from: number = $from.pos - (before.length - m.start);
  const composing: boolean = !ignoreComposing && view.composing;
  return composing ? { query: m.query, from, to: $from.pos, composing: true } : { query: m.query, from, to: $from.pos };
}

/** 换行键（Shift / Ctrl / ⌘ / Alt + Enter）转成的普通 Enter：自己的 handleKeyDown 认出它就放过，交给编辑器的键位 */
const replayed = new WeakSet<KeyboardEvent>();

/**
 * 边写边渲染的输入框（T616，所见即所得）：写 Markdown 就直接变样子——行首“- ”“1. ”“[ ] ”成列表、“# ”成标题、“> ”成引用、
 * “```”成代码块、**粗体**、`代码`；Tab / Shift+Tab 缩进列表项。
 * Enter 按 composerText.ts 的 enterAction（T761，和飞书一样）：收着时 Enter 发送，Shift / Ctrl / ⌘ / Alt + Enter 换行；放大后、手机上都换行。
 * 换行一律是另起一段（列表里是下一项，空项再按一次结束列表），不用段内的软换行：软换行后面打的“* ”不在段首，不变列表。
 * 对外仍是 Markdown 文字：value 进、onChange 出，发出去的就是这段文字。粘贴或拖进来的文件交给 onFiles（附件），不进正文。
 */
export const RichText = forwardRef<
  EditHandle,
  {
    value: string;
    onChange: (md: string) => void;
    placeholder: string;
    /** Enter 或 ⌘/Ctrl+Enter 发送 */
    onSubmit: (delivery?: SayDelivery) => void;
    /** 收着时 true：Enter 发送；放大后、手机上 false：Enter 换行 */
    sendOnEnter: boolean;
    /** 允许 ⌘/Ctrl+Enter 排到下一轮发送 */
    modQueue?: boolean;
    onFiles: (files: File[]) => void;
    className?: string;
    /** 大厅（T624）：按键先给它（@ 候选的上下键、回车、Esc），返回 true 就不再往下走 */
    onKey?: (e: KeyboardEvent) => boolean;
    /** 光标前正在打 @ 时给出查询词和位置，不在打（或在组字）就是 null（@ 候选跟着它） */
    onTrigger?: (t: Trigger | null) => void;
    /** 先藏着：外面的文本框还顶着，编辑器挂好（onShown）才换过来 */
    hidden?: boolean;
    /** 编辑器建好、挂进页面了 */
    onShown?: () => void;
  }
>(({ value, onChange, placeholder, onSubmit, sendOnEnter, modQueue = false, onFiles, className, onKey, onTrigger, hidden, onShown }, ref) => {
  const last = useRef<string>(value);
  const box = useRef<HTMLDivElement | null>(null);
  // 编辑器只建一次：回调走 ref，拿到的总是最新的
  const cb = useRef({ onChange, onSubmit, sendOnEnter, modQueue, onFiles, onKey, onTrigger, onShown });
  cb.current = { onChange, onSubmit, sendOnEnter, modQueue, onFiles, onKey, onTrigger, onShown };
  const edRef = useRef<Editor | null>(null);
  // 占位字也走 ref：TipTap 的 extension.options 每次读都是一份新拷贝，改它不会进插件（T952：题后到时输入框还写着旧的占位）
  const hint = useRef<string>(placeholder);
  hint.current = placeholder;
  const focused = useRef<boolean>(false);
  const compTimers = useRef<number[]>([]);
  const clearCompTimers = (): void => {
    for (const id of compTimers.current) window.clearTimeout(id);
    compTimers.current = [];
  };
  const trig = (ed: Editor | null, ignoreComposing = false): void => {
    if (ed && !ed.isDestroyed) cb.current.onTrigger?.(triggerOf(ed, ignoreComposing));
  };
  // 转 Markdown 按节拍做（SERIALIZE_MS），空和非空切换时、失焦、发送前、卸下时马上做
  const timer = useRef<number>(0);
  const wasEmpty = useRef<boolean>(!value);
  const cancelTimer = (): void => {
    if (timer.current) {
      window.clearTimeout(timer.current);
      timer.current = 0;
    }
  };
  const serialize = (ed: Editor | null): string => {
    cancelTimer();
    if (!ed || ed.isDestroyed) return last.current;
    const md: string = ed.isEmpty ? '' : tidyMarkdown(ed.getMarkdown());
    wasEmpty.current = !md;
    if (md !== last.current) {
      last.current = md;
      cb.current.onChange(md);
    }
    return md;
  };
  const editor: Editor | null = useEditor({
    extensions: [
      StarterKit.configure({ link: false, underline: false }),
      TaskList,
      TaskItem.configure({ nested: true }),
      Markdown.configure({ indentation: { style: 'space', size: 2 } }),
      Placeholder.configure({ placeholder: () => hint.current }),
      Mention,
    ],
    content: value,
    contentType: 'markdown',
    // 挂上以后才建（T1253）：渲染时就建的话，useEditor 在 1ms 后把“还没挂上”的编辑器销毁，按需加载、Suspense 显出来这一轮渲染被切片时
    // 正好赶上，后面再碰它就报 view 不可用、commands 读不到，整块退回文本框，第一次点进来的焦点和打的字都丢了
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    injectCSS: false, // 基础样式在 editor-base.css（base 层）：tiptap 自己插的那段没进层，会压过 .cv .cp-rich 的折行和空白
    editorProps: {
      attributes: { class: 'cp-rich prose max-w-none', 'aria-label': placeholder, 'aria-multiline': 'true', role: 'textbox', spellcheck: 'false' },
      handleDOMEvents: {
        // 组字结束（中文输入法）后立即并延迟复查一次候选，避开 WebKit 下 ProseMirror 延迟清理 view.composing 的空窗
        compositionend: () => {
          clearCompTimers();
          trig(edRef.current, true);
          compTimers.current.push(
            window.setTimeout(() => trig(edRef.current, true), 0),
            window.setTimeout(() => trig(edRef.current, true), 60),
          );
          return false;
        },
        focus: () => {
          focused.current = true;
          return false;
        },
        blur: () => {
          serialize(edRef.current);
          return false;
        },
      },
      handleKeyDown: (view, e: KeyboardEvent): boolean => {
        if (replayed.has(e)) return false;
        if (!e.isComposing && e.keyCode !== 229 && cb.current.onKey?.(e)) return true;
        const act = enterAction(e, cb.current.sendOnEnter, cb.current.modQueue);
        if (act === 'send' || act === 'queue') {
          e.preventDefault();
          cb.current.onSubmit(act === 'queue' ? 'queue' : 'steer');
          return true;
        }
        if (act === 'break' && (e.shiftKey || e.ctrlKey || e.metaKey || e.altKey)) {
          // 带修饰键的换行当成普通的 Enter 交给编辑器的键位（换段、续列表、结束空项、代码块里换行、``` 回车成代码块），
          // 不走 HardBreak 的 Shift/Mod+Enter 软换行。标题里也一样：末尾换行是另起一段正文（T616 21:26）
          e.preventDefault();
          const plain = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true, cancelable: true });
          replayed.add(plain);
          if (!view.someProp('handleKeyDown', (f) => f(view, plain))) edRef.current?.commands.splitBlock();
          return true;
        }
        return false;
      },
      handlePaste: (_view, e: ClipboardEvent): boolean => {
        const files: File[] = Array.from(e.clipboardData?.files ?? []);
        if (!files.length) return false;
        e.preventDefault();
        cb.current.onFiles(files);
        return true;
      },
      handleDrop: (_view, e: DragEvent): boolean => {
        const files: File[] = Array.from(e.dataTransfer?.files ?? []);
        if (!files.length) return false;
        e.preventDefault();
        cb.current.onFiles(files);
        return true;
      },
    },
    onUpdate: ({ editor: ed }: { editor: Editor }) => {
      trig(ed);
      // clear() 同步清空时会触发一次更新通知以重绘占位和选区，此时不重新排定时器也不回写
      if (ed.isEmpty && wasEmpty.current && last.current === '') {
        cancelTimer();
        return;
      }
      if (ed.isEmpty !== wasEmpty.current) {
        serialize(ed);
        return;
      }
      if (!timer.current) timer.current = window.setTimeout(() => serialize(edRef.current), SERIALIZE_MS);
    },
    onSelectionUpdate: ({ editor: ed }: { editor: Editor }) => trig(ed),
    onBlur: ({ event }) => {
      const next: EventTarget | null = event.relatedTarget;
      if (next instanceof Element && next.closest('[data-testid="mention-list"]')) return;
      if (isMentionListInteracting()) return;
      cb.current.onTrigger?.(null);
    },
  });
  edRef.current = editor;
  const live = (): Editor | null => (editor && !editor.isDestroyed ? editor : null);
  // 编辑器建好、挂进页面了：告诉外面可以换过来了
  useEffect(() => {
    if (editor && !editor.isDestroyed) cb.current.onShown?.();
  }, [editor]);
  // 卸下（换话题、换成文本框）前把最后几个字交出去
  useEffect(() => () => {
    clearCompTimers();
    if (timer.current) serialize(edRef.current);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // 外部传入的新内容同步进编辑器（发送后清空和外部填入优先走 clear/setValue 命令，此处兜底换对话等受控变化）
  useLayoutEffect(() => {
    if (!editor || editor.isDestroyed || value === last.current) return;
    cancelTimer();
    last.current = value;
    wasEmpty.current = !value;
    editor.commands.setContent(value, { contentType: 'markdown', emitUpdate: false });
  }, [editor, value]);
  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    editor.view.dom.setAttribute('aria-label', placeholder);
    editor.view.dispatch(editor.state.tr); // 让占位字重画
  }, [editor, placeholder]);
  useImperativeHandle(ref, () => ({
    flush: () => serialize(editor),
    clear: () => {
      cancelTimer();
      last.current = '';
      wasEmpty.current = true;
      const ed: Editor | null = live();
      if (ed) ed.commands.clearContent(true);
      cancelTimer();
      cb.current.onTrigger?.(null);
    },
    setValue: (md: string) => {
      cancelTimer();
      last.current = md;
      wasEmpty.current = !md;
      const ed: Editor | null = live();
      if (ed) {
        if (md) ed.commands.setContent(md, { contentType: 'markdown', emitUpdate: false });
        else ed.commands.clearContent(true);
      }
      cancelTimer();
      cb.current.onTrigger?.(null);
    },
    focus: () => {
      live()?.commands.focus('end');
    },
    box: () => box.current,
    // 在末尾插几个字，和打字一样走 onUpdate（“请人一起看”打一个 @）
    insert: (s: string) => {
      const ed: Editor | null = live();
      if (!ed) return;
      ed.chain().focus('end').insertContent(s).run();
      window.requestAnimationFrame(() => {
        const cur: Editor | null = live();
        if (!cur) return;
        cur.commands.focus('end');
        trig(cur, true);
      });
    },
    mention: (attrs: MentionAttrs, range?: Trigger) => {
      const ed: Editor | null = live();
      if (!ed) return;
      const content = [{ type: 'mention', attrs: { ...attrs, avatar: attrs.avatar ?? '' } }, { type: 'text', text: ' ' }];
      if (range) ed.chain().focus().insertContentAt({ from: range.from, to: range.to }, content).run();
      else if (focused.current) ed.chain().focus().insertContent(content).run();
      else ed.chain().focus('end').insertContent(content).run();
    },
  }), [editor]);
  return (
    <div ref={box} className={`cp-richbox${className ? ` ${className}` : ''}`} style={hidden ? { display: 'none' } : undefined} onClick={(e: React.MouseEvent) => e.target === box.current && live()?.commands.focus('end')}>
      <EditorContent editor={editor} />
    </div>
  );
});
RichText.displayName = 'RichText';
