// 保活池藏起来的页里，虚拟列表不量尺寸（client/src/lib/virtualHidden.ts）。
// 手机上话题列表一直挂在保活池里，从它切走时整页 display:none：行高、滚动区量出来都是 0，虚拟器连着几十轮“量 → 通知重画 → 再量”，
// 超过 React 50 层嵌套更新的上限，页面报 React #185 白屏。这里用虚拟器本身（@tanstack/virtual-core）把那一下切页照样走一遍。
// 跑：npm run test:virtualhidden
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Virtualizer, elementScroll, measureElement, observeElementOffset, observeElementRect } from '@tanstack/react-virtual';
import { measureShown, observeRectShown, shown } from '../client/src/lib/virtualHidden.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const ROW = 61;            // 话题列表一行（TopicsPage.tsx ROW_H）
const REACT_LIMIT = 50;    // React 连着嵌套更新超过 50 次就报 #185

/**
 * 一个话题列表：rows 行、一屏 874 高、先滚到 scrollTo，再藏起来（display:none）。
 * 每次“提交”给看得见的每一行挂一次 ref、量一次（React Router 的 Link 每次渲染都换一个合并后的 ref，提交时 React 就重挂），
 * 量完虚拟器通知了重画，就算一轮嵌套更新，再提交一次，直到不再通知。返回藏起来以后连着通知了几轮。
 */
function hideList({ guarded, rows = 1251, scrollTo = 0 }) {
  const view = { shown: true };
  const win = {
    requestAnimationFrame: () => 0, cancelAnimationFrame: () => {}, setTimeout, clearTimeout,
    addEventListener: () => {}, removeEventListener: () => {}, performance,
  };
  // 滚动区的大小虚拟器只在挂上时读一次，之后靠尺寸监听（这里没有，浏览器里要等这次提交以后才送到）：切走那一下它手里还是 874
  const scroller = {
    scrollTop: 0, scrollLeft: 0, ownerDocument: { defaultView: win },
    get clientWidth() { return view.shown ? 402 : 0; },
    get clientHeight() { return view.shown ? 874 : 0; },
    addEventListener: () => {}, removeEventListener: () => {},
    getClientRects: () => (view.shown ? [{}] : []),
    getBoundingClientRect: () => (view.shown ? { width: 402, height: 874, top: 0 } : { width: 0, height: 0, top: 0 }),
    scrollTo({ top }) { if (view.shown) this.scrollTop = Math.max(0, top); },
  };
  const els = new Map();
  const rowEl = (i) => {
    if (!els.has(i)) {
      els.set(i, {
        isConnected: true,
        getAttribute: () => String(i),
        get offsetHeight() { return view.shown ? ROW : 0; },
        getClientRects: () => (view.shown ? [{}] : []),
      });
    }
    return els.get(i);
  };
  let onScroll = null;
  let notified = 0;
  const v = new Virtualizer({
    count: rows,
    getScrollElement: () => scroller,
    estimateSize: () => ROW,
    getItemKey: (i) => `t${i}`,
    overscan: 8,
    initialRect: { width: 0, height: 874 },
    scrollToFn: elementScroll,
    observeElementOffset: (_v, cb) => { onScroll = cb; cb(scroller.scrollTop, false); return () => {}; },
    observeElementRect: guarded ? observeRectShown : observeElementRect,
    measureElement: guarded ? measureShown : measureElement,
    onChange: () => { notified++; },
  });
  v._didMount();
  v._willUpdate();
  const commitUntilQuiet = () => {
    let rounds = 0;
    for (; rounds < 200; rounds++) {
      const before = notified;
      for (const it of v.getVirtualItems()) v.measureElement(rowEl(it.index));
      if (notified === before) break;
    }
    return rounds;
  };
  commitUntilQuiet();
  if (scrollTo) {
    scroller.scrollTop = scrollTo;
    onScroll(scrollTo, false);
    commitUntilQuiet();
  }
  const drawn = v.getVirtualItems().length;
  // 切走：这一页 display:none，接着每次提交重挂行的 ref
  view.shown = false;
  const rounds = commitUntilQuiet();
  return { rounds, drawn, drawnHidden: v.getVirtualItems().length };
}

