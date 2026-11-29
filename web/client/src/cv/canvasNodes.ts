/**
 * 记忆画布（T1000）的编辑器零件：TipTap / ProseMirror 的结构（doc → memSection 分节 → memItem 一条，一条里只有字），两种节点的
 * 画法（不用 React 的 NodeView：打字时只动这一行），和键位：回车在这一节新起一条（行首回车在上面插一条空的），空行退格删掉回到上一条
 * 末尾，跨几条选中后退格 / Delete / 剪切一次删掉（不跨条合并、不删分节），粘贴多行拆成几条，拖行首把手换一节，⌘Z / ⌘⇧Z 撤销重做
 * （UndoRedo）。分节由 Covey 的数据定，用户的编辑不能增删分节（filterTransaction），条目放进哪一节就跟着那一节的类别和去处
 * （appendTransaction，memoryCanvas.settleIn）。页面那边的事（存、并快照、菜单）经 CanvasBus 交给 MemoryCanvas.tsx。
 */
import { Extension, Node } from '@tiptap/core';
import { Fragment, type Node as PMNode, type Schema } from '@tiptap/pm/model';
import { NodeSelection, Plugin, PluginKey, Selection, TextSelection, type EditorState, type Transaction } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView, type NodeView } from '@tiptap/pm/view';
import type { MemoryEntry } from '@shared/api.interface';
import * as V from './memoryCanvas';

/** 页面交给编辑器的：基线、收着的节里的条目、已收起、点了什么 */
export interface CanvasBus {
  limit: number;
  baseline: Map<string, V.CanvasItem>;
  parked: Map<string, V.CanvasItem[]>;
  shelf: (group: string) => MemoryEntry[];
  groupCount: (group: string) => number;
  act: (id: string, act: string, el: HTMLElement) => void;
  section: (sid: string, act: 'toggle' | 'add' | 'group', el?: HTMLElement) => void;
  restore: (key: string, el: HTMLElement) => void;
  navigate: (to: string) => void;
}
/** 编辑器自己（并快照、开合、存出去打标记）发的改动：不进 ⌘Z，不受分节保护 */
export const SYS = 'mcv-sys';
export const REFRESH = 'mcv-refresh';

/** 一条的属性（CanvasItem 去掉字） */
export type ItemMeta = Omit<V.CanvasItem, 'text'>;
export interface SecAttrs {
  sid: string;
  group: string;
  gkind: V.CanvasGroup['kind'];
  kind: V.CanvasKind;
  place: V.Place | null;
  said: V.CanvasSection['said'];
  title: string;
  hint: string;
  open: boolean;
  gopen: boolean;
  /** 一组第一节画组名 */
  ghead: string;
  /** 一组最后一节画已收起 */
  last: boolean;
  /** 已收起、组里条数这些页面数据变了时换一下，让这一节重画 */
  sig: string;
}
export const metaOf = (it: V.CanvasItem): ItemMeta => {
  const { text: _t, ...meta } = it;
  return meta;
};
export const itemFrom = (node: PMNode): V.CanvasItem => ({ ...(node.attrs.it as ItemMeta), text: node.textContent });
export const secFrom = (node: PMNode): SecAttrs => node.attrs as SecAttrs;

/* ---------- DOM 小零件 ---------- */
const el = <K extends keyof HTMLElementTagNameMap>(tag: K, cls = '', text = ''): HTMLElementTagNameMap[K] => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
};
const button = (cls: string, text: string, act: string, label = ''): HTMLButtonElement => {
  const b = el('button', cls, text);
  b.type = 'button';
  b.dataset.act = act;
  if (label) b.setAttribute('aria-label', label);
  b.contentEditable = 'false';
  return b;
};
const chevron = (open: boolean): HTMLSpanElement => {
  const s = el('span', `mcv-chev${open ? ' open' : ''}`);
  s.setAttribute('aria-hidden', 'true');
  return s;
};

