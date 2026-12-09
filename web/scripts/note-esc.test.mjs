// 笔记按 Esc 分层规矩测试：
// 1. 桌面停靠态 GlobalNoteRail 与手机 NoteSheet 按 Esc 绝不关闭，只有点关闭钮、再点顶栏「笔记」、手机点遮罩或下拉才收；
// 2. 桌面工作区浮层降级态 GlobalNoteRail（<1308px 或三四开）按 Esc 逐层收起，且阻断冒泡不外泄给运行中的 Agent；
// 3. 笔记内部的飞书设置弹层（NoteFeishuMenu）与评论叠层（NoteCommentsOverlay）按 Esc 优先收起自己并阻断冒泡；
// 4. 别处用到的底部弹层（Sheet）照旧按 Esc 关。
// 跑：npm run test:note-esc
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import ts from 'typescript';

const CV = new URL('../client/src/cv/', import.meta.url);
const COMPONENTS = {
  [new URL('GlobalNoteRail.tsx', CV).href]: 'GlobalNoteRail.tsx',
  [new URL('NoteSheet.tsx', CV).href]: 'NoteSheet.tsx',
  [new URL('NoteBody.tsx', CV).href]: 'NoteBody.tsx',
  [new URL('NoteFeishuMenu.tsx', CV).href]: 'NoteFeishuMenu.tsx',
  [new URL('NoteCommentsOverlay.tsx', CV).href]: 'NoteCommentsOverlay.tsx',
  [new URL('m/Sheet.tsx', CV).href]: 'm/Sheet.tsx',
};

// ---- 最小 Hook 运行时 ----
const hooks = { current: null };
let idSeq = 0;
const depsMoved = (prev, next) => !prev || !next || prev.length !== next.length || prev.some((v, k) => !Object.is(v, next[k]));
const slotOf = () => {
  const s = hooks.current;
  const k = s.i;
  s.i += 1;
  return [s, k];
};
const useEffect = (fn, deps) => {
  const [s, k] = slotOf();
  const slot = s.slots[k] ?? (s.slots[k] = { deps: null, cleanup: undefined });
  if (slot.deps && deps && !depsMoved(slot.deps, deps)) return;
  slot.deps = deps ?? null;
  s.effects.push(() => {
    slot.cleanup?.();
    const back = fn();
    slot.cleanup = typeof back === 'function' ? back : undefined;
  });
};
const useMemo = (fn, deps) => {
  const [s, k] = slotOf();
  const slot = s.slots[k];
  if (slot && !depsMoved(slot.deps, deps)) return slot.value;
  const value = fn();
  s.slots[k] = { value, deps };
  return value;
};
globalThis.__fakeReact = {
  Fragment: 'Fragment',
  createContext: (v) => ({ Provider: 'Provider', _v: v }),
  useContext: (c) => c?._v,
  useState(init) {
    const [s, k] = slotOf();
    let slot = s.slots[k];
    if (!slot) {
      slot = { value: typeof init === 'function' ? init() : init };
      slot.set = (v) => {
        const next = typeof v === 'function' ? v(slot.value) : v;
        if (Object.is(next, slot.value)) return;
        slot.value = next;
        s.dirty = true;
      };
      s.slots[k] = slot;
    }
    return [slot.value, slot.set];
  },
  useMemo,
  useCallback: (fn, deps) => useMemo(() => fn, deps),
  useRef: (v) => useMemo(() => ({ current: v }), []),
  useId: () => useMemo(() => `:r${(idSeq += 1)}:`, []),
  useEffect,
  useLayoutEffect: useEffect,
};

const mounted = new Set();
function mount(Component, props) {
  const state = { slots: [], effects: [], dirty: false, i: 0 };
  let tree = null;
  const commit = () => {
    for (let n = 0; n < 20; n += 1) {
      hooks.current = state;
      state.i = 0;
      state.dirty = false;
      tree = Component(props);
      hooks.current = null;
      state.effects.splice(0).forEach((run) => run());
      if (!state.dirty) return;
    }
    throw new Error(`${Component.name} 停不下来，一直在重渲染`);
  };
  const m = {
    get tree() {
      return tree;
    },
    flush() {
      if (state.dirty) commit();
    },
    unmount() {
      for (const slot of state.slots) slot?.cleanup?.();
      mounted.delete(m);
    },
  };
  mounted.add(m);
  commit();
  return m;
}
const flushAll = () => {
  for (const m of [...mounted]) m.flush();
};

