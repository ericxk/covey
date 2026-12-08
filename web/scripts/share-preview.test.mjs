// 分享弹窗的长图预览不闪：开着弹窗时背景轮询每两三秒给一份新的 allRounds（内容没变），长图一次都不重画；
// 换浅深色、点单条还原这类真要重画时，旧图一直留在预览区，新图叠在它后面加载解码好才换上，换上以后才释放旧的 blob 地址。
//
// ShareModal.tsx 原样用 TypeScript 转成 JS 来跑：react 换成下面这个小钩子运行时（和 React 一样按 Object.is 比依赖数组），
// 画长图、网络、图标、弹层外壳换成桩，脱敏、轮次格式和预览指纹用真模块。比的就是组件里 useMemo、useEffect 的依赖接线：
// 以前涂红和还原的 Set 每次轮询都是新对象，长图跟着每次重画，这里的“重画次数为 0”就过不了。
// 跑：npm run test:share-preview
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import ts from 'typescript';
import { LongImagePreview, idsKey, idsOf, longImageKey } from '../client/src/cv/sharePreview.ts';

const CV = new URL('../client/src/cv/', import.meta.url);
const MODAL = new URL('ShareModal.tsx', CV).href;

// ---- 只认依赖数组的小钩子运行时：一次只挂一个组件 ----
const hooks = { current: null };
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
  useEffect,
  useLayoutEffect: useEffect,
};

// ---- 弹窗之外的东西：画长图、blob 地址、Image、window ----
const box = {
  draws: 0,
  hold: false,
  release: null,
  made: [],
  revoked: [],
  keydownAdds: 0,
  toasts: [],
};
globalThis.__shareBox = box;
box.draw = (doc, opts) => {
  box.draws += 1;
  const result = {
    blob: new Blob(['png']),
    width: opts.width,
    height: 400,
    blocks: [{ id: 'b0', x: 0, y: 0, w: 10, h: 10, label: '第 1 段', redacted: false }],
  };
  if (!box.hold) return Promise.resolve(result);
  return new Promise((resolve) => {
    box.release = () => resolve(result);
  });
};
URL.createObjectURL = () => {
  const url = `blob:share-test/${box.made.length + 1}`;
  box.made.push(url);
  return url;
};
URL.revokeObjectURL = (url) => {
  box.revoked.push(url);
};
globalThis.window = {
  addEventListener: (type) => {
    if (type === 'keydown') box.keydownAdds += 1;
  },
  removeEventListener: () => {},
  setTimeout,
  clearTimeout,
  location: { origin: 'http://localhost' },
};

const lucide = /import\s*\{([^}]*)\}\s*from\s*'lucide-react'/u.exec(readFileSync(new URL(MODAL), 'utf8'))[1]
  .split(',')
  .map((name) => name.trim().split(/\s+as\s+/u)[0])
  .filter(Boolean);
const STUBS = {
  react: 'const R = globalThis.__fakeReact; export default R; export const { useState, useMemo, useCallback, useRef, useEffect, useLayoutEffect } = R;',
  'react/jsx-runtime': 'export const jsx = (type, props, key) => ({ type, props, key }); export const jsxs = jsx; export const Fragment = "Fragment";',
  'react-dom': 'export const createPortal = (node) => node;',
  'lucide-react': lucide.map((name) => `export const ${name} = () => null;`).join('\n'),
  '@tanstack/react-query': 'export const useQueryClient = () => ({});',
  sonner: 'const note = (m) => globalThis.__shareBox.toasts.push(String(m)); export const toast = Object.assign(note, { error: note, success: note, message: note });',
  '@lark-apaas/client-toolkit/utils/getAxiosForBackend': 'export const axiosForBackend = async () => { throw new Error("测试里不拉图"); };',
  '@shared/shareHtml': 'export const renderShareDocument = () => { globalThis.__shareBox.webRenders += 1; return ""; }; export const renderDocPreview = () => { globalThis.__shareBox.docRenders += 1; return ""; };',
  '@client/src/api/workbench': 'export const createShare = async () => ({}); export const deleteShare = async () => {}; export const fetchShares = async () => [];',
  '@client/src/hooks/use-workbench': 'export const newOpId = () => "op";',
  '@client/src/lib/clipboard': 'export const copyText = async () => true;',
  '@client/src/hooks/use-breakpoint': 'export const useIsDesktop = () => true; export const useIsWide = () => true;',
  './sendOp': 'export const sendOp = async () => ({ phase: "done" });',
  './longImage': 'export const renderLongImageWithLayout = (doc, opts) => globalThis.__shareBox.draw(doc, opts);',
  './bgInert': 'export const useBackgroundInert = () => {};',
  './useFloatingPop': 'export const portalRoot = () => null;',
  './m/Sheet': 'export const Sheet = () => null;',
  './SharePicker': 'export const SharePicker = () => null;',
  './RoleAvatar': 'export const pictureUrl = () => undefined;',
  './share.css': 'export {};',
  './m/board-settings.css': 'export {};',
};
const REAL = new Set(['./shareRedact', './shareFormat', './sharePreview']);