test('改前：话题列表藏起来以后，量出来的 0 让虚拟器连着通知重画超过 React 的 50 轮上限（线上 React #185 白屏）', () => {
  // 列表在顶上和往下滚过一段（模型里分别是 55、52 轮，藏着时挂上 600 多行）
  for (const scrollTo of [0, 3000]) {
    const r = hideList({ guarded: false, scrollTo });
    assert.ok(r.rounds > REACT_LIMIT, `滚到 ${scrollTo}：连着 ${r.rounds} 轮`);
    assert.ok(r.drawnHidden > r.drawn * 10, `滚到 ${scrollTo}：藏着时挂上了 ${r.drawnHidden} 行（露着时 ${r.drawn} 行）`);
  }
});

test('改后：藏着时行高沿用现有的、滚动区的 0×0 不报，切走那一下一轮都不多画，挂着的行不变', () => {
  for (const scrollTo of [0, 3000, 30000]) {
    const r = hideList({ guarded: true, scrollTo });
    assert.equal(r.rounds, 0, `滚到 ${scrollTo}`);
    assert.equal(r.drawnHidden, r.drawn, `滚到 ${scrollTo}`);
  }
});

test('露着的元素照常量真的尺寸；藏着的用虚拟器里现有的高度，没有就用估计值', () => {
  const v = {
    options: { estimateSize: () => 48, useCachedMeasurements: false, horizontal: false, getItemKey: (i) => i },
    itemSizeCache: new Map(),
    measurementsCache: [{ size: 72 }],
    indexFromElement: (el) => Number(el.getAttribute('data-index')),
  };
  const el = (i, visible, h) => ({ getAttribute: () => String(i), getClientRects: () => (visible ? [{}] : []), offsetHeight: h });
  assert.equal(shown(el(0, true, 0)), true);
  assert.equal(shown(el(0, false, 0)), false);
  assert.equal(measureShown(el(0, true, 90), undefined, v), 90);
  assert.equal(measureShown(el(0, true, 0), { borderBoxSize: [{ blockSize: 64.4 }] }, v), 64);
  assert.equal(measureShown(el(0, false, 0), { borderBoxSize: [{ blockSize: 0 }] }, v), 72);
  assert.equal(measureShown(el(3, false, 0), undefined, v), 48);
});