function* walk(node) {
  if (node === null || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) yield* walk(child);
    return;
  }
  yield node;
  yield* walk(node.props?.children);
}
const byTestId = (m, id) => [...walk(m.tree)].find((n) => n.props?.['data-testid'] === id);
const mountChild = (m, Component) => {
  const el = [...walk(m.tree)].find((n) => n.type === Component);
  assert.ok(el, `${m.tree?.type?.name ?? '父组件'} 里没画出 ${Component.name}`);
  return mount(Component, el.props);
};
const clickTrigger = (m, id) => {
  const btn = byTestId(m, id);
  assert.ok(btn, `没画出 ${id}`);
  if (btn.props.ref) btn.props.ref.current = { getBoundingClientRect: () => ({ top: 120, left: 900, right: 980, bottom: 150, width: 80, height: 30 }), contains: () => false };
  btn.props.onClick();
  flushAll();
};

// ---- 假 window / document ----
const listeners = { window: [], document: [] };
const capOf = (opt) => opt === true || Boolean(opt?.capture);
const target = (where) => ({
  addEventListener(type, fn, opt) {
    listeners[where].push({ type, fn, capture: capOf(opt) });
  },
  removeEventListener(type, fn, opt) {
    const at = listeners[where].findIndex((l) => l.type === type && l.fn === fn && l.capture === capOf(opt));
    if (at >= 0) listeners[where].splice(at, 1);
  },
});
globalThis.Element = class Element {
  closest() {
    return null;
  }
};
globalThis.HTMLElement = class HTMLElement extends globalThis.Element {};
const body = new globalThis.HTMLElement();
globalThis.window = {
  ...target('window'),
  innerWidth: 1440,
  innerHeight: 900,
  setTimeout,
  clearTimeout,
  requestAnimationFrame: (fn) => setTimeout(fn, 0),
  cancelAnimationFrame: (id) => clearTimeout(id),
  matchMedia: () => ({ matches: false }),
  getSelection: () => null,
  getComputedStyle: () => ({ overflowY: 'visible' }),
};
globalThis.document = {
  ...target('document'),
  body,
  activeElement: body,
  querySelector: () => null,
};

function press(key) {
  const e = {
    type: 'keydown',
    key,
    target: body,
    isComposing: false,
    keyCode: 0,
    repeat: false,
    defaultPrevented: false,
    stopped: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation() {
      this.stopped = true;
    },
    stopImmediatePropagation() {
      this.stopped = true;
    },
  };
  for (const [where, capture] of [['window', true], ['document', true], ['document', false], ['window', false]]) {
    for (const l of [...listeners[where]]) {
      if (l.type === 'keydown' && l.capture === capture) l.fn(e);
    }
    if (e.stopped) break;
  }
  flushAll();
  return e;
}

// ---- 可控运行时测试状态 ----
globalThis.__escTestEnv = {
  viewportWidth: 1440,
  visiblePanes: 2,
  railOpen: true,
  railClosedCalls: 0,
};

const TOPIC = { key: 't-demo', number: 12, title: '示例话题' };
const BOUND_ENTRY = {
  loaded: true,
  loading: false,
  legacyMarkdown: '',
  meta: {
    rev: 'abcd1234',
    updated_at: 100,
    item_count: 1,
    unsent_count: 0,
    feishu: {
      doc_token: 'DocEsc123456',
      doc_url: 'https://example.feishu.cn/docx/DocEsc123456',
      doc_type: 'docx',
      doc_title: '示例飞书笔记',
    },
  },
  syncStatus: 'idle',
  syncError: '',
  feishuReady: true,
  feishuBusy: false,
  feishuError: '',
  viewLoading: false,
  viewError: '',
  commentsLoading: false,
  commentsError: '',
};

const lucideNames = (file) => /import\s*\{([^}]*)\}\s*from\s*'lucide-react'/u.exec(readFileSync(new URL(file, CV), 'utf8'))?.[1]
  .split(',')
  .map((name) => name.trim().split(/\s+as\s+/u)[0])
  .filter(Boolean) ?? [];
const lucide = [...new Set(Object.values(COMPONENTS).flatMap(lucideNames))];
const noop = 'export const NAME = () => {};';

