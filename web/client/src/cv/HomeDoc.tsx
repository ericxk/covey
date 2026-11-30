import React, { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { GripVertical, History, Lock, Plus } from 'lucide-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import { Extension, Node as TNode, type JSONContent } from '@tiptap/core';
import StarterKit from '@tiptap/starter-kit';
import { Markdown } from '@tiptap/markdown';
import { Placeholder } from '@tiptap/extensions';
import { TaskItem, TaskList } from '@tiptap/extension-list';
import { NodeSelection } from '@tiptap/pm/state';
import type { Node as PMNode } from '@tiptap/pm/model';
import type { HomeFile, HomeFiles, HomeFilesResponse, HomeShot, MemoryReviewItem, SettingsHomePage } from '@shared/api.interface';
import { fetchHomeFiles } from '@client/src/api/workbench';
import { HOME_FILES_KEY, newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords, plainReceipt } from './opWords';
import { Md } from './Md';
import { ReceiptLine, type Ctx, type Receipt } from './MemoryCenter';
import { ENV_HERE_WORDS, agentsTail, keepInMemoryOp, rejectOp, titleShown, writeAgentsOp } from './memoryCenter';
import * as H from './homeDoc';
import * as W from './workspace';

/* 工作空间里「主目录的 AGENTS.md」一块（B2，DESIGN 3.3）：顶上是 AGENTS.md 建议（待审核 type env），下面是整份文件的文档块编辑器。
   编辑器复用记忆画布的 TipTap 栈（StarterKit + Markdown）：标题、段落、列表、行内代码、代码块，悬停时左边出把手拖动整块，回车新起一块，
   停笔约 1.5 秒或失焦自动保存（⌘S 立即存）。没碰过的块原样写回（homeDoc.ts assemble），html 注释、表格这类原样当一块等宽源码。
   有标准段（标记恰好一对）时标准段折成一张带锁的虚线卡（只读「展开看」），下面只改「自己的约定」、只发 own，标记坏不了；没有标准段的
   接管主目录整份可改、发 text。每次保存带打开时的 sha（home_file_save 的 base_sha），终端里改过就不写：三选一（看对比 / 改用磁盘上的版本 /
   在磁盘版基础上合并）。「历史」列最近 30 份快照，按需读全文对比（home_snapshot_peek，v55），「换回这一版」走 home_file_restore。 */

const SAVE_MS = 1500;
const MAX_BYTES = 64 * 1024;
const POLL_MS = 10000;

/** 主目录文件条目：工作空间开着时每 10 秒取一次（终端里改了、网页别处写了都看得到）；Covey 只在内容哈希变了才推 */
export function useHomeFilesLive(on: boolean) {
  return useQuery<HomeFilesResponse | null>({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, enabled: on, refetchInterval: POLL_MS, staleTime: 2000, retry: 1 });
}

/** 发一个设置操作，等回执和回执后的取数，再取一次主目录文件条目：结果（result.op 是这次的）和磁盘上现在的样子 */
async function homeOp(qc: ReturnType<typeof useQueryClient>, payload: Record<string, unknown>): Promise<{ r: OpResult; files: HomeFiles | null; op: string }> {
  const op: string = newOpId();
  const r: OpResult = await sendOp({ op_id: op, kind: 'settings', payload }, qc);
  if (r.settled) await r.settled;
  let files: HomeFiles | null = null;
  try {
    const got = await qc.fetchQuery({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, staleTime: 0 });
    files = got?.data ?? null;
  } catch {
    files = null;
  }
  return { r, files, op };
}
const failWords = (r: OpResult): string => (r.phase === 'unsent' ? opWords('unsent', r.message) : r.phase === 'timeout' ? opWords('timeout') : opWords('failed', r.message));

/* ---------- 编辑器零件：块的来处（blk）和原样的源码块 ---------- */
const TOP_TYPES = ['paragraph', 'heading', 'bulletList', 'orderedList', 'taskList', 'codeBlock', 'blockquote', 'horizontalRule', 'mdRaw'];
/** 顶层每个节点记着它来自原文第几块（拆开、回车新起的跟着上一块；粘贴、新加的是 null）：拼回时没动的块用原文 */
const BlkAttr = Extension.create({
  name: 'homeDocBlk',
  addGlobalAttributes() {
    return [{ types: TOP_TYPES, attributes: { blk: { default: null, rendered: false, keepOnSplit: true } } }];
  },
});
/** 编辑器画不回原样的块（html 注释、表格、链接定义）：等宽的源码，原样改原样写 */
const MdRaw = TNode.create({
  name: 'mdRaw',
  group: 'block',
  content: 'text*',
  marks: '',
  code: true,
  defining: true,
  parseHTML() {
    return [{ tag: 'pre[data-md-raw]', preserveWhitespace: 'full' }];
  },
  renderHTML() {
    return ['pre', { 'data-md-raw': '', class: 'ws-raw', title: '原样保存的 Markdown 源码（表格、html 注释这类）' }, 0];
  },
  renderMarkdown: (node: JSONContent) => (node.content ?? []).map((c: JSONContent) => c.text ?? '').join(''),
});

interface Loaded { split: H.MdSplit; canon: string[] }
export interface DocHandle {
  /** 编辑器里现在的全文（没动的块原样） */
  text: () => string;
  /** 换成这份字（不算改动） */
  load: (text: string) => void;
  /** 在末尾接几块 Markdown（「在磁盘版基础上合并」），算改动 */
  append: (md: string) => void;
  /** 末尾新起一节（## ） */
  addSection: () => void;
}

/** 文档块编辑器：value 只在 load 时进来；改了 onChange（全文），失焦 onBlur */
const DocEditor = forwardRef<DocHandle, { placeholder: string; editable: boolean; onChange: (text: string) => void; onBlur: () => void; onSave: () => void }>(
  ({ placeholder, editable, onChange, onBlur, onSave }, ref) => {
    const cb = useRef({ onChange, onBlur, onSave });
    cb.current = { onChange, onBlur, onSave };
    const loaded = useRef<Loaded | null>(null);
    const box = useRef<HTMLDivElement | null>(null);
    const [grip, setGrip] = useState<{ top: number; el: HTMLElement } | null>(null);
    const editor: Editor | null = useEditor({
      extensions: [
        StarterKit.configure({ link: false, underline: false }),
        TaskList,
        TaskItem.configure({ nested: true }),
        Markdown.configure({ indentation: { style: 'space', size: 2 } }),
        Placeholder.configure({ placeholder }),
        BlkAttr,
        MdRaw,
      ],
      editable,
      immediatelyRender: true,
      shouldRerenderOnTransaction: false,
      editorProps: {
        attributes: { class: 'ws-pm', 'aria-label': 'AGENTS.md', role: 'textbox', 'aria-multiline': 'true', spellcheck: 'false', 'data-testid': 'home-doc-editor' },
        handleKeyDown: (_v, e: KeyboardEvent): boolean => {
          if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') {
            e.preventDefault();
            cb.current.onSave();
            return true;
          }
          return false;
        },
      },
      onUpdate: ({ editor: ed }: { editor: Editor }) => {
        if (!ed.view.composing) cb.current.onChange(current(ed));
      },
      onBlur: () => cb.current.onBlur(),
    });
    useEffect(() => {
      editor?.setEditable(editable);
    }, [editor, editable]);
    /** 顶层节点按来处分组，每组按编辑器的写法出 Markdown（源码块原样） */
    const pieces = (ed: Editor): H.Piece[] => {
      const mm = ed.markdown;
      const out: H.Piece[] = [];
      let group: PMNode[] = [];
      let key = '';
      const flush = (): void => {
        if (!group.length) return;
        const raw: boolean = group[0].type.name === 'mdRaw';
        const md: string = raw ? group.map((n: PMNode) => n.textContent).join('\n')
          : mm ? H.lessEscapes(mm.serialize({ type: 'doc', content: group.map((n: PMNode) => n.toJSON() as JSONContent) })) : group.map((n: PMNode) => n.textContent).join('\n\n');
        const blk: unknown = group[0].attrs.blk;
        out.push({ blk: typeof blk === 'number' ? blk : null, md });
        group = [];
      };
      ed.state.doc.forEach((n: PMNode) => {
        const k = `${String(n.attrs.blk ?? 'new')}:${n.type.name === 'mdRaw' ? 'raw' : 'md'}`;
        if (k !== key || n.type.name === 'mdRaw' || n.attrs.blk === null || n.attrs.blk === undefined) flush();
        key = k;
        group.push(n);
      });
      flush();
      return out;
    };
    const current = (ed: Editor): string => {
      const l: Loaded | null = loaded.current;
      if (!l) return '';
      return H.assemble(l.split, pieces(ed), l.canon);
    };
    const load = useCallback((text: string): void => {
      if (!editor) return;
      const mm = editor.markdown;
      const lex = (s: string): H.MdToken[] => (mm ? (mm.instance.lexer(s) as unknown as H.MdToken[]) : H.roughBlocks(s).map((raw: string) => ({ type: 'paragraph', raw: `${raw}\n\n` })));
      let src: string = text;
      let split: H.MdSplit | null = H.splitBlocks(lex(src), src);
      if (!split) {
        src = text.replace(/\r\n?/gu, '\n');
        split = H.splitBlocks(lex(src), src) ?? { lead: '', blocks: src.trim() ? [{ raw: src.replace(/\s+$/u, ''), sep: '\n', kind: 'raw' }] : [] };
      }
      const content: JSONContent[] = [];
      split.blocks.forEach((b: H.MdBlock, i: number) => {
        const raw = (): void => {
          content.push({ type: 'mdRaw', attrs: { blk: i }, content: b.raw ? [{ type: 'text', text: b.raw }] : [] });
        };
        if (b.kind === 'raw' || !mm) return raw();
        try {
          const nodes: JSONContent[] = mm.parse(b.raw).content ?? [];
          if (!nodes.length || nodes.some((n: JSONContent) => !TOP_TYPES.includes(n.type ?? ''))) return raw();
          for (const n of nodes) content.push({ ...n, attrs: { ...(n.attrs ?? {}), blk: i } });
        } catch {
          raw();
        }
        return undefined;
      });
      try {
        editor.commands.setContent({ type: 'doc', content: content.length ? content : [{ type: 'paragraph' }] }, { emitUpdate: false });
      } catch {
        // 有的块编辑器建不出来：整份当一块源码
        editor.commands.setContent({ type: 'doc', content: [{ type: 'mdRaw', attrs: { blk: 0 }, content: src ? [{ type: 'text', text: src.replace(/\s+$/u, '') }] : [] }] }, { emitUpdate: false });
        split = { lead: '', blocks: [{ raw: src.replace(/\s+$/u, ''), sep: src.slice(src.replace(/\s+$/u, '').length), kind: 'raw' }] };
      }
      // 载入时每块按编辑器的写法是什么样（canon）：之后一样就算没动
      const canon: string[] = split.blocks.map((b: H.MdBlock) => b.raw);
      for (const p of pieces(editor)) if (p.blk !== null) canon[p.blk] = p.md;
      loaded.current = { split, canon };
      editor.commands.setTextSelection(0);
    }, [editor]);
    useImperativeHandle(ref, () => ({
      text: () => (editor ? current(editor) : ''),
      load,
      append: (md: string) => {
        if (!editor) return;
        const mm = editor.markdown;
        const nodes: JSONContent[] = mm ? (mm.parse(md).content ?? []) : [{ type: 'paragraph', content: [{ type: 'text', text: md }] }];
        editor.chain().insertContentAt(editor.state.doc.content.size, nodes.map((n: JSONContent) => ({ ...n, attrs: { ...(n.attrs ?? {}), blk: null } }))).run();
      },
      addSection: () => {
        if (!editor) return;
        const end: number = editor.state.doc.content.size;
        editor.chain().insertContentAt(end, { type: 'heading', attrs: { level: 2, blk: null }, content: [{ type: 'text', text: '新的一节' }] }).run();
        const at: number = editor.state.doc.content.size - 1;
        editor.chain().focus().setTextSelection({ from: at - '新的一节'.length, to: at }).run();
      },
    }), [editor, load]);

    /* ---- 左边的把手：悬停哪块就停在哪块左边，拖它挪整块（手机上没有） ---- */
    const topOf = (t: EventTarget | null): HTMLElement | null => {
      const root: HTMLElement | undefined = editor?.view.dom;
      let el: HTMLElement | null = t instanceof HTMLElement ? t : null;
      while (el && root && el.parentElement !== root) el = el.parentElement;
      return el && root && el.parentElement === root ? el : null;
    };
    const onMove = (e: React.MouseEvent): void => {
      if (!editable || (e.target as HTMLElement).closest?.('.ws-grip')) return;
      const el: HTMLElement | null = topOf(e.target);
      const b: HTMLDivElement | null = box.current;
      if (!el || !b) return;
      if (grip?.el === el) return;
      setGrip({ top: el.getBoundingClientRect().top - b.getBoundingClientRect().top, el });
    };
    const onDragStart = (e: React.DragEvent): void => {
      if (!editor || !grip) return;
      const view = editor.view;
      let pos: number;
      try {
        pos = view.posAtDOM(grip.el, 0);
      } catch {
        return;
      }
      const $p = view.state.doc.resolve(Math.min(pos, view.state.doc.content.size));
      const start: number = $p.depth >= 1 ? $p.before(1) : pos;
      const node: PMNode | null = view.state.doc.nodeAt(start);
      if (!node) return;
      const sel = NodeSelection.create(view.state.doc, start);
      view.dispatch(view.state.tr.setSelection(sel));
      const slice = sel.content();
      const { dom, text } = view.serializeForClipboard(slice);
      e.dataTransfer.clearData();
      e.dataTransfer.setData('text/html', dom.innerHTML);
      e.dataTransfer.setData('text/plain', text);
      e.dataTransfer.effectAllowed = 'copyMove';
      e.dataTransfer.setDragImage(grip.el, 0, 0);
      view.dragging = { slice, move: true };
    };
    return (
      <div className="ws-ed" ref={box} onMouseMove={onMove} onMouseLeave={() => setGrip(null)}>
        {grip && editable ? (
          <span className="ws-grip" style={{ top: grip.top }} draggable onDragStart={onDragStart} onDragEnd={() => setGrip(null)} title="拖动整块" aria-hidden="true">
            <GripVertical />
          </span>
        ) : null}
        <EditorContent editor={editor} />
      </div>
    );
  },
);
DocEditor.displayName = 'DocEditor';