/* ---------- 一条 ---------- */
class ItemView implements NodeView {
  dom: HTMLElement;
  contentDOM: HTMLElement;
  private tags: HTMLElement;
  private hov: HTMLElement;
  private meta: HTMLElement;
  private sig = '';
  constructor(private node: PMNode, private view: EditorView, private getPos: () => number | undefined, private bus: { current: CanvasBus }) {
    this.dom = el('div', 'mcv-item');
    this.dom.dataset.testid = 'memory-item';
    const grip = el('span', 'mcv-grip');
    grip.draggable = true;
    grip.contentEditable = 'false';
    grip.dataset.drag = '1';
    grip.setAttribute('aria-hidden', 'true');
    grip.title = '拖到别的节，或点「挪到…」';
    const body = el('div', 'mcv-body');
    this.contentDOM = el('div', 'mcv-text');
    this.tags = el('span', 'mcv-tags');
    this.tags.contentEditable = 'false';
    body.append(this.contentDOM, this.tags);
    this.hov = el('span', 'mcv-hov');
    this.hov.contentEditable = 'false';
    this.meta = el('div', 'mcv-meta');
    this.meta.contentEditable = 'false';
    this.dom.append(grip, body, this.hov, this.meta);
    this.dom.addEventListener('click', this.click);
    this.dom.addEventListener('mousedown', this.keep);
    this.dom.addEventListener('dragstart', this.drag);
    this.render();
  }
  /** 点操作按钮不把焦点从编辑器挪走（不然操作行一收起，这一下就点空了） */
  private keep = (e: MouseEvent): void => {
    if ((e.target as HTMLElement).closest?.('[data-act]')) e.preventDefault();
  };
  private section(): SecAttrs | null {
    const pos: number | undefined = this.getPos();
    if (typeof pos !== 'number' || pos < 0 || pos > this.view.state.doc.content.size) return null;
    const parent: PMNode = this.view.state.doc.resolve(pos).parent;
    return parent.type.name === 'memSection' ? secFrom(parent) : null;
  }
  private render(): void {
    const it: V.CanvasItem = itemFrom(this.node);
    const meta = this.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    const sec: SecAttrs | null = this.section();
    const n: number = V.chars(V.clean(it.text));
    const limit: number = this.bus.current.limit;
    const tags: string[] = V.tagsOf(it, sec ?? undefined);
    const near: boolean = n >= Math.floor(limit * 0.9);
    const sig: string = JSON.stringify([tags, near ? n : -1, limit, meta.conflict ?? '', meta.theirs ?? '', meta.code, meta.originNumber, meta.at, meta.why, meta.quote, meta.said, meta.confirm, meta.key ? 1 : 0, sec?.said, meta.place.scope]);
    this.dom.dataset.id = meta.id;
    if (meta.code) this.dom.dataset.code = meta.code;
    else delete this.dom.dataset.code;
    this.contentDOM.dataset.ph = meta.key ? '（已清空，保存时将删除）' : sec?.place === null ? '输入新条目（归属上一条对应话题）…' : '输入新条目…';
    this.dom.classList.toggle('has-conflict', !!meta.conflict);
    this.dom.classList.toggle('is-other', meta.said !== 'owner');
    if (sig === this.sig) return;
    this.sig = sig;
    this.tags.replaceChildren(...tags.map((t: string) => el('span', 'mcv-tag short', t)));
    if (near) this.tags.append(el('span', `mcv-count short${n > limit ? ' over' : ''}`, `${n}/${limit}`));
    const from: string = V.fromLine(it);
    const link = (cls: string): HTMLElement | null => {
      if (!from) return null;
      if (!it.originTopic) return el('span', cls, from);
      const a = el('a', cls, from);
      a.href = `/topics/${encodeURIComponent(it.originTopic)}`;
      a.dataset.act = 'topic';
      a.contentEditable = 'false';
      return a;
    };
    // 悬停时行尾的微操作（电脑）：出处、挪到…、删
    const hl = link('mcv-from');
    this.hov.replaceChildren(...[hl, button('mcv-mini', '挪到…', 'move'), button('mcv-mini danger', '删', 'del', '删掉这一条')].filter((x): x is HTMLElement => !!x));
    // 光标在这一条时下面一行（手机也是）：为什么、原话、出处、操作；撞了时写清楚、让你选
    const parts: HTMLElement[] = [];
    if (meta.conflict === 'changed') {
      parts.push(el('span', 'mcv-warn', `别处刚改过这一条，现在是「${meta.theirs ?? ''}」`), button('mcv-mini', '用我的', 'mine'), button('mcv-mini', '用那边的', 'theirs'));
    } else if (meta.conflict === 'gone') {
      parts.push(el('span', 'mcv-warn', '这一条已经在别处删掉或挪走了'), button('mcv-mini', '另存成新的一条', 'keepnew'), button('mcv-mini', '丢掉我的改动', 'drop'));
    } else {
      const ml = link('mcv-from');
      if (ml) parts.push(ml);
      if (it.why) parts.push(el('span', 'mcv-why', `为什么：${it.why}`));
      const q: string = V.quoteShown(it);
      if (q) parts.push(el('span', 'mcv-why', `你的原话：“${q}”`));
      parts.push(button('mcv-mini', '挪到…', 'move'));
      if (meta.said !== 'owner' && meta.key && !meta.confirm) parts.push(button('mcv-mini', '确认是你定的', 'confirm'));
      parts.push(button('mcv-mini danger', '删', 'del', '删掉这一条'));
      if (meta.code) parts.push(el('span', 'mcv-code mono', meta.code));
    }
    this.meta.replaceChildren(...parts);
  }
  private click = (e: MouseEvent): void => {
    const t = (e.target as HTMLElement).closest<HTMLElement>('[data-act]');
    if (!t || !this.dom.contains(t)) return;
    e.preventDefault();
    e.stopPropagation();
    const meta = this.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    if (t.dataset.act === 'topic') this.bus.current.navigate(t.getAttribute('href') ?? '/');
    else this.bus.current.act(meta.id, t.dataset.act ?? '', t);
  };
  private drag = (e: DragEvent): void => {
    if (!(e.target as HTMLElement).closest?.('[data-drag]')) return;
    const pos: number | undefined = this.getPos();
    if (typeof pos !== 'number') return;
    // 先选中这一整条，ProseMirror 拖的就是这一条（不是里面选中的几个字）
    this.view.dispatch(this.view.state.tr.setSelection(NodeSelection.create(this.view.state.doc, pos)));
    e.dataTransfer?.setDragImage(this.dom, 16, 12);
  };
  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    this.node = node;
    this.render();
    return true;
  }
  stopEvent(e: Event): boolean {
    const t = e.target as HTMLElement | null;
    if (!t || t === this.dom) return false;
    if (t.closest?.('[data-drag]')) return e.type === 'mousedown' || e.type === 'click';
    return !!t.closest?.('.mcv-meta, .mcv-hov, .mcv-tags');
  }
  ignoreMutation(m: MutationRecord | { type: 'selection'; target: globalThis.Node }): boolean {
    if (m.type === 'selection') return false;
    return !this.contentDOM.contains(m.target as globalThis.Node);
  }
  destroy(): void {
    this.dom.removeEventListener('click', this.click);
    this.dom.removeEventListener('mousedown', this.keep);
    this.dom.removeEventListener('dragstart', this.drag);
  }
}