const STUBS = {
  react: 'const R = globalThis.__fakeReact; export default R; export const { createContext, useContext, useState, useMemo, useCallback, useRef, useId, useEffect, useLayoutEffect } = R;',
  'react/jsx-runtime': 'export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx; export const Fragment = "Fragment";',
  'react-dom': 'export const createPortal = (node) => node;',
  'react-router-dom': 'export const useLocation = () => ({ pathname: "/topics/t-demo", search: "", hash: "" }); export const useNavigate = () => () => {};',
  'lucide-react': lucide.map((name) => `export const ${name} = () => null;`).join('\n'),
  '@tanstack/react-query': 'export const useQueryClient = () => ({});',
  sonner: 'const note = () => {}; export const toast = Object.assign(note, { error: note, success: note, message: note });',
  '@client/src/hooks/use-workbench': `export const newOpId = () => "op"; export const useSnapshot = () => ({ data: { topics: [${JSON.stringify(TOPIC)}], projects: [] } }); export const useSettings = () => ({ data: undefined }); export const useWebContract = () => 82; export const useWebOps = () => ["note_op"];`,
  '@client/src/lib/clipboard': 'export const copyText = async () => true;',
  './launch': noop.replace('NAME', 'onDevice'),
  './launchRepos': noop.replace('NAME', 'launchPayload'),
  './sendOp': 'export const sendOp = async () => ({ phase: "done" });',
  './format': 'export const shortTime = () => "";',
  './useFloatingPop': 'export const portalRoot = () => null;',
  './scrollMotion': 'export const scrollBehavior = () => "auto";',
  './Md': 'export const Md = () => null;',
  './noteExcerptCtx': 'export const NoteExcerptCtx = { Provider: ({ children }) => children };',
  './groups': 'export const isLeftGroup = () => false; export const topicAllows = () => true;',
  './store': 'export const useCollapsed = () => false;',
  './docRoute': 'export const noteDocKey = (s, k) => `note/${s}/${k}`; export const parseDocKey = () => null;',
  './workTabs': 'export const openWorkTabPermanent = () => {};',
  './splitLayout': [
    'export const MIN_PANE_W = 360;',
    'export const MIN_SPLIT_VIEWPORT_W = 880;',
    'export const useSplitLayout = () => ({ mode: globalThis.__escTestEnv.visiblePanes > 1 ? "split-2" : "single", split2Dir: "row", focusedPaneId: "p1", panes: Array.from({ length: globalThis.__escTestEnv.visiblePanes }, (_, i) => ({ id: `p${i + 1}`, target: { kind: "topic", key: "t-demo" } })) });',
    'export const useSplitViewport = () => ({ viewportWidth: globalThis.__escTestEnv.viewportWidth });',
    'export const visiblePanesOf = (s) => s.panes;',
    'export const focusedPaneOf = (s) => s.panes[0];',
    'export const parsePaneTarget = () => ({ kind: "topic", key: "t-demo" });',
    'export const openTargetInNewSplit = (t) => ({ panes: [{ id: "p2", target: t }], focusedPaneId: "p2" });',
    'export const openTargetInPane = (t) => ({ state: { panes: [{ id: "p1", target: t }], focusedPaneId: "p1" } });',
    'export const paneTargetPath = () => "/docs/note/topic/t-demo";',
  ].join('\n'),
  './docCache': [
    'export const getCachedNoteDoc = () => ({ view: { markdown: "# 标题\\n正文", title: "示例飞书笔记" }, comments: { unresolved: [], resolved: [] } });',
    'export const useCachedNoteDoc = () => ({ view: { markdown: "# 标题\\n正文", title: "示例飞书笔记" }, comments: { unresolved: [], resolved: [] } });',
    'export const setCachedNoteDocScroll = () => {};',
    'export const markNoteDocViewStale = () => {};',
  ].join('\n'),
  './notes.css': 'export {};',
  './gesture': ['beginSheetBodyDrag', 'hasActiveSelection', 'moveSheetBodyDrag', 'sheetDragClose', 'sheetDragOffset', 'sheetScrimOpacity']
    .map((name) => noop.replace('NAME', name)).join('\n'),
  '../avatarPicker': 'export const isDialogCoveredByHigherModal = () => false;',
  '../bgInert': 'export const useBackgroundInert = () => {};',
  './noteStore': [
    `const entry = ${JSON.stringify(BOUND_ENTRY)};`,
    'export const useGlobalNoteRailState = () => ({ open: globalThis.__escTestEnv.railOpen, followMode: "auto", activeTarget: { scope: "topic", key: "t-demo", topicKey: "t-demo" }, widthPreset: "default" });',
    'export const setGlobalNoteRailOpen = (open) => { globalThis.__escTestEnv.railOpen = open; if (!open) globalThis.__escTestEnv.railClosedCalls += 1; };',
    'export const setGlobalNoteTarget = () => {};',
    'export const toggleNoteFollowMode = () => "pinned";',
    'export const toggleNoteWidthPreset = () => "wide";',
    'export const useNoteEntry = () => entry;',
    'export const useNoteScopeForTopic = () => "topic";',
    'export const useNoteViewMode = () => "read";',
    'export const useStashedExcerpts = () => [];',
    ...['setNoteScopeForTopic', 'setNoteViewMode', 'removeStashedExcerpt', 'dispatchNoteComposerInsert']
      .map((name) => noop.replace('NAME', name)),
    ...['fetchNote', 'bindFeishuNoteDoc', 'createFeishuNoteDoc', 'unbindFeishuNoteDoc', 'fetchFeishuDocView', 'fetchFeishuDocComments']
      .map((name) => `export const ${name} = async () => ({ ok: true, message: "ok" });`),
  ].join('\n'),
};

