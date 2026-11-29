import React, { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { toast } from 'sonner';
import { useQueryClient } from '@tanstack/react-query';
import { EditorContent, useEditor, type Editor } from '@tiptap/react';
import { Dropcursor, UndoRedo } from '@tiptap/extensions';
import { Fragment, type Node as PMNode } from '@tiptap/pm/model';
import { TextSelection, type Transaction } from '@tiptap/pm/state';
import type { MemoryEditPayloadV43, MemoryEntry, MemoryIndex } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { sendOp, type OpResult } from './sendOp';
import { opWords } from './opWords';
import { restoreOp, undoOp, type Pool } from './memoryCenter';
import * as V from './memoryCanvas';
import {
  CanvasKeys, MemDoc, MemItem, MemSection, MemText, REFRESH, SYS,
  docJSON, eachItem, findItem, findSection, itemFrom, itemNode, metaOf, secFrom,
  type CanvasBus, type Found, type ItemMeta, type SecAttrs,
} from './canvasNodes';
import './memorycanvas.css';

/* 记忆画布（T1000，方案 A）：设置里「记忆 → 规矩与资料」整页是一篇文档（B3 起按页面范围画：设置里 scope='global' 画全局和话题，
   专项页「记忆」页签 scope='p:<专项>' 只画那个专项；挪到画布外的去处单独存一处、从画布上拿掉、给一个能撤销的提示）。点哪改哪、回车新加、退格删空、跨条选删、粘贴拆条、拖把手换节
   （必带 ↔ 按需 ↔ 专项）、⌘Z；停笔约 1.2 秒或失焦自动存（组字中、超字数的不存），⌘S 立即存，一次存成一个 memory_edit batch
   （Covey 先全量校验、逐条乐观锁，一处不行整批不存；整批一个撤销码）。后台新学的、别处改的并进来不盖掉正在打的字，撞了就标出来让你选。
   纯函数在 memoryCanvas.ts，编辑器零件在 canvasNodes.ts。 */

export type SavePhase = 'idle' | 'dirty' | 'saving' | 'saved' | 'failed';
export interface SaveState {
  phase: SavePhase;
  /** 状态条上的一句 */
  text: string;
  changed: number;
  /** 能点「保存」（有能发的改动） */
  canSave: boolean;
  /** 能点「撤销」（刚存的那一批） */
  canUndo: boolean;
}
export interface CanvasHandle {
  /** 滚到短码那一条并短暂高亮（收着的节、组先打开）；不在画布上返回 false */
  reveal: (code: string) => boolean;
  /** 在这一组（global、p:<专项>、topics）或这一节末尾新起一行，光标落过去 */
  addLine: (where?: string) => void;
  openGroup: (key: string) => void;
  save: () => void;
  revert: () => void;
  undo: () => void;
}
interface Props {
  pool: Pool;
  /** 有的记忆键新版本还在路上、pool 里是上一版：先不并（不然刚记的会被当成别处删了） */
  stale?: boolean;
  index: MemoryIndex;
  order: string[];
  updated: Record<string, number>;
  /** 搜索时画布藏起来（不卸掉：没存的字和 ⌘Z 都还在） */
  hidden: boolean;
  onState: (s: SaveState) => void;
  /** 画哪些（B3）：global 设置里的「记忆」、p:<专项> 专项页的「记忆」页签；不给是旧的全部摊开 */
  scope?: V.CanvasScope;
  /** 「挪到别的专项…」「挪进专项…」还能挪去的专项（快照里的，还没有记忆的也算）：index.scopes 里没有的补上 */
  projects?: { key: string; title: string }[];
}
interface Menu {
  id: string;
  x: number;
  y: number;
  /** 打开的是二级菜单（挪到别的专项…） */
  sub?: boolean;
}
const AUTOSAVE_MS = 1200;
const SAVED_MS = 5000;
const SENT_STALE_MS = 60_000;
const failWords = (r: OpResult): string => opWords(r.phase === 'timeout' ? 'timeout' : r.phase, r.message);
const groupOfSid = (sid: string): string => (sid.startsWith('g:') ? 'global' : sid.startsWith('t:') ? 'topics' : sid.slice(0, sid.lastIndexOf(':')));
const ruleSid = (where: string): string => (where === 'global' ? 'g:rule' : where === 'topics' ? 't:rule' : where.startsWith('p:') && where.split(':').length === 2 ? `${where}:rule` : where);

export const MemoryCanvas = forwardRef<CanvasHandle, Props>(({ pool: whole, stale = false, index, order, updated, hidden, onState, scope = 'all', projects }, ref) => {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const limit: number = V.limitOf(index);
  const max: number = V.batchMax(index);
  const [menu, setMenu] = useState<Menu | null>(null);
  const [extra, setExtra] = useState<Record<string, string>>({});
  // 画布只看这个范围的条目：并快照、比改动都按它（范围外的条目既不画，也不会被当成在页面上删掉了）
  const pool: Pool = useMemo(() => V.scopePool(whole, scope), [whole, scope]);
  const groups: V.CanvasGroup[] = useMemo(() => V.buildCanvas(pool, order, updated, extra, scope), [pool, order, updated, extra, scope]);
  const groupsRef = useRef<V.CanvasGroup[]>(groups);
  groupsRef.current = groups;
  const poolRef = useRef<Pool>(pool);
  poolRef.current = pool;
  const baseline = useRef<Map<string, V.CanvasItem>>(new Map());
  const parked = useRef<Map<string, V.CanvasItem[]>>(new Map());
  const server = useRef<Map<string, MemoryEntry>>(new Map());
  const inflight = useRef<{ op: string; again: boolean } | null>(null);
  const last = useRef<{ tokens: string[]; at: number; message: string } | null>(null);
  const failed = useRef<string>('');
  const timer = useRef<number>(0);
  const savedTimer = useRef<number>(0);
  const lastOps = useRef<MemoryEditPayloadV43 | null>(null);
  /** 存出去、还没认回来的行（item id → 那一次存的样子）：期间在页面上删掉了，认回来时照样删（ghostPlan） */
  const outbox = useRef<Map<string, { sent: V.Sent; key: string; code: string }>>(new Map());
  const edRef = useRef<Editor | null>(null);
  const reported = useRef<string>('');
  /** 挪到画布外、还没在快照里见到它离开的条目 key：期间的快照里它还在，不放回来 */
  const away = useRef<Set<string>>(new Set());

  /* ---------- 页面交给编辑器的 ---------- */
  const sigOf = useCallback((g: string): string => {
    const grp: V.CanvasGroup | undefined = groupsRef.current.find((x) => x.key === g);
    return grp ? JSON.stringify([grp.shelf.map((e) => e.key + e.rev), V.groupCount(grp), grp.title]) : '';
  }, []);
  const bus = useRef<CanvasBus>({
    limit, baseline: baseline.current, parked: parked.current,
    shelf: () => [], groupCount: () => 0, act: () => undefined, section: () => undefined, restore: () => undefined, navigate: () => undefined,
  });

  /* ---------- 读画布：文档里的、收着的节里的 ---------- */
  const allItems = useCallback((): { it: V.CanvasItem; sid: string }[] => {
    const ed: Editor | null = edRef.current;
    const out: { it: V.CanvasItem; sid: string }[] = [];
    if (ed) eachItem(ed.state.doc, (x: Found) => void out.push({ it: itemFrom(x.node), sid: x.sec.sid }));
    for (const [sid, items] of parked.current) for (const it of items) out.push({ it, sid });
    return out;
  }, []);
  const diffNow = useCallback((): V.Diff => V.diff(allItems().map((x) => x.it), baseline.current, limit), [allItems, limit]);

  /* ---------- 状态条 ---------- */
  const report = useCallback((): void => {
    const d: V.Diff = diffNow();
    lastOps.current = d.ops.length ? V.batchOp(V.take(d, max || V.BIG_DELETE * 10).ops) : null;
    const saving: boolean = !!inflight.current;
    const recent = last.current && Date.now() - last.current.at < SAVED_MS ? last.current : null;
    let s: SaveState;
    if (saving) s = { phase: 'saving', text: '保存中…', changed: d.changed, canSave: false, canUndo: false };
    else if (failed.current && d.changed) s = { phase: 'failed', text: `没存上：${failed.current}`, changed: d.changed, canSave: d.ops.length > 0, canUndo: false };
    else if (d.changed) {
      const why: string = d.blocked.length ? ` · ${V.BLOCK_WORDS[d.blocked[0].why]}` : '';
      s = { phase: 'dirty', text: `${V.unsavedWords(d)}${why}`, changed: d.changed, canSave: d.ops.length > 0, canUndo: false };
    } else if (recent) s = { phase: 'saved', text: recent.message || '已保存', changed: 0, canSave: false, canUndo: true };
    else s = { phase: 'idle', text: '', changed: 0, canSave: false, canUndo: false };
    const sig: string = JSON.stringify(s);
    if (sig === reported.current) return;
    reported.current = sig;
    onState(s);
  }, [diffNow, max, onState]);
  const refresh = useCallback((): void => {
    const ed: Editor | null = edRef.current;
    if (ed && !ed.isDestroyed) ed.view.dispatch(ed.state.tr.setMeta(REFRESH, true).setMeta('addToHistory', false));
    report();
  }, [report]);

  /* ---------- 改属性（存出去的标记、冲突）：不进 ⌘Z ---------- */
  const sys = (ed: Editor): Transaction => ed.state.tr.setMeta(SYS, true).setMeta('addToHistory', false);
  const patchItems = useCallback((f: (it: V.CanvasItem, sid: string) => V.CanvasItem | null): void => {
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    const tr: Transaction = sys(ed);
    eachItem(ed.state.doc, (x: Found) => {
      const it: V.CanvasItem = itemFrom(x.node);
      const next: V.CanvasItem | null = f(it, x.sec.sid);
      if (next) tr.setNodeMarkup(x.pos, undefined, { it: metaOf(next) });
    });
    for (const [sid, items] of parked.current) parked.current.set(sid, items.map((it) => f(it, sid) ?? it));
    if (tr.docChanged) ed.view.dispatch(tr);
  }, []);

  /* ---------- 节和组的开合 ---------- */
  const sectionModel = useCallback((sid: string): { g: V.CanvasGroup; s: V.CanvasSection; i: number } | null => {
    for (const g of groupsRef.current) {
      const i: number = g.sections.findIndex((s) => s.id === sid);
      if (i >= 0) return { g, s: g.sections[i], i };
    }
    return null;
  }, []);
  /** 文档里还没有这一节（刚有了条目的专项、话题的资料）：照数据补上这一节（和它的组） */
  const ensureSection = useCallback((tr: Transaction, sid: string, name = ''): boolean => {
    if (findSection(tr.doc, sid)) return true;
    let m = sectionModel(sid);
    if (!m && sid.startsWith('p:') && scope === 'all') {
      const pid: string = groupOfSid(sid).slice(2);
      const gs: V.CanvasGroup[] = V.buildCanvas(poolRef.current, order, updated, { ...extra, [pid]: name || poolRef.current.projects[pid] || '专项' });
      const g: V.CanvasGroup | undefined = gs.find((x) => x.key === `p:${pid}`);
      const i: number = g ? g.sections.findIndex((s) => s.id === sid) : -1;
      if (g && i >= 0) m = { g, s: g.sections[i], i };
      if (!poolRef.current.projects[pid]) setExtra((x) => ({ ...x, [pid]: name || '专项' }));
    }
    if (!m) return false;
    const { g } = m;
    const schema = tr.doc.type.schema;
    // 插在这一组里排在它前面、文档里已经有的最后一节后面；组不在就插在最后一个专项组后面（话题组在最后）
    let at = -1;
    for (let k = m.i - 1; k >= 0 && at < 0; k -= 1) {
      const f = findSection(tr.doc, g.sections[k].id);
      if (f) at = f.pos + f.node.nodeSize;
    }
    const make = (s: V.CanvasSection, first: boolean, lastOne: boolean): PMNode =>
      schema.nodes.memSection.create({ sid: s.id, group: g.key, gkind: g.kind, kind: s.kind, place: s.place, said: s.said, title: s.title, hint: s.hint, open: true, gopen: true,
        ghead: first ? g.title : '', last: lastOne, sig: sigOf(g.key) } satisfies SecAttrs, Fragment.empty);
    if (at >= 0) {
      tr.insert(at, make(m.s, false, true));
    } else {
      let end = 0;
      tr.doc.forEach((n: PMNode, off: number) => {
        const a: SecAttrs = secFrom(n);
        if (a.gkind !== 'topics' || g.kind === 'topics') end = off + n.nodeSize;
      });
      const nodes: PMNode[] = g.sections.map((s, k) => make(s, k === 0, k === g.sections.length - 1));
      tr.insert(end, nodes);
    }
    // 组里谁是第一节、最后一节重新标一遍
    const seen = new Map<string, number[]>();
    tr.doc.forEach((n: PMNode, off: number) => seen.set(secFrom(n).group, [...(seen.get(secFrom(n).group) ?? []), off]));
    for (const [grp, list] of seen) {
      list.forEach((off: number, k: number) => {
        const n: PMNode | null = tr.doc.nodeAt(off);
        if (!n) return;
        const a: SecAttrs = secFrom(n);
        const gt: string = groupsRef.current.find((x) => x.key === grp)?.title ?? (k === 0 ? a.ghead : '');
        const want = { ...a, ghead: k === 0 ? (a.ghead || gt) : '', last: k === list.length - 1 };
        if (want.ghead !== a.ghead || want.last !== a.last) tr.setNodeMarkup(off, undefined, want);
      });
    }
    return true;
  }, [extra, order, scope, sectionModel, sigOf, updated]);
  const setOpen = useCallback((tr: Transaction, sid: string, open: { s?: boolean; g?: boolean }): void => {
    const f = findSection(tr.doc, sid);
    if (!f) return;
    const a: SecAttrs = secFrom(f.node);
    const nextS: boolean = open.s ?? a.open;
    const nextG: boolean = open.g ?? a.gopen;
    const shown: boolean = a.open && a.gopen;
    const show: boolean = nextS && nextG;
    if (shown && !show) {
      const items: V.CanvasItem[] = [];
      f.node.forEach((n: PMNode) => void items.push(itemFrom(n)));
      parked.current.set(sid, [...items, ...(parked.current.get(sid) ?? [])]);
      tr.replaceWith(f.pos + 1, f.pos + 1 + f.node.content.size, Fragment.empty);
    } else if (!shown && show) {
      const items: V.CanvasItem[] = parked.current.get(sid) ?? [];
      parked.current.delete(sid);
      if (items.length) tr.insert(f.pos + 1 + f.node.content.size, items.map((it) => itemNode(tr.doc.type.schema, it)));
    }
    const g = findSection(tr.doc, sid);
    if (g) tr.setNodeMarkup(g.pos, undefined, { ...secFrom(g.node), open: nextS, gopen: nextG });
  }, []);
  const toggleGroup = useCallback((key: string, open?: boolean): void => {
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    const tr: Transaction = sys(ed);
    const sids: string[] = [];
    let now = true;
    ed.state.doc.forEach((n: PMNode) => {
      const a: SecAttrs = secFrom(n);
      if (a.group === key) {
        sids.push(a.sid);
        now = a.gopen;
      }
    });
    const want: boolean = open ?? !now;
    if (want === now && open !== undefined) return;
    for (const sid of sids) setOpen(tr, sid, { g: want });
    ed.view.dispatch(tr);
  }, [setOpen]);

  /* ---------- 存 ---------- */
  const markSent = useCallback((ids: string[], ops: V.Diff['ops'], op: string): void => {
    const byId = new Map<string, number>(ids.map((id, i) => [id, i]));
    const stamp = (it: V.CanvasItem): V.CanvasItem | null => {
      const i: number | undefined = byId.get(it.id);
      if (i === undefined) return null;
      const sent: V.Sent = { op, action: ops[i].action, text: V.clean(it.text), kind: it.kind, place: V.placeKey(it.place), at: Date.now() };
      outbox.current.set(it.id, { sent, key: it.key, code: it.code });
      return { ...it, sent };
    };
    patchItems(stamp);
    ops.forEach((o, i) => {
      if (o.action !== 'void' || !o.key) return;
      const b: V.CanvasItem | undefined = baseline.current.get(o.key);
      if (b && b.id === ids[i]) baseline.current.set(o.key, { ...b, sent: { op, action: 'void', text: '', kind: b.kind, place: b.bplace, at: Date.now() } });
    });
  }, [patchItems]);
  const clearSent = useCallback((op: string | null): void => {
    for (const [id, o] of outbox.current) if (!op || o.sent.op === op) outbox.current.delete(id);
    patchItems((it) => (it.sent && (!op || it.sent.op === op) ? { ...it, sent: undefined } : null));
    for (const [k, b] of baseline.current) if (b.sent && (!op || b.sent.op === op)) baseline.current.set(k, { ...b, sent: undefined });
  }, [patchItems]);
  const post = useCallback(async (payload: MemoryEditPayloadV43, op: string): Promise<OpResult> => {
    const r: OpResult = await sendOp({ op_id: op, kind: 'memory_edit', payload: payload as unknown as Record<string, unknown> }, qc);
    if (r.settled) await r.settled;
    return r;
  }, [qc]);
  const markCode = useCallback((message: string): void => {
    const code: string = V.codeInWords(message);
    if (!code) return;
    patchItems((it) => (it.code === code && !it.conflict ? { ...it, conflict: 'changed', theirs: server.current.get(it.key) ? V.displayText(server.current.get(it.key) as MemoryEntry) : '' } : null));
  }, [patchItems]);

  const save = useCallback(async (manual: boolean): Promise<void> => {
    window.clearTimeout(timer.current);
    const ed: Editor | null = edRef.current;
    if (!ed || ed.isDestroyed) return;
    if (inflight.current) {
      inflight.current.again = true;
      return;
    }
    if (ed.view.composing) return;
    const d: V.Diff = diffNow();
    if (!d.ops.length) return report();
    if (!manual && d.voids >= V.BIG_DELETE) return report();
    const { ops, ids } = V.take(d, max || d.ops.length);
    const op: string = newOpId();
    inflight.current = { op, again: false };
    failed.current = '';
    markSent(ids, ops, op);
    report();
    let ok = true;
    let message = '';
    const tokens: string[] = [];
    if (max) {
      const r: OpResult = await post(V.batchOp(ops), op);
      ok = r.phase === 'done';
      message = ok ? r.message : failWords(r);
      if (ok) tokens.push(V.tokenOf(op));
      else if (r.phase === 'failed') markCode(r.message);
      if (r.phase === 'timeout') ok = true; // 还在发件箱里：等快照里见到回音（见到了就绑上），不重发
    } else {
      // 旧 Covey 没有 batch：一处一处发，哪一处没成就停下
      for (const p of V.serialOps(ops)) {
        const sub: string = newOpId();
        const r: OpResult = await post(p, sub);
        if (r.phase !== 'done') {
          ok = false;
          message = failWords(r);
          break;
        }
        tokens.push(V.tokenOf(sub));
        message = r.message;
      }
      clearSent(op); // 一条条发的没有一个撤销码对得上：等快照按字并回来
    }
    if (ok) {
      if (tokens.length) {
        last.current = { tokens, at: Date.now(), message: message.startsWith('已') ? message : '已保存' };
        window.clearTimeout(savedTimer.current);
        savedTimer.current = window.setTimeout(() => report(), SAVED_MS + 50);
      }
    } else {
      clearSent(op);
      failed.current = message;
    }
    const again: boolean = inflight.current?.again ?? false;
    inflight.current = null;
    report();
    if (again || (ok && diffNow().ops.length)) timer.current = window.setTimeout(() => void save(false), 300);
  }, [clearSent, diffNow, markCode, markSent, max, post, report]);
  const schedule = useCallback((): void => {
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => void save(false), AUTOSAVE_MS);
  }, [save]);
  const saveRef = useRef(save);
  saveRef.current = save;

  /* ---------- 并快照 ---------- */
  const merge = useCallback((): void => {
    const ed: Editor | null = edRef.current;
    if (!ed || ed.isDestroyed) return;
    const p: Pool = poolRef.current;
    server.current = new Map(p.entries.map((e) => [e.key, e]));
    const items = allItems();
    // 存出去还没认回来、期间又删掉的行：服务端那条认出来就记进基线（不在页面上，下一次存就删掉它）
    const here = new Set<string>(items.map((x) => x.it.id));
    for (const id of [...outbox.current.keys()]) if (here.has(id) && !items.find((x) => x.it.id === id)?.it.sent) outbox.current.delete(id);
    const ghosts = [...outbox.current.entries()].filter(([id]) => !here.has(id));
    if (ghosts.length) {
      const onPage = new Set<string>(items.map((x) => x.it.key).filter(Boolean));
      const g = V.ghostPlan(ghosts.map(([, o]) => o), p.entries, onPage, p);
      for (const k of g.drop) baseline.current.delete(k);
      for (const it of g.set) baseline.current.set(it.key, it);
      for (const i of g.done) outbox.current.delete(ghosts[i][0]);
    }
    // 挪到画布外的：快照里已经没有了就不用再挡；还在（回音还没到）的不放回来
    for (const k of [...away.current]) if (!server.current.has(k)) away.current.delete(k);
    const patches: V.Patch[] = V.mergePlan(items.map((x) => x.it), baseline.current, p.entries, p).filter((pt) => pt.t !== 'insert' || !away.current.has(pt.item.key));
    const tr: Transaction = sys(ed);
    const composing: string = ed.view.composing ? ((ed.state.selection.$head.parent.attrs.it as ItemMeta | null)?.id ?? '') : '';
    const schema = ed.schema;
    const setParked = (id: string, f: (it: V.CanvasItem) => V.CanvasItem | null): boolean => {
      for (const [sid, list] of parked.current) {
        const i: number = list.findIndex((x) => x.id === id);
        if (i < 0) continue;
        const next: V.CanvasItem | null = f(list[i]);
        const copy = [...list];
        if (next) copy[i] = next;
        else copy.splice(i, 1);
        parked.current.set(sid, copy);
        return true;
      }
      return false;
    };
    const putEnd = (sid: string, it: V.CanvasItem): void => {
      if (!ensureSection(tr, sid)) return;
      const f = findSection(tr.doc, sid);
      if (!f) return;
      const a: SecAttrs = secFrom(f.node);
      if (!a.open || !a.gopen) parked.current.set(sid, [...(parked.current.get(sid) ?? []), it]);
      else tr.insert(f.pos + 1 + f.node.content.size, itemNode(schema, it));
    };
    for (const pt of patches) {
      if (pt.t === 'insert') {
        putEnd(pt.section, pt.item);
        baseline.current.set(pt.item.key, pt.item);
        continue;
      }
      if (pt.id === composing && (pt.t === 'update' || pt.t === 'drop' || pt.t === 'remove')) continue; // 组字中：等打完再并
      const f: Found | null = findItem(tr.doc, pt.id);
      const cur: V.CanvasItem | null = f ? itemFrom(f.node) : (() => {
        for (const list of parked.current.values()) for (const x of list) if (x.id === pt.id) return x;
        return null;
      })();
      if (!cur) continue;
      if (pt.t === 'update') {
        baseline.current.set(pt.item.key, pt.item);
        if (f && f.sec.sid !== pt.section) {
          tr.delete(f.pos, f.pos + f.node.nodeSize);
          putEnd(pt.section, pt.item);
        } else if (f) {
          tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(schema, pt.item));
        } else if (!setParked(pt.id, () => pt.item)) putEnd(pt.section, pt.item);
      } else if (pt.t === 'remove' || pt.t === 'drop') {
        if (cur.key) baseline.current.delete(cur.key);
        if (f) tr.delete(f.pos, f.pos + f.node.nodeSize);
        else setParked(pt.id, () => null);
      } else if (pt.t === 'bind') {
        if (cur.key && cur.key !== pt.item.key) baseline.current.delete(cur.key);
        baseline.current.set(pt.item.key, { ...pt.item, text: pt.item.base });
        const next: V.CanvasItem = { ...pt.item, text: cur.text };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(next) });
        else setParked(pt.id, () => next);
      } else if (pt.t === 'conflict') {
        const next: V.CanvasItem = { ...cur, conflict: pt.kind, theirs: pt.theirs };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(next) });
        else setParked(pt.id, () => next);
      } else if (pt.t === 'unbind') {
        if (cur.key) baseline.current.delete(cur.key);
        const blank: V.CanvasItem = { ...V.blankItem({ kind: cur.kind, place: cur.place }), id: cur.id, text: cur.text };
        if (f) tr.setNodeMarkup(f.pos, undefined, { it: metaOf(blank) });
        else setParked(pt.id, () => blank);
      }
    }
    const onPage = new Set<string>(allItems().map((x) => x.it.key).filter(Boolean));
    for (const k of V.goneKeys(baseline.current, p.entries)) if (!onPage.has(k)) baseline.current.delete(k);
    // 组的已收起、条数变了：那一组的节重画
    tr.doc.forEach((n: PMNode, off: number) => {
      const a: SecAttrs = secFrom(n);
      const sig: string = sigOf(a.group);
      if (sig !== a.sig) tr.setNodeMarkup(off, undefined, { ...a, sig });
    });
    if (tr.docChanged || patches.length) ed.view.dispatch(tr.setMeta(REFRESH, true));
    report();
  }, [allItems, ensureSection, report, sigOf]);
  const mergeRef = useRef(merge);
  mergeRef.current = merge;

  /* ---------- 一条上的操作 ---------- */
  const flash = useCallback((id: string): void => {
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    window.requestAnimationFrame(() => {
      const f: Found | null = findItem(ed.state.doc, id);
      const dom = f ? (ed.view.nodeDOM(f.pos) as HTMLElement | null) : null;
      if (!dom) return;
      dom.scrollIntoView({ block: 'center', behavior: 'smooth' });
      dom.classList.add('flash');
      window.setTimeout(() => dom.classList.remove('flash'), 2200);
    });
  }, []);
  /** 放回一节末尾（收着的节放进 parked）：挪走没成时用 */
  const putBack = useCallback((sid: string, it: V.CanvasItem): void => {
    const ed: Editor | null = edRef.current;
    if (!ed || ed.isDestroyed) return;
    const tr: Transaction = sys(ed);
    const s = findSection(tr.doc, sid);
    if (!s) return;
    const a: SecAttrs = secFrom(s.node);
    if (!a.open || !a.gopen) parked.current.set(sid, [...(parked.current.get(sid) ?? []), it]);
    else tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, it));
    ed.view.dispatch(tr.setMeta(REFRESH, true));
  }, []);
  /** 挪到画布外（提到全局、挪到别的专项、挪进专项）：这一处单独存（和画布上别的改动分开），先从画布上拿掉；存成了给一个能撤销的提示，
   *  没成就放回原来那一节 */
  const awayMove = useCallback(async (id: string, dest: V.Dest): Promise<void> => {
    const ed: Editor | null = edRef.current;
    if (!ed || ed.isDestroyed) return;
    const f: Found | null = findItem(ed.state.doc, id);
    if (!f) return;
    const it: V.CanvasItem = itemFrom(f.node);
    const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
    const d: V.Diff = V.awayPlan(it, b, dest, limit);
    if (d.blocked.length) {
      toast(V.BLOCK_WORDS[d.blocked[0].why]);
      return;
    }
    const sid: string = f.sec.sid;
    ed.view.dispatch(sys(ed).delete(f.pos, f.pos + f.node.nodeSize).setMeta(REFRESH, true));
    if (it.key) {
      baseline.current.delete(it.key);
      away.current.add(it.key);
    }
    report();
    if (!d.ops.length) return; // 还没写字的空行：拿掉就完
    const where: string = V.awayWord(dest);
    const tokens: string[] = [];
    let phase: OpResult['phase'] = 'done';
    let message = '';
    if (max) {
      const op: string = newOpId();
      const r: OpResult = await post(V.batchOp(d.ops), op);
      phase = r.phase;
      message = failWords(r);
      if (r.phase === 'done') tokens.push(V.tokenOf(op));
    } else {
      for (const p of V.serialOps(d.ops)) {
        const sub: string = newOpId();
        const r: OpResult = await post(p, sub);
        if (r.phase !== 'done') {
          phase = r.phase;
          message = failWords(r);
          break;
        }
        tokens.push(V.tokenOf(sub));
      }
    }
    if (phase === 'timeout') {
      // 还在发件箱里：先不放回；一分钟后还没见它离开就不再挡（那时快照里还有它就照常并回来）
      toast(message);
      window.setTimeout(() => {
        if (it.key) away.current.delete(it.key);
        mergeRef.current();
      }, SENT_STALE_MS);
      return;
    }
    if (phase !== 'done') {
      if (it.key) {
        away.current.delete(it.key);
        if (b) baseline.current.set(it.key, b);
      }
      putBack(sid, it);
      report();
      toast.error(`没挪成：${message}`);
      return;
    }
    const undo = (): void => {
      if (it.key) away.current.delete(it.key);
      void (async () => {
        for (const t of [...tokens].reverse()) {
          const r: OpResult = await post(undoOp(t), newOpId());
          if (r.phase !== 'done') {
            toast.error(`没撤销成：${failWords(r)}`);
            return;
          }
        }
        toast.success('已撤销，放回原处了');
      })();
    };
    toast.success(`已挪到${where}`, tokens.length ? { action: { label: '撤销', onClick: undo }, duration: 8000 } : undefined);
  }, [limit, max, post, putBack, report]);
  const moveTo = useCallback((id: string, dest: V.Dest): void => {
    if (dest.away) {
      void awayMove(id, dest);
      return;
    }
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    const pre: Transaction = sys(ed);
    const name: string = /专项「(.+?)」/u.exec(dest.label)?.[1] ?? '';
    ensureSection(pre, dest.section, name);
    setOpen(pre, dest.section, { s: true, g: true });
    if (pre.docChanged) ed.view.dispatch(pre);
    const f: Found | null = findItem(ed.state.doc, id);
    const target = findSection(ed.state.doc, dest.section);
    if (!f || !target) return;
    if (f.sec.sid === dest.section && (!dest.place || V.placeKey(dest.place) === V.placeKey(itemFrom(f.node).place))) return;
    const it: V.CanvasItem = { ...itemFrom(f.node), ...(dest.place ? { place: dest.place } : {}) };
    const tr: Transaction = ed.state.tr;
    tr.delete(f.pos, f.pos + f.node.nodeSize);
    const t2 = findSection(tr.doc, dest.section);
    if (!t2) return;
    tr.insert(t2.pos + 1 + t2.node.content.size, itemNode(ed.schema, it));
    ed.view.dispatch(tr);
    flash(id);
  }, [awayMove, ensureSection, flash, setOpen]);
  const act = useCallback((id: string, what: string, el: HTMLElement): void => {
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    const f: Found | null = findItem(ed.state.doc, id);
    if (!f) return;
    const it: V.CanvasItem = itemFrom(f.node);
    if (what === 'del') {
      ed.view.dispatch(ed.state.tr.delete(f.pos, f.pos + f.node.nodeSize));
      return;
    }
    if (what === 'move') {
      const r: DOMRect = el.getBoundingClientRect();
      setMenu({ id, x: r.left, y: r.bottom + 4 });
      return;
    }
    if (what === 'confirm') {
      ed.view.dispatch(ed.state.tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...it, confirm: true }) }));
      return;
    }
    const e: MemoryEntry | undefined = server.current.get(it.key);
    const tr: Transaction = sys(ed);
    if (what === 'mine' && e) {
      // 用我的：基线换成那边现在的样子，字留着，存的时候带新的版本覆盖过去
      const fresh: V.CanvasItem = V.itemOf(e, poolRef.current);
      baseline.current.set(it.key, fresh);
      tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...it, rev: fresh.rev, conflict: undefined, theirs: undefined }) });
    } else if (what === 'theirs' && e) {
      const fresh: V.CanvasItem = { ...V.itemOf(e, poolRef.current), id: it.id };
      baseline.current.set(it.key, fresh);
      tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(ed.schema, fresh));
    } else if (what === 'keepnew') {
      baseline.current.delete(it.key);
      tr.setNodeMarkup(f.pos, undefined, { it: metaOf({ ...V.blankItem({ kind: it.kind, place: it.place }), id: it.id, text: it.text }) });
    } else if (what === 'drop') {
      baseline.current.delete(it.key);
      tr.delete(f.pos, f.pos + f.node.nodeSize);
    } else return;
    ed.view.dispatch(tr);
    report();
    schedule();
  }, [report, schedule]);
  const addLine = useCallback((where = 'global'): void => {
    const ed: Editor | null = edRef.current;
    if (!ed) return;
    const sid: string = ruleSid(where);
    const pre: Transaction = sys(ed);
    if (!ensureSection(pre, sid)) return;
    setOpen(pre, sid, { s: true, g: true });
    if (pre.docChanged) ed.view.dispatch(pre);
    const sec = findSection(ed.state.doc, sid);
    if (!sec) return;
    const a: SecAttrs = secFrom(sec.node);
    const lastItem: PMNode | null = sec.node.lastChild;
    if (a.place === null && !lastItem) {
      toast('话题一节还没有条目：在话题里说一句“以后……”就会记进来');
      return;
    }
    const end: number = sec.pos + 1 + sec.node.content.size;
    const tr: Transaction = ed.state.tr;
    if (lastItem && !lastItem.content.size && !(lastItem.attrs.it as ItemMeta | null)?.key) {
      tr.setSelection(TextSelection.create(tr.doc, end - 1));
    } else {
      const near: V.CanvasItem | null = lastItem ? itemFrom(lastItem) : null;
      tr.insert(end, itemNode(ed.schema, V.blankItem({ kind: a.kind, place: a.place }, near)));
      tr.setSelection(TextSelection.create(tr.doc, end + 1));
    }
    ed.view.dispatch(tr.scrollIntoView());
    ed.view.focus();
  }, [ensureSection, setOpen]);
  const restore = useCallback((key: string, el: HTMLElement): void => {
    const e: MemoryEntry | undefined = server.current.get(key) ?? poolRef.current.entries.find((x) => x.key === key);
    if (!e) return;
    (el as HTMLButtonElement).disabled = true;
    void post(restoreOp(e), newOpId()).then((r: OpResult) => {
      if (r.phase === 'done') toast.success(r.message || '已放回');
      else {
        (el as HTMLButtonElement).disabled = false;
        toast.error(`没放回：${failWords(r)}`);
      }
    });
  }, [post]);
  bus.current = {
    limit, baseline: baseline.current, parked: parked.current,
    shelf: (g: string) => groupsRef.current.find((x) => x.key === g)?.shelf ?? [],
    groupCount: (g: string) => {
      const grp = groupsRef.current.find((x) => x.key === g);
      return grp ? V.groupCount(grp) : 0;
    },
    act,
    section: (sid: string, what: 'toggle' | 'add' | 'group') => {
      const ed: Editor | null = edRef.current;
      if (!ed) return;
      if (what === 'group') {
        const f = findSection(ed.state.doc, sid);
        if (f) toggleGroup(secFrom(f.node).group);
        return;
      }
      if (what === 'add') return addLine(sid);
      const tr: Transaction = sys(ed);
      const f = findSection(ed.state.doc, sid);
      if (!f) return;
      setOpen(tr, sid, { s: !secFrom(f.node).open });
      ed.view.dispatch(tr);
    },
    restore,
    navigate: (to: string) => navigate(to),
  };

  /* ---------- 编辑器 ---------- */
  const initial = useMemo(() => {
    const open = (g: V.CanvasGroup, s: V.CanvasSection) => ({ g: g.open, s: s.open });
    for (const g of groups) {
      for (const s of g.sections) {
        for (const it of s.items) baseline.current.set(it.key, it);
        if (!(g.open && s.open)) parked.current.set(s.id, s.items);
      }
    }
    server.current = new Map(pool.entries.map((e) => [e.key, e]));
    return docJSON(groups, open, sigOf);
    // 只在第一次画：之后的变化都按 mergePlan 并进来
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const refuseDrop = useCallback((why: string) => toast(why), []);
  const editor: Editor | null = useEditor({
    extensions: [
      MemDoc, MemText, MemSection.configure({ bus }), MemItem.configure({ bus }), CanvasKeys.configure({ bus, refuseDrop }),
      UndoRedo.configure({ depth: 200 }), Dropcursor.configure({ class: 'mcv-drop', width: 2 }),
    ],
    content: initial,
    immediatelyRender: true,
    shouldRerenderOnTransaction: false,
    editorProps: { attributes: { class: 'mcv-doc', 'aria-label': '规矩与资料', spellcheck: 'false', 'data-testid': 'memory-canvas' } },
    onUpdate: ({ transaction }) => {
      if (transaction.getMeta(SYS)) return;
      failed.current = '';
      report();
      if (!edRef.current?.view.composing) schedule();
    },
    onBlur: () => {
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => void saveRef.current(false), 150);
    },
  });
  edRef.current = editor;

  // 组字（中文输入法）结束后再算要不要存
  useEffect(() => {
    if (!editor) return;
    const dom: HTMLElement = editor.view.dom;
    const end = (): void => {
      report();
      schedule();
    };
    dom.addEventListener('compositionend', end);
    return () => dom.removeEventListener('compositionend', end);
  }, [editor, report, schedule]);
  // 新快照：并进来（第一次画已经是它了）
  // 页面每画一次 pool 都是新的：按条目和名字的签名判断有没有变
  const poolSig: string = useMemo(() => JSON.stringify([pool.entries.map((e) => `${e.key}:${e.rev}:${e.status}`), pool.projects, Object.keys(pool.topics).length]), [pool]);
  const firstSig = useRef<string>(poolSig);
  useEffect(() => {
    if (stale || poolSig === firstSig.current) return;
    firstSig.current = poolSig;
    merge();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [poolSig, stale]);
  // 存出去很久没见到回音的：不再等（之后照常比改动；改的带着旧版本发出去会被 Covey 拦下，标成冲突）
  useEffect(() => {
    const t = window.setInterval(() => {
      const old: number = Date.now() - SENT_STALE_MS;
      let stale = false;
      for (const { it } of allItems()) if (it.sent && it.sent.at < old) stale = true;
      for (const b of baseline.current.values()) if (b.sent && b.sent.at < old) stale = true;
      for (const [id, o] of outbox.current) if (o.sent.at < old) outbox.current.delete(id);
      if (stale && !inflight.current) {
        patchItems((it) => (it.sent && it.sent.at < old ? { ...it, sent: undefined } : null));
        for (const [k, b] of baseline.current) if (b.sent && b.sent.at < old) baseline.current.set(k, { ...b, sent: undefined });
        refresh();
      }
    }, 15_000);
    return () => window.clearInterval(t);
  }, [allItems, patchItems, refresh]);
  // ⌘S / Ctrl+S 立即存；离开页面前有没存的：浏览器先问一句，同时把能存的发出去
  useEffect(() => {
    const key = (e: KeyboardEvent): void => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 's' && !hidden) {
        e.preventDefault();
        void saveRef.current(true);
      }
    };
    const leave = (e: BeforeUnloadEvent): void => {
      if (!lastOps.current && !inflight.current) return;
      void saveRef.current(true);
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('keydown', key);
    window.addEventListener('beforeunload', leave);
    return () => {
      window.removeEventListener('keydown', key);
      window.removeEventListener('beforeunload', leave);
    };
  }, [hidden]);
  // 切到设置的别的分类（卸掉画布）前：没存的照样发出去
  useEffect(() => () => {
    window.clearTimeout(timer.current);
    window.clearTimeout(savedTimer.current);
    const p: MemoryEditPayloadV43 | null = lastOps.current;
    if (p && !inflight.current) {
      if (max) void sendOp({ op_id: newOpId(), kind: 'memory_edit', payload: p as unknown as Record<string, unknown> }, qc);
      else for (const s of V.serialOps(p.ops ?? [])) void sendOp({ op_id: newOpId(), kind: 'memory_edit', payload: s as unknown as Record<string, unknown> }, qc);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    report();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /* ---------- 对外 ---------- */
  useImperativeHandle(ref, () => ({
    reveal: (code: string): boolean => {
      const ed: Editor | null = edRef.current;
      if (!ed || !code) return false;
      const c: string = code.toUpperCase();
      let id = '';
      eachItem(ed.state.doc, (x: Found) => {
        const m = x.node.attrs.it as ItemMeta | null;
        if (m?.code.toUpperCase() === c) {
          id = m.id;
          return true;
        }
        return false;
      });
      if (!id) {
        for (const [sid, list] of parked.current) {
          const hit: V.CanvasItem | undefined = list.find((x) => x.code.toUpperCase() === c);
          if (!hit) continue;
          const tr: Transaction = sys(ed);
          setOpen(tr, sid, { s: true, g: true });
          ed.view.dispatch(tr);
          id = hit.id;
          break;
        }
      }
      if (!id) return false;
      flash(id);
      return true;
    },
    addLine,
    openGroup: (key: string) => toggleGroup(key, true),
    save: () => void saveRef.current(true),
    revert: () => {
      // 还原成 Covey 现在的样子：一步（⌘Z 能把你改的找回来）
      const ed: Editor | null = edRef.current;
      if (!ed) return;
      const tr: Transaction = ed.state.tr;
      const keep = new Set<string>();
      const dirty: { id: string; it: V.CanvasItem }[] = [];
      eachItem(ed.state.doc, (x: Found) => {
        const it: V.CanvasItem = itemFrom(x.node);
        if (it.key) keep.add(it.key);
        if (!it.sent && V.dirtyOf(it, it.key ? baseline.current.get(it.key) : undefined)) dirty.push({ id: it.id, it });
      });
      for (const { id, it } of dirty) {
        const f: Found | null = findItem(tr.doc, id);
        if (!f) continue;
        const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
        if (!b) {
          if (V.clean(it.text) || !it.key) tr.delete(f.pos, f.pos + f.node.nodeSize);
          continue;
        }
        const back: V.CanvasItem = { ...b, id: it.id, text: b.base, kind: b.bkind || it.kind, place: V.placeFromKey(b.bplace) ?? it.place, confirm: undefined, conflict: undefined, theirs: undefined };
        const sid: string = V.sectionOf({ scope: back.place.scope, project_key: back.place.project_key, kind: back.kind, said: back.said });
        if (f.sec.sid === sid) tr.replaceWith(f.pos, f.pos + f.node.nodeSize, itemNode(ed.schema, back));
        else {
          tr.delete(f.pos, f.pos + f.node.nodeSize);
          const s = findSection(tr.doc, sid);
          if (s) tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, back));
        }
      }
      for (const [k, b] of baseline.current) {
        if (keep.has(k) || b.sent || [...parked.current.values()].some((l) => l.some((x) => x.key === k))) continue;
        const back: V.CanvasItem = { ...b, text: b.base };
        const sid: string = V.sectionOf({ scope: back.place.scope, project_key: back.place.project_key, kind: back.bkind || back.kind, said: back.said });
        const s = findSection(tr.doc, sid);
        if (s && secFrom(s.node).open && secFrom(s.node).gopen) tr.insert(s.pos + 1 + s.node.content.size, itemNode(ed.schema, back));
      }
      for (const [sid, list] of parked.current) {
        parked.current.set(sid, list.flatMap((it) => {
          const b: V.CanvasItem | undefined = it.key ? baseline.current.get(it.key) : undefined;
          if (!b) return V.clean(it.text) ? [] : [it];
          return [{ ...it, text: b.base, kind: b.bkind || it.kind, confirm: undefined, conflict: undefined, theirs: undefined }];
        }));
      }
      failed.current = '';
      if (tr.docChanged) ed.view.dispatch(tr);
      report();
    },
    undo: () => {
      const l = last.current;
      if (!l) return;
      last.current = null;
      onState({ phase: 'saving', text: '撤销中…', changed: 0, canSave: false, canUndo: false });
      void (async () => {
        let message = '';
        for (const t of [...l.tokens].reverse()) {
          const r: OpResult = await post(undoOp(t), newOpId());
          if (r.phase !== 'done') {
            toast.error(`没撤销成：${failWords(r)}`);
            break;
          }
          message = r.message;
        }
        if (message) toast.success(message);
        report();
      })();
    },
  }), [addLine, flash, onState, post, report, setOpen, toggleGroup]);

  /* ---------- 挪到… ---------- */
  const menuItem: V.CanvasItem | null = useMemo(() => {
    if (!menu || !editor) return null;
    const f: Found | null = findItem(editor.state.doc, menu.id);
    return f ? itemFrom(f.node) : null;
  }, [menu, editor]);
  const scopes = useMemo(() => [...index.scopes, ...(projects ?? []).map((p) => ({ key: `p:${p.key}`, title: p.title }))], [index.scopes, projects]);
  const dests: V.Dest[] = useMemo(() => V.destinations(groups, scopes, pool, { scope, kind: menuItem?.kind }), [groups, scopes, pool, scope, menuItem?.kind]);
  const top: V.Dest[] = dests.filter((d) => !d.sub);
  const subs: V.Dest[] = dests.filter((d) => d.sub);
  useEffect(() => {
    if (!menu) return;
    const close = (e: Event): void => {
      if (e instanceof KeyboardEvent && e.key !== 'Escape') return;
      if ((e.type === 'mousedown' || e.type === 'scroll') && (e.target as HTMLElement).closest?.('.mcv-menu')) return;
      setMenu(null);
    };
    window.addEventListener('mousedown', close);
    window.addEventListener('keydown', close);
    window.addEventListener('scroll', close, true);
    return () => {
      window.removeEventListener('mousedown', close);
      window.removeEventListener('keydown', close);
      window.removeEventListener('scroll', close, true);
    };
  }, [menu]);
  const here: string = menuItem ? V.sectionOf({ scope: menuItem.place.scope, project_key: menuItem.place.project_key, kind: menuItem.kind, said: menuItem.said }) : '';

  return (
    <div className={`mcv${hidden ? ' hide' : ''}`} data-testid="memory-canvas-box">
      <EditorContent editor={editor} />
      {menu && menuItem
        ? createPortal(
            <div className="mcv-menu" role="menu" style={{ left: Math.max(8, Math.min(menu.x, window.innerWidth - 300)), top: Math.min(menu.y, window.innerHeight - 320) }} data-testid="memory-move-menu">
              {menu.sub ? (
                <>
                  <button type="button" className="mcv-menu-back" onClick={() => setMenu({ ...menu, sub: false })} data-testid="memory-move-back">‹ {V.subWord(scope)}</button>
                  {subs.length ? null : <div className="mcv-menu-h">还没有别的专项</div>}
                </>
              ) : <div className="mcv-menu-h">挪到…</div>}
              {(menu.sub ? subs : top).map((d: V.Dest) => {
                const on: boolean = d.section === here && (!d.place || V.placeKey(d.place) === V.placeKey(menuItem.place));
                return (
                  <button key={`${d.section}:${V.placeKey(d.place)}`} type="button" role="menuitem" className={on ? 'on' : ''} disabled={on}
                    onClick={() => {
                      setMenu(null);
                      moveTo(menu.id, d);
                    }}>
                    {d.label}
                  </button>
                );
              })}
              {!menu.sub && subs.length ? (
                <button type="button" role="menuitem" className="mcv-menu-sub" onClick={() => setMenu({ ...menu, sub: true })} data-testid="memory-move-sub">
                  {V.subWord(scope)}<span aria-hidden="true">›</span>
                </button>
              ) : null}
            </div>,
            document.querySelector('.cv') ?? document.body,
          )
        : null}
    </div>
  );
});
MemoryCanvas.displayName = 'MemoryCanvas';