/* ---------- 一节 ---------- */
class SectionView implements NodeView {
  dom: HTMLElement;
  contentDOM: HTMLElement;
  private ghead: HTMLElement;
  private gbtn: HTMLButtonElement;
  private gchev: HTMLSpanElement;
  private gt: HTMLSpanElement;
  private gn: HTMLSpanElement;
  private shead: HTMLElement;
  private sbtn: HTMLButtonElement;
  private schev: HTMLSpanElement;
  private st: HTMLSpanElement;
  private hint: HTMLSpanElement;
  private foot: HTMLElement;
  private add: HTMLButtonElement;
  private shelf: HTMLElement;
  private shelfSig = '';
  constructor(private node: PMNode, private bus: { current: CanvasBus }) {
    this.dom = el('section', 'mcv-sec');
    this.dom.dataset.testid = 'memory-section';
    // 组名、节名、「＋ 记一条」都只建一次，之后只改字和属性：后台并快照时重画不会把正在点的按钮换掉（换掉了这一下就点空了）
    this.ghead = el('div', 'mcv-ghead');
    this.ghead.contentEditable = 'false';
    this.gbtn = button('mcv-gh', '', 'group');
    this.gchev = chevron(true);
    this.gt = el('span', 'mcv-gt');
    this.gn = el('span', 'mcv-gn');
    this.gbtn.append(this.gchev, this.gt, this.gn);
    this.shead = el('div', 'mcv-shead');
    this.shead.contentEditable = 'false';
    this.sbtn = button('mcv-sh', '', 'toggle');
    this.schev = chevron(true);
    this.st = el('span', 'mcv-st');
    this.hint = el('span', 'mcv-hint');
    this.sbtn.append(this.schev, this.st, this.hint);
    this.shead.append(this.sbtn);
    this.contentDOM = el('div', 'mcv-items');
    this.foot = el('div', 'mcv-foot');
    this.foot.contentEditable = 'false';
    this.add = button('mcv-add', '＋ 记一条', 'add');
    this.foot.append(this.add);
    this.shelf = el('div', 'mcv-shelfbox');
    this.shelf.contentEditable = 'false';
    this.dom.append(this.ghead, this.shead, this.contentDOM, this.foot, this.shelf);
    this.dom.addEventListener('click', this.click);
    this.dom.addEventListener('mousedown', this.keep);
    this.render();
  }
  private keep = (e: MouseEvent): void => {
    // 节名、组名和「＋ 记一条」不抢编辑器的焦点
    const t = (e.target as HTMLElement).closest?.('[data-act]');
    if (t && !this.contentDOM.contains(t) && t.tagName !== 'SUMMARY') e.preventDefault();
  };
  private render(): void {
    const a: SecAttrs = secFrom(this.node);
    let n = 0;
    if (this.node.childCount) this.node.forEach((c: PMNode) => void (V.clean(c.textContent) && (n += 1)));
    else n = (this.bus.current.parked.get(a.sid) ?? []).filter((i) => V.clean(i.text)).length;
    this.dom.dataset.sid = a.sid;
    this.dom.dataset.group = a.group;
    this.dom.classList.toggle('closed', !a.open);
    this.dom.classList.toggle('gclosed', !a.gopen);
    this.dom.classList.toggle('first', !!a.ghead);
    const text = (e: HTMLElement, t: string): void => {
      if (e.textContent !== t) e.textContent = t;
    };
    if (a.ghead) {
      const fold: boolean = a.gkind !== 'global';
      if (!this.ghead.firstChild) this.ghead.append(this.gbtn);
      this.ghead.id = `mcg-${a.group}`;
      this.gbtn.classList.toggle('static', !fold);
      this.gbtn.tabIndex = fold ? 0 : -1;
      this.gbtn.setAttribute('aria-expanded', String(a.gopen));
      if (!fold) this.gbtn.removeAttribute('aria-expanded');
      this.gchev.classList.toggle('open', a.gopen);
      this.gchev.hidden = !fold;
      text(this.gt, a.ghead);
      text(this.gn, `${this.bus.current.groupCount(a.group)} 条`);
    } else if (this.ghead.firstChild) {
      this.ghead.replaceChildren();
      this.ghead.removeAttribute('id');
    }
    this.sbtn.setAttribute('aria-expanded', String(a.open));
    this.schev.classList.toggle('open', a.open);
    text(this.st, V.sectionTitle(a, n));
    text(this.hint, a.hint);
    this.hint.hidden = !a.hint;
    text(this.add, '＋ 记一条');
    this.add.title = a.place === null ? '新增到上一条对应的话题' : '';
    const shelf: MemoryEntry[] = a.last ? this.bus.current.shelf(a.group) : [];
    const sig: string = JSON.stringify(shelf.map((e) => [e.key, e.rev]));
    if (sig === this.shelfSig) return;
    this.shelfSig = sig;
    if (shelf.length) {
      const d = el('details', 'mcv-shelf');
      d.dataset.testid = 'memory-shelf';
      const s = el('summary', '', `已收起 ${shelf.length} 条`);
      const ul = el('ul');
      for (const e of shelf) {
        const li = el('li');
        li.append(el('span', 'mcv-shelf-t', V.displayText(e)), el('span', 'mcv-tag short', e.status === 'void' ? '删掉的' : '收起的'));
        const r = button('mcv-mini', '放回', 'restore');
        r.dataset.key = e.key;
        li.append(r);
        ul.append(li);
      }
      d.append(s, ul);
      const was = this.shelf.querySelector('details');
      if (was?.open) d.open = true;
      this.shelf.replaceChildren(d);
    } else this.shelf.replaceChildren();
  }
  private click = (e: MouseEvent): void => {
    const t = (e.target as HTMLElement).closest<HTMLElement>('[data-act]');
    if (!t || !this.dom.contains(t) || this.contentDOM.contains(t)) return;
    e.preventDefault();
    const a: SecAttrs = secFrom(this.node);
    if (t.dataset.act === 'restore') this.bus.current.restore(t.dataset.key ?? '', t);
    else if (t.dataset.act === 'group' && a.gkind === 'global') return;
    else this.bus.current.section(a.sid, t.dataset.act as 'toggle' | 'add' | 'group', t);
  };
  update(node: PMNode): boolean {
    if (node.type !== this.node.type) return false;
    this.node = node;
    this.render();
    return true;
  }
  stopEvent(e: Event): boolean {
    const t = e.target as HTMLElement | null;
    return !!t && !this.contentDOM.contains(t) && t !== this.dom;
  }
  ignoreMutation(m: MutationRecord | { type: 'selection'; target: globalThis.Node }): boolean {
    if (m.type === 'selection') return false;
    return !this.contentDOM.contains(m.target as globalThis.Node);
  }
  destroy(): void {
    this.dom.removeEventListener('click', this.click);
    this.dom.removeEventListener('mousedown', this.keep);
  }
}