const REAL = {
  './NoteBody': 'NoteBody.tsx',
  './NoteFeishuMenu': 'NoteFeishuMenu.tsx',
  './NoteCommentsOverlay': 'NoteCommentsOverlay.tsx',
  './m/Sheet': 'm/Sheet.tsx',
  './noteModel': 'noteModel.ts',
};

registerHooks({
  resolve(specifier, context, next) {
    if (!Object.hasOwn(COMPONENTS, context.parentURL ?? '')) return next(specifier, context);
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    if (Object.hasOwn(REAL, specifier)) return { url: new URL(REAL[specifier], CV).href, shortCircuit: true };
    throw new Error(`${COMPONENTS[context.parentURL]} 多了依赖 ${specifier}：在 note-esc.test.mjs 的 STUBS 或 REAL 里给它一个去处`);
  },
  load(url, context, next) {
    if (!Object.hasOwn(COMPONENTS, url)) return next(url, context);
    const out = ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
      fileName: COMPONENTS[url],
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    });
    return { format: 'module', source: out.outputText, shortCircuit: true };
  },
});

const { GlobalNoteRail } = await import(new URL('GlobalNoteRail.tsx', CV).href);
const { NoteSheet } = await import(new URL('NoteSheet.tsx', CV).href);
const { NoteBody } = await import(new URL('NoteBody.tsx', CV).href);
const { NoteFeishuMenu } = await import(new URL('NoteFeishuMenu.tsx', CV).href);
const { NoteCommentsOverlay } = await import(new URL('NoteCommentsOverlay.tsx', CV).href);
const { Sheet } = await import(new URL('m/Sheet.tsx', CV).href);

afterEach(() => {
  for (const m of [...mounted]) m.unmount();
  globalThis.__escTestEnv.viewportWidth = 1440;
  globalThis.__escTestEnv.visiblePanes = 2;
  globalThis.__escTestEnv.railOpen = true;
  globalThis.__escTestEnv.railClosedCalls = 0;
  assert.deepEqual(listeners.window.filter((l) => l.type === 'keydown'), [], '卸载后 window 上不该留着按键监听');
  assert.deepEqual(listeners.document.filter((l) => l.type === 'keydown'), [], '卸载后 document 上不该留着按键监听');
});

test('桌面停靠态 GlobalNoteRail（1440px 双开）按 Esc 不关；点关闭钮照旧关闭', () => {
  globalThis.__escTestEnv.viewportWidth = 1440;
  globalThis.__escTestEnv.visiblePanes = 2;
  const rail = mount(GlobalNoteRail, {});
  const aside = byTestId(rail, 'global-note-rail');
  assert.ok(aside, '全局宽笔记栏画出来了');
  assert.equal(aside.props['data-note-mode'], 'docked');

  press('Escape');
  press('Escape');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '停靠态按 Esc 笔记栏绝不关');

  const bodyComp = mountChild(rail, NoteBody);
  const closeBtn = byTestId(bodyComp, 'note-rail-close');
  assert.ok(closeBtn, '桌面笔记头部有关闭钮');
  closeBtn.props.onClick();
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 1, '点关闭钮收起全局笔记栏');
});