/* ---------- AGENTS.md 建议（待审核 type env） ---------- */
/** 「写入 AGENTS.md」先在下面展开预览（AGENTS.md 最后几行 + 要加的那一行），确认时带着预览时的 sha（终端里改过就不写）；
 *  「改记进记忆」以你的决定为准记进全局；「不要」。AGENTS.md 正在改着（没存）时先不写，免得和自己撞 */
export const EnvCard: React.FC<{ r: MemoryReviewItem; ctx: Ctx; home: SettingsHomePage | null; agents: HomeFiles['agents'] | null; busy: string }> = ({ r, ctx, home, agents, busy: docBusy }) => {
  const [open, setOpen] = useState<boolean>(false);
  const rc: Receipt | undefined = ctx.receipts[r.key];
  const busy: boolean = rc?.phase === 'sending';
  const line: string = (r.env?.line || (r.text ? `- ${r.text.split(/\s+/u).join(' ')}` : '')).trim();
  const why: string = r.env?.why ?? '';
  const noFile: string = !home ? '这个版本的 Covey 没有同步主目录，网页上不能写 AGENTS.md'
    : !home.can.edit ? '主目录没有写权限，网页上不能改 AGENTS.md'
      : !home.agents ? '主目录还没有 AGENTS.md，先在下面写一些内容保存'
        : home.agents.error ? `AGENTS.md ${home.agents.error}` : docBusy;
  const tail = agentsTail(agents ?? null);
  const from: string = r.from?.topic_number ? `T${r.from.topic_number}` : '';
  return (
    <li className="mc-rv ws-env" data-testid="workspace-review-env">
      <div className="mc-t1">
        <span className="mc-off short">AGENTS.md 建议</span>
        <span className="mc-title wrap">{titleShown(r) ? r.title : r.text}</span>
      </div>
      <div className="mc-meta wrap">{ENV_HERE_WORDS}</div>
      <p className="mc-text mono wrap">{line}</p>
      {why ? <span className="mc-sub">判断为环境说明的原因：{why}</span> : null}
      {r.quote ? <span className="mc-sub">你的原话：“{r.quote}”</span> : null}
      {from ? <span className="mc-sub">出处：{r.from?.topic_key ? <Link to={`/topics/${encodeURIComponent(r.from.topic_key)}`}>{from}</Link> : from}</span> : null}
      {open ? (
        <div className="ws-preview" data-testid="workspace-env-preview">
          {!agents ? <span className="mc-sub">读取 AGENTS.md…</span> : (
            <>
              <span className="mc-sub">{tail.where}。写入前会存快照，写入后可以撤销</span>
              <pre className="ws-pre">{tail.lines.length ? <>{tail.lines.join('\n')}{'\n'}</> : null}<mark>{line}</mark></pre>
            </>
          )}
        </div>
      ) : null}
      <div className="mc-rv-acts">
        {open ? (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !agents || !!docBusy} data-testid="workspace-env-write"
              onClick={() => { if (agents) void ctx.run(r.key, writeAgentsOp(r, agents.sha), '已写入 AGENTS.md').then((ok: boolean) => { if (ok) setOpen(false); }); }}>确认写入</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => setOpen(false)}>取消</button>
          </>
        ) : (
          <>
            <button type="button" className="mc-btn pri" disabled={busy || !!noFile} title={noFile || undefined} onClick={() => setOpen(true)} data-testid="workspace-env-open">写入 AGENTS.md</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, keepInMemoryOp(r), '已记进记忆')}>改记进记忆</button>
            <button type="button" className="mc-btn" disabled={busy} onClick={() => void ctx.run(r.key, rejectOp(r), '已不要')}>不要</button>
          </>
        )}
      </div>
      {noFile && !open ? <span className="mc-sub">{noFile}</span> : null}
      <ReceiptLine r={rc} />
    </li>
  );
};