/* ---------- 结构 ---------- */
export const MemDoc = Node.create({ name: 'doc', topNode: true, content: 'memSection+' });
export const MemText = Node.create({ name: 'text', group: 'inline' });
export const MemSection = Node.create<{ bus: { current: CanvasBus } | null }>({
  name: 'memSection',
  content: 'memItem*',
  isolating: true,
  defining: true,
  selectable: false,
  addOptions() {
    return { bus: null };
  },
  addAttributes() {
    const a = (d: unknown) => ({ default: d, rendered: false });
    return { sid: a(''), group: a(''), gkind: a('global'), kind: a('rule'), place: a(null), said: a(''), title: a(''), hint: a(''), open: a(true), gopen: a(true), ghead: a(''), last: a(false), sig: a('') };
  },
  parseHTML() {
    return [{ tag: 'section[data-mcv-sec]' }];
  },
  renderHTML() {
    return ['section', { 'data-mcv-sec': '' }, 0];
  },
  addNodeView() {
    const bus = this.options.bus;
    return ({ node }) => new SectionView(node, bus as { current: CanvasBus });
  },
});
export const MemItem = Node.create<{ bus: { current: CanvasBus } | null }>({
  name: 'memItem',
  content: 'text*',
  marks: '',
  defining: true,
  draggable: true,
  selectable: false,
  addOptions() {
    return { bus: null };
  },
  addAttributes() {
    return { it: { default: null, rendered: false } };
  },
  parseHTML() {
    return [{ tag: 'div[data-mcv-item]' }];
  },
  renderHTML() {
    return ['div', { 'data-mcv-item': '' }, 0];
  },
  addNodeView() {
    const bus = this.options.bus;
    return ({ node, view, getPos }) => new ItemView(node, view, getPos as () => number | undefined, bus as { current: CanvasBus });
  },
});