test('虚拟列表用的就是这两个：量行高、看滚动区大小，列表在滚动区里的位置藏着时也不量', () => {
  const src = readFileSync(join(WEB, 'client/src/lib/virtual.tsx'), 'utf8');
  assert.match(src, /import \{ measureShown, observeRectShown, shown \} from '\.\/virtualHidden';/u);
  assert.match(src, /measureElement: measureShown,\n\s+observeElementRect: observeRectShown,/u);
  assert.match(src, /if \(!el \|\| !sc \|\| !shown\(sc\)\) return;/u);
  assert.match(src, /if \(!b \|\| !s \|\| !shown\(s\)\) return;/u);
  // 每行的属性按序号留着同一个对象：虚拟器自己重画时 React.memo 的行跳过，行里的 Link 不换 ref、不重新量
  assert.match(src, /rowProps\.current\.set\(vi\.index, \(p = \{ ref: v\.measureElement, 'data-index': vi\.index \}\)\)/u);
  assert.doesNotMatch(src, /row\(items\[vi\.index\], vi\.index, \{ ref: v\.measureElement/u);
});

test('虚拟列表挂载进已滚动容器时须以 initialOffset 继承当前 scrollTop，绝不把外层滚回 0', () => {
  const win = {
    requestAnimationFrame: () => 0, cancelAnimationFrame: () => {}, setTimeout, clearTimeout,
    addEventListener: () => {}, removeEventListener: () => {}, performance,
  };
  const mountInScrolled = ({ withInitialOffset }) => {
    const calls = [];
    const scroller = {
      scrollTop: 1360,
      scrollLeft: 0,
      clientWidth: 260,
      clientHeight: 718,
      scrollHeight: 2400,
      ownerDocument: { defaultView: win },
      addEventListener: () => {},
      removeEventListener: () => {},
      getClientRects: () => [{}],
      getBoundingClientRect: () => ({ width: 260, height: 718, top: 0 }),
      scrollTo(opts) {
        const top = typeof opts === 'object' ? opts.top : opts;
        calls.push(top);
        this.scrollTop = Math.max(0, top);
      },
    };
    const v = new Virtualizer({
      count: 60,
      getScrollElement: () => scroller,
      estimateSize: () => 32,
      getItemKey: (i) => `t${i}`,
      overscan: 8,
      ...(withInitialOffset ? { initialOffset: () => scroller.scrollTop } : {}),
      initialRect: { width: 260, height: 718 },
      scrollToFn: elementScroll,
      observeElementOffset,
      observeElementRect: observeRectShown,
      measureElement: measureShown,
      onChange: () => {},
    });
    v._didMount();
    v._willUpdate();
    return { afterTop: scroller.scrollTop, calls };
  };

  const withoutGuard = mountInScrolled({ withInitialOffset: false });
  assert.equal(withoutGuard.afterTop, 0, '不传 initialOffset 时 @tanstack/virtual-core 会将已滚动容器归零');
  assert.ok(withoutGuard.calls.includes(0), '不传 initialOffset 时会调用 scrollTo({ top: 0 })');

  const withGuard = mountInScrolled({ withInitialOffset: true });
  assert.equal(withGuard.afterTop, 1360, '传入 initialOffset 后必须保持原 scrollTop=1360 不跳动');
  assert.equal(withGuard.calls.includes(0), false, '传入 initialOffset 后绝不得调用 scrollTo({ top: 0 })');
});

test('结构守卫：1.0 与 2.0 全部 useVirtualizer 调用点均须传 initialOffset，且 Sidebar 接入翻转保滚与展开锚点', () => {
  const walkTs = (dir) => {
    const out = [];
    for (const name of readdirSync(dir)) {
      const full = join(dir, name);
      const st = statSync(full);
      if (st.isDirectory()) out.push(...walkTs(full));
      else if (/\.(?:ts|tsx)$/u.test(name)) out.push(full);
    }
    return out;
  };
  const roots = [join(WEB, 'client', 'src'), join(WEB, 'v2', 'src')];
  let totalCalls = 0;
  for (const root of roots) {
    for (const file of walkTs(root)) {
      const text = readFileSync(file, 'utf8');
      const re = /useVirtualizer(?:<[^>]+>)?\(\{([\s\S]*?)\}\);/gu;
      let m;
      while ((m = re.exec(text)) !== null) {
        totalCalls += 1;
        assert.match(
          m[1],
          /\binitialOffset\s*:/u,
          `${file} 中的 useVirtualizer 调用缺少 initialOffset，挂载进已滚动容器时会把 scrollTop 归零`,
        );
      }
    }
  }
  assert.ok(totalCalls >= 5, `应扫描到 1.0 与 2.0 全部 useVirtualizer 调用（实际 ${totalCalls} 处）`);

  const virtualSrc = readFileSync(join(WEB, 'client', 'src', 'lib', 'virtual.tsx'), 'utf8');
  assert.match(virtualSrc, /export function currentScrollOffset\b/u);
  assert.match(virtualSrc, /export function usePreserveScrollOnSwitch\b/u);

  const sidebarSrc = readFileSync(join(WEB, 'client', 'src', 'cv', 'Sidebar.tsx'), 'utf8');
  assert.match(sidebarSrc, /usePreserveScrollOnSwitch\(scroller,\s*useVirtual\)/u, 'GroupTopicList 须在虚拟化模式切换时保住外层滚动位置');
  assert.match(sidebarSrc, /expandAnchorKeys:/u, 'GroupTopicList 须在展开态锁定 expandAnchorKeys，防止点击已展开行挤出新行或挪动分割线');
});