test('桌面停靠态内嵌飞书面板与评论叠层按 Esc 只收起自己且阻断冒泡，收完再按 Esc 笔记栏仍不关', () => {
  globalThis.__escTestEnv.viewportWidth = 1440;
  globalThis.__escTestEnv.visiblePanes = 2;
  const rail = mount(GlobalNoteRail, {});
  const bodyComp = mountChild(rail, NoteBody);
  const feishu = mountChild(bodyComp, NoteFeishuMenu);

  clickTrigger(feishu, 'note-feishu-trigger');
  assert.ok(byTestId(feishu, 'note-feishu-panel'), '飞书面板打开了');
  const e1 = press('Escape');
  assert.equal(byTestId(feishu, 'note-feishu-panel'), undefined, 'Esc 收起飞书面板');
  assert.equal(e1.stopped, true, '飞书面板拦截 Esc 后阻断冒泡');
  press('Escape');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '面板关后再按 Esc 停靠笔记栏也不关');

  // 打开评论叠层 -> 挂载 NoteCommentsOverlay -> 第一次 Esc 关评论叠层并阻断冒泡
  clickTrigger(bodyComp, 'note-comments-toggle');
  const cmt = mountChild(bodyComp, NoteCommentsOverlay);
  assert.ok(byTestId(cmt, 'note-comments-overlay'), '评论叠层打开了');
  const e2 = press('Escape');
  assert.equal(e2.stopped, true, '评论叠层先吃掉 Esc 阻断冒泡');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '评论叠层关掉时笔记栏保持开启');
});

test('工作区浮层降级态 GlobalNoteRail（1240px 双开）按 Esc 逐层关闭：先关评论叠层，再关浮层并阻断冒泡', () => {
  globalThis.__escTestEnv.viewportWidth = 1240;
  globalThis.__escTestEnv.visiblePanes = 2;
  const rail = mount(GlobalNoteRail, {});
  const aside = byTestId(rail, 'global-note-rail');
  assert.ok(aside);
  assert.equal(aside.props['data-note-mode'], 'overlay');

  const bodyComp = mountChild(rail, NoteBody);
  clickTrigger(bodyComp, 'note-comments-toggle');
  const cmt = mountChild(bodyComp, NoteCommentsOverlay);
  assert.ok(byTestId(cmt, 'note-comments-overlay'));

  const e1 = press('Escape');
  assert.equal(e1.stopped, true, '第一下 Esc 先收起内层评论叠层并阻断');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 0, '第一下 Esc 不得连同浮层一起关');
  cmt.unmount();

  const e2 = press('Escape');
  assert.equal(e2.stopped, true, '第二下 Esc 关掉工作区浮层并阻断冒泡，不外泄误停 Agent');
  assert.equal(globalThis.__escTestEnv.railClosedCalls, 1);
});

test('手机笔记抽屉按 Esc 不关；点遮罩照旧关；别处默认 Sheet 照旧按 Esc 关', () => {
  let closed = 0;
  const noteSheet = mount(NoteSheet, {
    open: true,
    topic: TOPIC,
    topicKey: TOPIC.key,
    topicTitle: TOPIC.title,
    onClose: () => { closed += 1; },
  });
  const sheet = mountChild(noteSheet, Sheet);
  press('Escape');
  assert.equal(closed, 0, '按 Esc 手机笔记抽屉不关');

  const bodyComp = mountChild(sheet, NoteBody);
  assert.equal(byTestId(bodyComp, 'note-rail-close'), undefined, '手机不画桌面关闭钮');

  const scrim = [...walk(sheet.tree)].find((n) => typeof n.props?.className === 'string' && n.props.className.split(' ').includes('m-scrim'));
  assert.ok(scrim, '抽屉后面有遮罩');
  scrim.props.onClick();
  assert.equal(closed, 1, '点遮罩关上笔记抽屉');

  for (const m of [...mounted]) m.unmount();

  let defaultSheetClosed = 0;
  mount(Sheet, { open: true, onClose: () => { defaultSheetClosed += 1; }, title: '换配置', children: null });
  const e = press('Escape');
  assert.equal(defaultSheetClosed, 1, '默认 Sheet 按 Esc 关上');
  assert.equal(e.stopped, true, '默认 Sheet 阻断 Esc 冒泡');
});