/** Covey 数据画成的文档（JSON）：收着的节、组里没有条目（条目在 parked 里） */
export function docJSON(groups: V.CanvasGroup[], open: (g: V.CanvasGroup, s: V.CanvasSection) => { g: boolean; s: boolean }, sigOf: (g: string) => string): { type: 'doc'; content: unknown[] } {
  const content: unknown[] = [];
  for (const g of groups) {
    g.sections.forEach((s: V.CanvasSection, i: number) => {
      const o = open(g, s);
      const attrs: SecAttrs = { sid: s.id, group: g.key, gkind: g.kind, kind: s.kind, place: s.place, said: s.said, title: s.title, hint: s.hint, open: o.s, gopen: o.g,
        ghead: i === 0 ? g.title : '', last: i === g.sections.length - 1, sig: sigOf(g.key) };
      content.push({ type: 'memSection', attrs, content: o.g && o.s ? s.items.map(itemJSON) : [] });
    });
  }
  return { type: 'doc', content };
}
export const itemJSON = (it: V.CanvasItem): unknown => ({ type: 'memItem', attrs: { it: metaOf(it) }, ...(it.text ? { content: [{ type: 'text', text: it.text }] } : {}) });
export const itemNode = (schema: Schema, it: V.CanvasItem): PMNode =>
  schema.nodes.memItem.create({ it: metaOf(it) }, it.text ? schema.text(it.text) : Fragment.empty);

/* ---------- 读文档 ---------- */
export interface Found {
  pos: number;
  node: PMNode;
  sec: SecAttrs;
  secPos: number;
}
export function eachItem(doc: PMNode, f: (x: Found) => boolean | void): void {
  let stop = false;
  doc.forEach((sec: PMNode, off: number) => {
    if (stop || sec.type.name !== 'memSection') return;
    sec.forEach((it: PMNode, o: number) => {
      if (stop) return;
      if (f({ pos: off + 1 + o, node: it, sec: secFrom(sec), secPos: off }) === true) stop = true;
    });
  });
}
export function findItem(doc: PMNode, id: string): Found | null {
  let hit: Found | null = null;
  eachItem(doc, (x: Found) => {
    if ((x.node.attrs.it as ItemMeta | null)?.id === id) {
      hit = x;
      return true;
    }
    return false;
  });
  return hit;
}
export function findSection(doc: PMNode, sid: string): { pos: number; node: PMNode } | null {
  let hit: { pos: number; node: PMNode } | null = null;
  doc.forEach((sec: PMNode, off: number) => {
    if (!hit && sec.type.name === 'memSection' && secFrom(sec).sid === sid) hit = { pos: off, node: sec };
  });
  return hit;
}
export const sidsOf = (doc: PMNode): string => {
  const out: string[] = [];
  doc.forEach((s: PMNode) => out.push(String(s.attrs.sid)));
  return out.join('|');
};
/** 这一节在模型里的样子（放进来的条目跟着它的类别和去处） */
const secModel = (a: SecAttrs): Pick<V.CanvasSection, 'kind' | 'place' | 'said'> => ({ kind: a.kind, place: a.place, said: a.said });