/* ---------- 对比 ---------- */
const SideBySide: React.FC<{ left: string; right: string; leftTitle: string; rightTitle: string }> = ({ left, right, leftTitle, rightTitle }) => {
  const rows: H.SideRow[] = useMemo(() => H.sideBySide(left, right), [left, right]);
  return (
    <div className="ws-sbs" data-testid="home-doc-compare">
      <div className="ws-sbs-h"><span>{leftTitle}</span><span>{rightTitle}</span></div>
      <div className="ws-sbs-b">
        {rows.map((r: H.SideRow, i: number) => (
          <div key={i} className={`ws-sbs-r ${r.kind}`}>
            <pre className="l">{r.l ?? ''}</pre>
            <pre className="r">{r.r ?? ''}</pre>
          </div>
        ))}
      </div>
    </div>
  );
};
const Unified: React.FC<{ from: string; to: string }> = ({ from, to }) => {
  const d = useMemo(() => H.lineDiff(from, to), [from, to]);
  const st = H.diffStat(d);
  const parts = useMemo(() => H.hunks(d, 2), [d]);
  if (!st.added && !st.removed) return <p className="ws-hint">这一版和当前内容相同</p>;
  return (
    <div className="ws-diff" data-testid="home-history-diff">
      <div className="ws-diff-h">这一版 → 现在：+{st.added} −{st.removed}</div>
      {parts.map((x, i: number) => (x.op === 'skip'
        ? <div key={i} className="ws-dl skip">… {x.n} 行没有变化</div>
        : <div key={i} className={`ws-dl ${x.op === '+' ? 'add' : x.op === '-' ? 'del' : ''}`}><i>{x.op === '=' ? ' ' : x.op}</i><span>{x.text}</span></div>))}
    </div>
  );
};