registerHooks({
  resolve(specifier, context, next) {
    if (context.parentURL !== MODAL) return next(specifier, context);
    if (Object.hasOwn(STUBS, specifier)) {
      return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    }
    if (REAL.has(specifier)) return { url: new URL(`${specifier.slice(2)}.ts`, CV).href, shortCircuit: true };
    throw new Error(`ShareModal 多了依赖 ${specifier}：在 share-preview.test.mjs 的 STUBS 里给它一个桩`);
  },
  load(url, context, next) {
    if (url !== MODAL) return next(url, context);
    const out = ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
      fileName: 'ShareModal.tsx',
      compilerOptions: { jsx: ts.JsxEmit.ReactJSX, module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    });
    return { format: 'module', source: out.outputText, shortCircuit: true };
  },
});

const { ShareModal } = await import(MODAL);

// ---- 渲染出来的元素树 ----
function* walk(node) {
  if (node === null || typeof node !== 'object') return;
  if (Array.isArray(node)) {
    for (const child of node) yield* walk(child);
    return;
  }
  yield node;
  yield* walk(node.props?.children);
}
const textOf = (node) => {
  if (node === null || node === undefined || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(textOf).join('');
  return textOf(node.props?.children);
};
// 预览区第一张 img 是看得到的，叠在后面加载的下一张带 shm-img-next
const imgOf = (tree) => [...walk(tree)].find((n) => n.type === 'img');
const pendingOf = (tree) => [...walk(tree)].find((n) => n.type === 'img' && n.props.className === 'shm-img-next');
const busyPlaceholder = (tree) => [...walk(tree)].some((n) => n.type === 'p' && textOf(n).includes('正在渲染'));

function mount(first) {
  const state = { slots: [], effects: [], dirty: false, i: 0 };
  let props = first;
  let tree = null;
  const commit = () => {
    hooks.current = state;
    for (let n = 0; n < 20; n += 1) {
      state.i = 0;
      state.dirty = false;
      tree = ShareModal(props);
      state.effects.splice(0).forEach((run) => run());
      if (!state.dirty) return;
    }
    throw new Error('ShareModal 停不下来，一直在重渲染');
  };
  const settle = async () => {
    for (let n = 0; n < 12; n += 1) {
      await new Promise((resolve) => setImmediate(resolve));
      if (state.dirty) commit();
    }
  };
  commit();
  return {
    get tree() {
      return tree;
    },
    settle,
    async rerender(next) {
      props = { ...props, ...next };
      commit();
      await settle();
    },
    async click(label) {
      const btn = [...walk(tree)].find((n) => n.type === 'button' && textOf(n).includes(label));
      assert.ok(btn, `找不到按钮“${label}”`);
      btn.props.onClick({ target: { closest: () => null } });
      commit();
      await settle();
    },
    // 正在加载的那张 img 加载完（浏览器的 load 事件，decode 直接成功）；没有在等加载的就什么也不做，换图的每一步由用例自己断言
    async imgLoaded() {
      const img = [...walk(tree)].find((n) => n.type === 'img' && n.props.onLoad);
      img?.props.onLoad({ currentTarget: { decode: () => Promise.resolve() } });
      await settle();
    },
    unmount() {
      state.slots.forEach((slot) => slot?.cleanup?.());
    },
  };
}

const mail = ['demo.owner', 'example.com'].join('@');
const turn = (key, body, extra = {}) => ({ key, seq: 1, role: 'agent', body, status: 'done', started_at: 1_765_000_000, ended_at: 1_765_000_060, ...extra });
const ROUNDS = [
  { key: 'r1', seq: 1, who: '负责人', owner: [turn('o1', '看看推理档位', { role: 'owner' })], agent: turn('a1', `档位已经排查完，联系人 ${mail}`) },
  { key: 'r2', seq: 2, who: '负责人', owner: [turn('o2', '再看一下', { role: 'owner' })], agent: turn('a2', '第二轮的回答') },
];
// 背景每轮询一次：一份内容一样、引用全新的轮次数组，还有一个新的 onClose
const poll = () => ({ allRounds: structuredClone(ROUNDS), onClose: () => {} });
const reset = () => {
  Object.assign(box, { draws: 0, hold: false, release: null, made: [], revoked: [], keydownAdds: 0, toasts: [], docRenders: 0, webRenders: 0 });
};
const open = async () => {
  reset();
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r1', ...poll() });
  await modal.settle();
  return modal;
};

test('开着弹窗背景连续轮询 30 次：长图重画 0 次、blob 地址不换、预览区不出“正在渲染”', async () => {
  const modal = await open();
  assert.equal(box.draws, 1, '打开时画一次');
  const shown = imgOf(modal.tree)?.props.src;
  assert.equal(shown, box.made[0]);
  const listeners = box.keydownAdds;
  for (let n = 0; n < 30; n += 1) {
    await modal.rerender(poll());
    assert.equal(busyPlaceholder(modal.tree), false, `第 ${n + 1} 次轮询时预览区换成了“正在渲染”`);
  }
  assert.equal(box.draws - 1, 0, `背景轮询 30 次长图重画了 ${box.draws - 1} 次，应为 0`);
  assert.equal(box.made.length, 1, '轮询时不应再生成新的 blob 地址');
  assert.deepEqual(box.revoked, [], '轮询时不应释放正在显示的图');
  assert.equal(imgOf(modal.tree)?.props.src, shown);
  assert.equal(box.keydownAdds, listeners, 'onClose 每次换新函数时不应重新挂 Esc 监听');
  modal.unmount();
});

test('单条还原生效时背景轮询也不重画（还原集合非空的那条路）', async () => {
  const modal = await open();
  await modal.click('单条核对');
  await modal.click('还原此条');
  assert.equal(box.draws, 2, '点还原此条重画一次');
  await modal.imgLoaded();
  for (let n = 0; n < 20; n += 1) await modal.rerender(poll());
  assert.equal(box.draws, 2, `还原后背景轮询 20 次又重画了 ${box.draws - 2} 次`);
  assert.equal(box.toasts.length, 0, box.toasts.join('；'));
  modal.unmount();
});

test('换浅深色：画新图时旧图留在预览区，新图在后面加载好才换上、换上后才释放旧地址；关弹窗全部释放', async () => {
  const modal = await open();
  const first = imgOf(modal.tree).props.src;
  await modal.imgLoaded();
  box.hold = true;
  await modal.click('浅色');
  assert.equal(box.draws, 2, '换浅色重画一次');
  assert.equal(busyPlaceholder(modal.tree), false, '画新图期间不应把旧图换成“正在渲染”占位');
  assert.equal(imgOf(modal.tree)?.props.src, first, '画新图期间旧图要留在预览区');
  box.release();
  await modal.settle();
  assert.equal(imgOf(modal.tree)?.props.src, first, '新图还在加载时看得到的仍是旧图');
  const second = pendingOf(modal.tree)?.props.src;
  assert.ok(second && second !== first, '新图叠在旧图后面加载');
  assert.deepEqual(box.revoked, [], '新图还没换上之前不能释放旧地址');
  await modal.imgLoaded();
  assert.equal(imgOf(modal.tree)?.props.src, second, '新图加载解码好后换上');
  assert.equal(pendingOf(modal.tree), undefined);
  assert.deepEqual(box.revoked, [first], '新图换上以后释放旧地址');
  for (let n = 0; n < 10; n += 1) await modal.rerender(poll());
  assert.equal(box.draws, 2, '换完主题后背景轮询不再重画');
  modal.unmount();
  assert.deepEqual(box.revoked, [first, second], '关弹窗释放屏幕上的图');
});

test('选中轮次的正文真变了才重画，切去别的页签再切回来不重画', async () => {
  const modal = await open();
  const changed = structuredClone(ROUNDS);
  changed[0].agent.body = '档位已经排查完，结论改了';
  await modal.rerender({ allRounds: changed });
  assert.equal(box.draws, 2, '选中那轮的回答改了要重画');
  const other = structuredClone(changed);
  other[1].agent.body = '没选中的那轮改了';
  await modal.rerender({ allRounds: other });
  assert.equal(box.draws, 2, '没选中的轮次变了不重画');
  await modal.click('飞书文档');
  await modal.click('长图');
  assert.equal(box.draws, 2, '切回长图页签时内容没变不重画');
  modal.unmount();
});

test('选中正在回答的那一轮：背景轮询正文一直变长，飞书文档和网页两个预览都不重算（不会整页重载、滚回顶上）', async () => {
  reset();
  const live = () => {
    const rounds = structuredClone(ROUNDS);
    rounds[0].agent.status = 'running';
    return rounds;
  };
  const modal = mount({ topicTitle: '推理档位', subtitle: '专项负责人对话', initialRoundKey: 'r1', allRounds: live(), onClose: () => {} });
  await modal.settle();
  await modal.click('飞书文档');
  const docs = box.docRenders;
  for (let n = 1; n <= 10; n += 1) {
    const rounds = live();
    rounds[0].agent.body += '还在写'.repeat(n);
    await modal.rerender({ allRounds: rounds, onClose: () => {} });
  }
  assert.equal(box.docRenders, docs, `飞书文档预览重算了 ${box.docRenders - docs} 次`);
  await modal.click('网页');
  const webs = box.webRenders;
  for (let n = 1; n <= 10; n += 1) {
    const rounds = live();
    rounds[0].agent.body += '又写了'.repeat(n);
    await modal.rerender({ allRounds: rounds, onClose: () => {} });
  }
  assert.equal(box.webRenders, webs, `网页预览重算了 ${box.webRenders - webs} 次`);
  modal.unmount();
});

test('预览指纹只看内容：同样的 id 不同集合对象、不同顺序写法一样；只留有效 id', () => {
  const a = new Set(['t1-b2', 't0-b1']);
  const b = new Set(['t0-b1', 't1-b2']);
  assert.equal(idsKey(a), idsKey(b));
  assert.equal(idsKey(a, new Set(['t0-b1'])), JSON.stringify(['t0-b1']));
  assert.deepEqual([...idsOf(idsKey(a))].sort(), ['t0-b1', 't1-b2']);
  const parts = { rounds: 'sig', title: '标题', subtitle: '副', theme: 'dark', width: 740, autoRedact: true, redacted: idsKey(a), restored: idsKey(new Set()) };
  assert.equal(longImageKey(parts), longImageKey({ ...parts, redacted: idsKey(b) }));
  assert.notEqual(longImageKey(parts), longImageKey({ ...parts, theme: 'light' }));
  assert.notEqual(longImageKey(parts), longImageKey({ ...parts, width: 420 }));
});

test('预览账本：同一指纹不重复要、晚到的旧结果作废、失败可重要、旧图等新图显示后再放', () => {
  reset();
  const preview = new LongImagePreview();
  const s1 = preview.ask('k1');
  assert.ok(s1 > 0);
  assert.equal(preview.ask('k1'), 0, '同一指纹在画或画好了不再要');
  const s2 = preview.ask('k2');
  assert.equal(preview.latest(s1), false);
  assert.equal(preview.latest(s2), true);
  preview.failed(s2);
  assert.ok(preview.ask('k2') > 0, '画失败的指纹下次还能再要');
  preview.stage('u1');
  preview.showing('u1');
  preview.stage('u2');
  preview.stage('u3');
  preview.showing('u2');
  assert.deepEqual(box.revoked, [], '屏幕上换上的不是最新那张时先不放');
  preview.showing('u3');
  assert.deepEqual(box.revoked, ['u1', 'u2']);
  preview.close();
  assert.deepEqual(box.revoked, ['u1', 'u2', 'u3']);
});