/* ---------- 删、回车、退格、粘贴 ---------- */
/** 选中跨了几条：整条选中的整条删，只选了一截的删那一截；不跨条合并，不删分节。没跨条返回 null（交给 ProseMirror 自己删） */
export function deleteItems(state: EditorState, tr: Transaction = state.tr): Transaction | null {
  const { from, to } = state.selection;
  if (from === to) return null;
  const hit: Found[] = [];
  eachItem(state.doc, (x: Found) => {
    const s: number = x.pos + 1;
    const e: number = x.pos + 1 + x.node.content.size;
    if (e >= from && s <= to) hit.push(x);
  });
  if (hit.length < 2 && !(state.selection instanceof NodeSelection)) return null;
  for (const x of [...hit].reverse()) {
    const s: number = x.pos + 1;
    const e: number = s + x.node.content.size;
    if (from <= s && to >= e) tr.delete(x.pos, x.pos + x.node.nodeSize);
    else tr.delete(Math.max(from, s), Math.min(to, e));
  }
  const at: number = tr.mapping.map(from, -1);
  tr.setSelection(Selection.near(tr.doc.resolve(Math.min(at, tr.doc.content.size)), -1));
  return tr.scrollIntoView();
}
const blankMeta = (sec: SecAttrs, near: PMNode | null): ItemMeta => metaOf(V.blankItem(secModel(sec), near?.attrs.it ? { place: (near.attrs.it as ItemMeta).place } : null));

/** 回车：在这一节新起一条（行首回车在上面插一条空的，字留在原来那条）；选中了一截先删掉 */
export function enter(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  let tr: Transaction = state.tr;
  if (!state.selection.empty) tr = deleteItems(state, tr) ?? tr.deleteSelection();
  const $f = tr.selection.$from;
  if ($f.parent.type.name !== 'memItem') return true;
  const sec: SecAttrs = secFrom($f.node(-1));
  const item: PMNode = $f.parent;
  const schema: Schema = state.schema;
  if ($f.parentOffset === 0 && item.content.size > 0) {
    tr.insert($f.before(), schema.nodes.memItem.create({ it: blankMeta(sec, item) }));
  } else {
    const pos: number = $f.pos;
    tr.split(pos, 1, [{ type: schema.nodes.memItem, attrs: { it: blankMeta(sec, item) } }]);
    tr.setSelection(TextSelection.create(tr.doc, pos + 2));
  }
  dispatch?.(tr.scrollIntoView());
  return true;
}
/** 退格：跨条选中一次删掉；空行删掉、回到上一条末尾；行首并进同一节的上一条（一节的第一条行首什么也不做） */
export function backspace(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  const multi: Transaction | null = deleteItems(state);
  if (multi) {
    dispatch?.(multi);
    return true;
  }
  const sel = state.selection;
  if (!sel.empty) return false;
  const $f = sel.$from;
  if ($f.parent.type.name !== 'memItem' || $f.parentOffset !== 0) return false;
  const tr: Transaction = state.tr;
  if ($f.parent.content.size === 0) {
    const before: number = $f.before();
    tr.delete(before, $f.after());
    const back: Selection | null = Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), -1, true);
    const fwd: Selection | null = back ? null : Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), 1, true);
    if (back || fwd) tr.setSelection((back ?? fwd) as Selection);
    dispatch?.(tr.scrollIntoView());
    return true;
  }
  if ($f.index(-1) > 0) {
    dispatch?.(tr.join($f.before()).scrollIntoView());
    return true;
  }
  return true;
}
/** Delete：跨条选中一次删掉；空行删掉、到下一条开头；行尾并进同一节的下一条（一节最后一条行尾什么也不做） */
export function forwardDelete(state: EditorState, dispatch?: (tr: Transaction) => void): boolean {
  const multi: Transaction | null = deleteItems(state);
  if (multi) {
    dispatch?.(multi);
    return true;
  }
  const sel = state.selection;
  if (!sel.empty) return false;
  const $f = sel.$from;
  if ($f.parent.type.name !== 'memItem' || $f.parentOffset !== $f.parent.content.size) return false;
  const tr: Transaction = state.tr;
  if ($f.parent.content.size === 0) {
    const before: number = $f.before();
    tr.delete(before, $f.after());
    const fwd: Selection | null = Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), 1, true)
      ?? Selection.findFrom(tr.doc.resolve(Math.min(before, tr.doc.content.size)), -1, true);
    if (fwd) tr.setSelection(fwd);
    dispatch?.(tr.scrollIntoView());
    return true;
  }
  if ($f.index(-1) < $f.node(-1).childCount - 1) {
    dispatch?.(tr.join($f.after()).scrollIntoView());
    return true;
  }
  return true;
}
/** 粘贴：只认纯文字；多行拆成几条（去掉列表符号），接在光标这一条后面；不在任何一条里时不贴 */
export function paste(state: EditorState, text: string, dispatch?: (tr: Transaction) => void): boolean {
  const lines: string[] = V.splitPaste(text);
  if (!lines.length) return true;
  let tr: Transaction = state.tr;
  if (!state.selection.empty) tr = deleteItems(state, tr) ?? tr.deleteSelection();
  const $f = tr.selection.$from;
  if ($f.parent.type.name !== 'memItem') return true;
  const item: PMNode = $f.parent;
  const sec: SecAttrs = secFrom($f.node(-1));
  const before: string = item.textBetween(0, $f.parentOffset);
  const after: string = item.textBetween($f.parentOffset, item.content.size);
  const { first, rest } = V.pasteInto(before, after, lines);
  const schema: Schema = state.schema;
  const start: number = $f.start();
  tr.replaceWith(start, start + item.content.size, first ? schema.text(first) : Fragment.empty);
  let at: number = start + Array.from(first).length;
  if (rest.length) {
    let pos: number = start + (first ? first.length : 0) + 1;
    for (const line of rest) {
      const node: PMNode = schema.nodes.memItem.create({ it: blankMeta(sec, item) }, line ? schema.text(line) : Fragment.empty);
      tr.insert(pos, node);
      pos += node.nodeSize;
    }
    at = pos - 1 - after.length;
  } else at = start + before.length + lines[0].length;
  tr.setSelection(TextSelection.create(tr.doc, Math.max(0, Math.min(at, tr.doc.content.size))));
  dispatch?.(tr.scrollIntoView());
  return true;
}