/* ---------- 历史（AGENTS.md 和 .ignore 都用） ---------- */
export const HistoryPanel: React.FC<{ file: HomeFile; files: HomeFiles | null; now: string; sha: string; blocked: string; onClose: () => void; onRestored: () => void }> = (
  { file, files, now, sha, blocked, onClose, onRestored },
) => {
  const qc = useQueryClient();
  const rows: W.HistoryRow[] = useMemo(() => W.historyRows(files?.snapshots?.[file], files?.history, file), [files, file]);
  const [open, setOpen] = useState<string>('');
  const [ask, setAsk] = useState<string>('');
  const [st, setSt] = useState<Record<string, { phase: 'saving' | 'done' | 'failed'; message: string }>>({});
  const shot = (name: string): HomeShot | undefined => files?.shots?.[`${file}/${name}`];
  const peek = async (name: string): Promise<void> => {
    setOpen(name);
    if (shot(name)) return;
    setSt((s) => ({ ...s, [name]: { phase: 'saving', message: '读取这一版…' } }));
    const { r } = await homeOp(qc, { what: 'home_snapshot_peek', file, snapshot: name });
    setSt((s) => ({ ...s, [name]: r.phase === 'done' ? { phase: 'done', message: '' } : { phase: 'failed', message: failWords(r) } }));
  };
  const restore = async (name: string): Promise<void> => {
    setAsk('');
    setSt((s) => ({ ...s, [name]: { phase: 'saving', message: '换回中…' } }));
    const { r } = await homeOp(qc, { what: 'home_file_restore', file, snapshot: name, base_sha: sha });
    setSt((s) => ({ ...s, [name]: r.phase === 'done' ? { phase: 'done', message: plainReceipt(r.message) } : { phase: 'failed', message: failWords(r) } }));
    if (r.phase === 'done') onRestored();
  };
  return (
    <div className="ws-hist" data-testid={`home-history-${file === '.ignore' ? 'ignore' : 'agents'}`}>
      <div className="ws-hist-h">
        <b>{file} 的历史</b>
        <span className="ws-hint">网页上每次保存前自动存一份，最多保留 30 份、30 天</span>
        <button type="button" className="st-link ws-end" onClick={onClose}>收起</button>
      </div>
      {!rows.length ? <p className="ws-hint">还没有历史版本。第一次在网页上保存时，会先存下修改前的版本</p> : (
        <ul className="ws-hl">
          {rows.map((h: W.HistoryRow) => {
            const s = st[h.name];
            const text: string | undefined = shot(h.name)?.text;
            return (
              <li key={h.name} className={open === h.name ? 'on' : ''} data-testid="home-history-row">
                <div className="ws-hl-r">
                  <span className="ws-hl-t">{W.historyLine(h)}</span>
                  <button type="button" className="st-link" onClick={() => (open === h.name ? setOpen('') : void peek(h.name))}>{open === h.name ? '收起对比' : '对比'}</button>
                  {ask === h.name ? null : (
                    <button type="button" className="st-link" disabled={!!blocked || s?.phase === 'saving'} title={blocked || undefined} onClick={() => setAsk(h.name)} data-testid="home-history-restore">换回这一版</button>
                  )}
                </div>
                {ask === h.name ? (
                  <div className="st-edit st-ask">
                    <span className="st-usev">换回这一版？当前内容会先存为快照，之后还能换回来</span>
                    <button type="button" className="btn sm pri" onClick={() => void restore(h.name)} data-testid="home-history-restore-ok">换回</button>
                    <button type="button" className="btn sm st-quiet" onClick={() => setAsk('')}>取消</button>
                  </div>
                ) : null}
                {open === h.name ? (text !== undefined ? <Unified from={text} to={now} /> : s?.phase === 'failed' ? null : <p className="ws-hint">读取这一版…</p>) : null}
                {s && s.message && s.phase !== 'saving' ? <div className={`st-rc${s.phase === 'failed' ? ' bad' : ''}`}>{s.message}</div> : null}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
};

/* ---------- 整块 ---------- */
interface Saved { sha: string; text: string }
interface Conflict { disk: string; sha: string; web: string; at: number }

export const HomeDocBlock: React.FC<{ home: SettingsHomePage; envRows: MemoryReviewItem[]; ctx: Ctx | null }> = ({ home, envRows, ctx }) => {
  const qc = useQueryClient();
  const q = useHomeFilesLive(true);
  const files: HomeFiles | null = q.data?.data ?? null;
  const agents = files?.agents ?? null;
  const ed = useRef<DocHandle | null>(null);
  // 有标准段：只改「自己的约定」（own）；没有：整份（text）
  const parts: H.RulesPart | null = useMemo(() => (agents?.text ? H.rulesPart(agents.text) : null), [agents?.text]);
  const ownMode: boolean = !!parts && agents?.own !== null && agents?.own !== undefined;
  const partOf = useCallback((a: HomeFiles['agents'] | null | undefined): string => {
    if (!a) return '';
    const p: H.RulesPart | null = a.text ? H.rulesPart(a.text) : null;
    return p && a.own !== null && a.own !== undefined ? a.own : a.text;
  }, []);
  const [saved, setSaved] = useState<Saved | null>(null);
  const [phase, setPhase] = useState<H.DocPhase>('idle');
  const [error, setError] = useState<string>('');
  const [claude, setClaude] = useState<string>(home.agents?.claude ?? '');
  const [conflict, setConflict] = useState<Conflict | null>(null);
  const [showDiff, setShowDiff] = useState<boolean>(false);
  const [held, setHeld] = useState<string>(''); // 「在磁盘版基础上合并」之后：不自动存，等你看一眼点「保存」
  const [hist, setHist] = useState<boolean>(false);
  const [rulesOpen, setRulesOpen] = useState<boolean>(false);
  const [notice, setNotice] = useState<string>('');
  const timer = useRef<number>(0);
  const busyRef = useRef<boolean>(false);
  const again = useRef<boolean>(false);
  const st = useRef({ phase, saved, conflict, held });
  st.current = { phase, saved, conflict, held };
  const editable: boolean = home.can.edit && !agents?.error && !!files;

  // 第一次拿到文件、或磁盘上变了而网页没有没存的改动（终端里改的、建议写进去的、换回的）：换成磁盘上的
  const diskSha: string = agents?.sha ?? '';
  useEffect(() => {
    if (!files) return;
    const s = st.current;
    if (s.saved && s.saved.sha === diskSha) return;
    if (s.saved && (s.phase === 'dirty' || s.phase === 'saving' || s.phase === 'conflict' || s.held)) return;
    const text: string = partOf(agents);
    ed.current?.load(text);
    setSaved({ sha: diskSha, text: ed.current?.text() ?? text });
    setPhase((p: H.DocPhase) => (p === 'failed' ? 'idle' : p));
    setClaude(home.agents?.claude ?? '');
  }, [files, diskSha, agents, partOf, home.agents?.claude]);

  const save = useCallback(async (force = false): Promise<void> => {
    window.clearTimeout(timer.current);
    const s = st.current;
    if (!ed.current || !s.saved || s.conflict || (s.held && !force)) return;
    if (busyRef.current) {
      again.current = true;
      return;
    }
    const text: string = ed.current.text();
    if (text === s.saved.text) {
      setPhase('saved');
      return;
    }
    if (new TextEncoder().encode(text).length > MAX_BYTES) {
      setError('超过 64 KB，没有保存');
      setPhase('failed');
      return;
    }
    busyRef.current = true;
    setPhase('saving');
    const payload: Record<string, unknown> = { what: 'home_file_save', file: 'AGENTS.md', base_sha: s.saved.sha, ...(ownMode ? { own: text } : { text }) };
    const { r, files: got, op } = await homeOp(qc, payload);
    busyRef.current = false;
    const res = got?.result && got.result.op === op ? got.result : null;
    if (r.phase === 'done') {
      setSaved({ sha: res?.sha || got?.agents?.sha || s.saved.sha, text });
      setClaude(res?.claude || claude);
      setHeld('');
      setError('');
      setPhase(ed.current.text() === text ? 'saved' : 'dirty');
    } else if (res?.conflict || /终端里有人改过/u.test(r.message)) {
      setConflict({ disk: partOf(got?.agents), sha: got?.agents?.sha ?? res?.sha ?? '', web: text, at: Date.now() / 1000 });
      setShowDiff(false);
      setPhase('conflict');
    } else {
      setError(failWords(r));
      setPhase('failed');
    }
    if (again.current) {
      again.current = false;
      if (ed.current.text() !== text) timer.current = window.setTimeout(() => void save(), 300);
    }
  }, [qc, ownMode, partOf, claude]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  const onChange = useCallback((text: string): void => {
    const s = st.current;
    if (!s.saved || s.conflict) return;
    const dirty: boolean = text !== s.saved.text;
    setPhase((p: H.DocPhase) => (p === 'saving' ? p : dirty ? 'dirty' : 'saved'));
    window.clearTimeout(timer.current);
    if (dirty && !s.held) timer.current = window.setTimeout(() => void save(), SAVE_MS);
  }, [save]);
  const onBlur = useCallback((): void => {
    if (st.current.phase === 'dirty' && !st.current.held) void save();
  }, [save]);

  /* 冲突三选一 */
  const takeDisk = async (): Promise<void> => {
    const c: Conflict | null = st.current.conflict;
    if (!c) return;
    let copied = false;
    try {
      await navigator.clipboard.writeText(c.web);
      copied = true;
    } catch {
      copied = false;
    }
    ed.current?.load(c.disk);
    setSaved({ sha: c.sha, text: ed.current?.text() ?? c.disk });
    setConflict(null);
    setPhase('saved');
    setNotice(copied ? '已换成磁盘上的版本；你在网页上的改动复制到了剪贴板' : '已换成磁盘上的版本（剪贴板不可用，网页上的改动没复制上）');
  };
  const goOn = (): void => {
    const c: Conflict | null = st.current.conflict;
    const s = st.current;
    if (!c || !s.saved) return;
    const m = H.mergeAppend(s.saved.text, c.web, c.disk);
    ed.current?.load(c.disk);
    const fresh: string = m.added ? m.text.slice(c.disk.replace(/\s+$/u, '').length).trim() : '';
    setSaved({ sha: c.sha, text: ed.current?.text() ?? c.disk });
    setConflict(null);
    if (fresh) {
      ed.current?.append(fresh);
      setHeld(`已把你在网页上新增或修改的 ${m.added} 块接在磁盘版末尾，确认后再保存`);
      setPhase('dirty');
    } else {
      setPhase('saved');
      setNotice('磁盘版已包含你的改动，不需要合并');
    }
  };

  const rulesV: number = home.agents?.rules?.version ?? parts?.version ?? 0;
  const latest: number | undefined = home.agents?.rules?.latest;
  const words: string = phase === 'idle' ? (saved ? H.phaseWords('saved', { claude }) : '') : H.phaseWords(phase, { claude, error });
  const sizeKb: string = home.agents ? `${(home.agents.size / 1024).toFixed(1)} KB` : '';
  const docBusy: string = phase === 'dirty' || phase === 'saving' || phase === 'conflict' ? 'AGENTS.md 还没保存完，请稍等' : '';
  return (
    <section className="pd-sec ws-sec" id="ws-agents" aria-label="主目录的 AGENTS.md" data-testid="home-doc">
      <div className="pd-h">
        <h3 className="pd-t">主目录的 AGENTS.md</h3>
        <span className={`ws-save ${phase}`} data-testid="home-doc-state"><i aria-hidden="true" />{words}</span>
        {saved && phase !== 'conflict' ? <span className="ws-faint">对之后新开的话题生效</span> : null}
        <button type="button" className={`st-link ws-end${hist ? ' on' : ''}`} onClick={() => setHist(!hist)} data-testid="home-doc-history"><History aria-hidden="true" />历史</button>
      </div>
      <p className="ws-sub">每个话题启动时先读这份文件，写这台机器的目录约定、搜索规则、工具路径和仓库入口。点文字直接修改，自动保存。</p>
      {envRows.length && ctx ? (
        <ul className="mc-list ws-envs" id="ws-suggest-env" data-testid="workspace-review">
          {envRows.map((r: MemoryReviewItem) => <EnvCard key={r.key} r={r} ctx={ctx} home={home} agents={agents} busy={docBusy} />)}
        </ul>
      ) : null}
      {hist ? (
        <HistoryPanel file="AGENTS.md" files={files} now={agents?.text ?? ''} sha={diskSha} blocked={docBusy}
          onClose={() => setHist(false)} onRestored={() => setNotice('已换回，之前的内容已存为快照')} />
      ) : null}
      {conflict ? (
        <div className="ws-conflict" role="alert" data-testid="home-doc-conflict">
          <p><b>这份文件在终端里被改过</b>（{W.whenWord(home.agents?.mtime || conflict.at)}）。网页上的改动没有写进文件，仍保留在下面。</p>
          <div className="ws-acts">
            <button type="button" className="btn sm" onClick={() => setShowDiff(!showDiff)} data-testid="home-doc-conflict-diff">{showDiff ? '收起对比' : '看对比'}</button>
            <button type="button" className="btn sm" onClick={() => void takeDisk()} data-testid="home-doc-conflict-disk">改用磁盘上的版本</button>
            <button type="button" className="btn sm pri" onClick={goOn} data-testid="home-doc-conflict-merge">在磁盘版基础上合并</button>
          </div>
          {showDiff ? <SideBySide left={conflict.disk} right={conflict.web} leftTitle="磁盘上的版本（终端里改的）" rightTitle="网页上的版本（你改的）" /> : null}
        </div>
      ) : null}
      {held ? (
        <div className="ws-held" data-testid="home-doc-held">
          <span>{held}</span>
          <button type="button" className="btn sm pri" onClick={() => void save(true)} data-testid="home-doc-held-save">保存</button>
        </div>
      ) : null}
      {notice ? <div className="st-rc" role="status">{notice}<button type="button" className="st-link" onClick={() => setNotice('')}>知道了</button></div> : null}
      <div className={`ws-doc${editable ? '' : ' ro'}`}>
        {ownMode && parts ? (
          <>
            <div className={`ws-std${rulesOpen ? ' open' : ''}`} data-testid="home-doc-rules">
              <Lock aria-hidden="true" />
              <div className="m">
                <div className="t">
                  Covey 标准段
                  <span className="pill tone-queued">第 {rulesV} 版 · 随 Covey 升级更新{latest && latest > rulesV ? `（第 ${latest} 版在下次启动时换上）` : ''}</span>
                </div>
                <div className="d">{H.headsLine(parts.heads)}</div>
                {rulesOpen ? <div className="ws-std-body"><Md body={parts.rules.replace(/^<!--[^\n]*-->\n?/gmu, '')} /></div> : null}
              </div>
              <button type="button" className="st-link" onClick={() => setRulesOpen(!rulesOpen)}>{rulesOpen ? '收起' : '展开'}</button>
            </div>
            <div className="ws-cut">自己的约定 · Covey 升级时保留</div>
          </>
        ) : null}
        {agents?.error ? <p className="ws-hint">AGENTS.md {agents.error}</p> : null}
        {!files && q.isLoading ? <p className="ws-hint">读取 AGENTS.md…</p> : null}
        {!files && !q.isLoading ? <p className="ws-hint">这个版本的 Covey 没有同步主目录的文件，网页上看不到 AGENTS.md</p> : null}
        <DocEditor ref={ed} editable={editable && !conflict} placeholder={home.agents ? '' : '还没有 AGENTS.md。在这里写下这台机器的目录约定和工作规则，会自动保存'}
          onChange={onChange} onBlur={onBlur} onSave={() => void save(true)} />
        <div className="ws-docfoot">
          {editable ? <button type="button" className="st-link" onClick={() => ed.current?.addSection()}><Plus aria-hidden="true" />添加一节</button> : null}
          {phase === 'dirty' && !held ? <button type="button" className="st-link" onClick={() => void save(true)}>立即保存</button> : null}
          {phase === 'failed' ? <button type="button" className="st-link" onClick={() => void save(true)}>重试</button> : null}
          <span className="mono ws-end">{[home.agents?.sha ? `sha ${home.agents.sha.slice(0, 6)}` : '', sizeKb, ownMode ? '' : home.kind === 'adopted' ? '整份由你维护' : ''].filter(Boolean).join(' · ')}</span>
        </div>
      </div>
    </section>
  );
};