/* ---------- 插件 ---------- */
export const CANVAS_KEY = new PluginKey('memoryCanvas');
/** 光标所在、改过没存、超字数、空着的那一条，各给一个 class（行尾的计数、左边的标记、操作行靠它） */
function decorations(state: EditorState, bus: CanvasBus): DecorationSet {
  const out: Decoration[] = [];
  const head: number = state.selection.$head.pos;
  eachItem(state.doc, (x: Found) => {
    const meta = x.node.attrs.it as ItemMeta | null;
    if (!meta) return;
    const it: V.CanvasItem = itemFrom(x.node);
    const cls: string[] = [];
    if (head > x.pos && head < x.pos + x.node.nodeSize) cls.push('cur');
    if (!x.node.content.size) cls.push('is-empty');
    if (meta.sent) cls.push('is-sent');
    else if (V.dirtyOf(it, meta.key ? bus.baseline.get(meta.key) : undefined)) cls.push('is-dirty');
    if (V.chars(V.clean(it.text)) > bus.limit) cls.push('is-over');
    if (cls.length) out.push(Decoration.node(x.pos, x.pos + x.node.nodeSize, { class: cls.join(' ') }));
  });
  return DecorationSet.create(state.doc, out);
}

/** 画布的键位、粘贴、拖放和两道保护 */
export const CanvasKeys = Extension.create<{ bus: { current: CanvasBus } | null; refuseDrop: (why: string) => void }>({
  name: 'memoryCanvasKeys',
  addOptions() {
    return { bus: null, refuseDrop: () => undefined };
  },
  addKeyboardShortcuts() {
    const run = (f: (s: EditorState, d?: (tr: Transaction) => void) => boolean) => (): boolean => {
      const view: EditorView = this.editor.view;
      if (view.composing) return false;
      return f(view.state, view.dispatch);
    };
    return {
      Enter: run(enter),
      'Shift-Enter': run(enter),
      'Mod-Enter': run(enter),
      Backspace: run(backspace),
      Delete: run(forwardDelete),
      'Mod-Backspace': run((s, d) => (deleteItems(s) ? backspace(s, d) : false)),
    };
  },
  addProseMirrorPlugins() {
    const bus = this.options.bus as { current: CanvasBus };
    const refuse = this.options.refuseDrop;
    return [
      new Plugin({
        key: CANVAS_KEY,
        // 分节由 Covey 的数据定：用户的编辑不增删、不合并分节
        filterTransaction: (tr: Transaction, state: EditorState): boolean =>
          !tr.docChanged || !!tr.getMeta(SYS) || !!tr.getMeta('appendedTransaction') || sidsOf(tr.doc) === sidsOf(state.doc),
        // 放进哪一节就跟着那一节的类别和去处；复制、拆开出来的同 id 的行算新写的一条；收着的节里进了条目就打开它
        appendTransaction: (trs: readonly Transaction[], _old: EditorState, state: EditorState): Transaction | null => {
          if (!trs.some((t: Transaction) => t.docChanged)) return null;
          const tr: Transaction = state.tr;
          const seen = new Set<string>();
          let prev: PMNode | null = null;
          let prevSec = '';
          eachItem(state.doc, (x: Found) => {
            if (x.sec.sid !== prevSec) {
              prev = null;
              prevSec = x.sec.sid;
            }
            let meta = x.node.attrs.it as ItemMeta | null;
            if (!meta || seen.has(meta.id)) meta = blankMeta(x.sec, prev);
            seen.add(meta.id);
            let next: V.CanvasItem = { ...meta, text: '' };
            const near: V.CanvasItem | null = prev && (prev as PMNode).attrs.it ? { ...((prev as PMNode).attrs.it as ItemMeta), text: '' } : null;
            next = V.settleIn(next, secModel(x.sec), near);
            const want: ItemMeta = metaOf(next);
            if (JSON.stringify(want) !== JSON.stringify(x.node.attrs.it)) tr.setNodeMarkup(x.pos, undefined, { it: want });
            prev = x.node;
          });
          state.doc.forEach((sec: PMNode, off: number) => {
            const a: SecAttrs = secFrom(sec);
            if (sec.childCount && (!a.open || !a.gopen)) tr.setNodeMarkup(off, undefined, { ...a, open: true, gopen: true });
          });
          if (!tr.docChanged) return null;
          return tr.setMeta('addToHistory', trs.every((t: Transaction) => t.getMeta('addToHistory') !== false && !t.getMeta(SYS)));
        },
        state: {
          init: (_c, state: EditorState): DecorationSet => decorations(state, bus.current),
          apply: (tr: Transaction, old: DecorationSet, _o: EditorState, state: EditorState): DecorationSet =>
            tr.docChanged || tr.selectionSet || tr.getMeta(REFRESH) || tr.getMeta(SYS) ? decorations(state, bus.current) : old,
        },
        props: {
          decorations: (state: EditorState): DecorationSet | undefined => CANVAS_KEY.getState(state) as DecorationSet | undefined,
          handlePaste: (view: EditorView, event: ClipboardEvent): boolean => {
            const text: string = event.clipboardData?.getData('text/plain') ?? '';
            event.preventDefault();
            return paste(view.state, text, view.dispatch);
          },
          handleTextInput: (view: EditorView, from: number, to: number, text: string): boolean => {
            if (from === to) return false;
            const tr: Transaction | null = deleteItems(view.state);
            if (!tr) return false;
            if (tr.selection.$from.parent.type.name === 'memItem') tr.insertText(text);
            view.dispatch(tr);
            return true;
          },
          clipboardTextSerializer: (slice): string => {
            const lines: string[] = [];
            slice.content.descendants((n: PMNode) => {
              if (n.type.name === 'memItem') {
                lines.push(n.textContent);
                return false;
              }
              return true;
            });
            return lines.length ? lines.join('\n') : slice.content.textBetween(0, slice.content.size, '\n');
          },
          handleDrop: (view: EditorView, event: DragEvent, slice, moved: boolean): boolean => {
            if (!moved) return true; // 外面拖进来的不收（要贴就粘贴）
            const dragged: PMNode | null = slice.content.firstChild;
            if (!dragged || dragged.type.name !== 'memItem' || slice.content.childCount !== 1) return true;
            const at = view.posAtCoords({ left: event.clientX, top: event.clientY });
            if (!at) return true;
            const $p = view.state.doc.resolve(at.pos);
            let sec: PMNode | null = null;
            for (let d = $p.depth; d >= 0; d -= 1) if ($p.node(d).type.name === 'memSection') sec = $p.node(d);
            if (!sec) return true;
            const a: SecAttrs = secFrom(sec);
            const meta = dragged.attrs.it as ItemMeta | null;
            if (a.said === 'summary' && meta?.said === 'owner') {
              refuse('「负责人记的」仅存放负责人记录的条目，请用「挪到…」调整范围');
              return true;
            }
            if (a.place === null && !sec.childCount && meta?.place.scope !== 'topic') {
              refuse('请先在目标话题下有一条记忆，或通过「挪到…」选择话题');
              return true;
            }
            if (!a.open || !a.gopen) {
              refuse('请先展开该分组再拖入，或使用「挪到…」');
              return true;
            }
            return false;
          },
          handleDOMEvents: {
            // 只拖行首的把手（选中的几个字不拖）
            dragstart: (_v: EditorView, e: DragEvent): boolean => {
              if (!(e.target as HTMLElement | null)?.closest?.('[data-drag]')) {
                e.preventDefault();
                return true;
              }
              return false;
            },
            cut: (view: EditorView, e: ClipboardEvent): boolean => {
              const tr: Transaction | null = deleteItems(view.state);
              if (!tr) return false;
              const lines: string[] = [];
              const { from, to } = view.state.selection;
              eachItem(view.state.doc, (x: Found) => {
                const s: number = x.pos + 1;
                const end: number = s + x.node.content.size;
                if (end >= from && s <= to) lines.push(x.node.textBetween(Math.max(from, s) - s, Math.min(to, end) - s));
              });
              e.clipboardData?.setData('text/plain', lines.join('\n'));
              e.preventDefault();
              view.dispatch(tr);
              return true;
            },
          },
        },
      }),
    ];
  },
});
