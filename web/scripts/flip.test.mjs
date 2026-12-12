// 列表里的东西挪位置时滑过去（T1002，cv/flip.ts 的 moves）：哪些要滑、滑多少，哪些淡入，哪些不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { moves } from '../client/src/cv/flip.ts';

const a = { n: 'a' };
const b = { n: 'b' };
const c = { n: 'c' };

test('上面插进来一件：下面的从原位置滑下去，新的淡入', () => {
  const before = new Map([[a, 0], [b, 60]]);
  const after = new Map([[c, 0], [a, 60], [b, 120]]);
  assert.deepEqual(moves(before, after, 1000), [{ el: c, dy: null }, { el: a, dy: -60 }, { el: b, dy: -60 }]);
});

test('没挪、只挪了 1px（字宽抖动）的不动', () => {
  assert.deepEqual(moves(new Map([[a, 10], [b, 50]]), new Map([[a, 10], [b, 51]]), 1000), []);
});

test('一下挪得比一屏半还远的不滑（是整页换了，不是挪了一截）', () => {
  assert.deepEqual(moves(new Map([[a, 0]]), new Map([[a, 2000]]), 1200), []);
});

test('往上挪（上面那件做完拿掉了）也滑', () => {
  assert.deepEqual(moves(new Map([[a, 0], [b, 60]]), new Map([[b, 0]]), 1000), [{ el: b, dy: 60 }]);
});

test('只有增删、换序才量了比（T1081）：同一批元素同样顺序（只改了字）不起动画', async () => {
  const { sameOrder } = await import('../client/src/cv/flip.ts');
  assert.equal(sameOrder([a, b], [a, b]), true);
  assert.equal(sameOrder([a, b], [b, a]), false);
  assert.equal(sameOrder([a, b], [a, b, c]), false);
  assert.equal(sameOrder([], []), true);
});

test('一下冒出太多、刚挂上、冷启静默期都不动画（T1081 二期：侧栏展开一次起 80 多个 WAAPI 动画，INP 592 毫秒）', async () => {
  const { flipAnimates, FLIP_MAX_ADDED } = await import('../client/src/cv/flip.ts');
  assert.equal(FLIP_MAX_ADDED, 8);
  assert.equal(flipAnimates(10, 1, false), true, '平常一两件增删照旧滑');
  assert.equal(flipAnimates(0, 1, false), false, '上一次没有东西（刚展开、刚挂上）');
  assert.equal(flipAnimates(10, 9, false), false, '一下冒出 9 个（展开侧栏、展开“其余 N 个”）');
  assert.equal(flipAnimates(10, 1, true), false, '冷启静默期');
});

test('冷启静默期（T1089 补）：线上快照到了再等 600 毫秒；离线冷启（一直没到）挂上后满 3 秒照样放开；两样都不超过 3 秒', async () => {
  const { bootQuietLeft, BOOT_QUIET_MS, BOOT_QUIET_MAX_MS } = await import('../client/src/lib/bootQuiet.ts');
  assert.equal(BOOT_QUIET_MS, 600);
  assert.equal(BOOT_QUIET_MAX_MS, 3000);
  assert.equal(bootQuietLeft(false, 1000, 1000), 3000, '刚挂上、还没取到：最多等 3 秒');
  assert.equal(bootQuietLeft(false, 1000, 3500), 500);
  assert.equal(bootQuietLeft(false, 1000, 9000), 0, '早过了 3 秒');
  assert.equal(bootQuietLeft(true, 1000, 1200), 600, '取到了：再等 600 毫秒');
  assert.equal(bootQuietLeft(true, 1000, 3700), 300, '取到时已快满 3 秒：不超过 3 秒');
});

test('useFlip 去掉 characterData 监听且仅测量视口内元素，不击穿 content-visibility: auto', async () => {
  const { readFileSync } = await import('node:fs');
  const flipMod = await import('../client/src/cv/flip.ts');
  const src = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');

  assert.doesNotMatch(src, /characterData\s*:\s*true/u, 'useFlip 的 MutationObserver 不得监听 characterData');
  assert.equal(typeof flipMod.collectVisibleOffsets, 'function', 'flip.ts 须导出视口内测量纯函数 collectVisibleOffsets');

  const measured = [];
  const mkEl = (id, top, height = 30) => ({
    id,
    getBoundingClientRect() {
      measured.push(id);
      return { top, bottom: top + height, height };
    },
  });
  const box = {
    scrollTop: 100,
    clientHeight: 300,
    getBoundingClientRect: () => ({ top: 100, bottom: 400, height: 300 }),
  };
  const eAbove = mkEl('above', -40);
  const eIn1 = mkEl('in1', 120);
  const eIn2 = mkEl('in2', 360);
  const eBelow1 = mkEl('below1', 520);
  const eBelow2 = mkEl('below2', 900);
  const all = [eAbove, eIn1, eIn2, eBelow1, eBelow2];

  // 1. 有 IntersectionObserver 维护的 visibleSet 时：完全不调用视口外元素的 getBoundingClientRect
  measured.length = 0;
  const withVis = flipMod.collectVisibleOffsets(box, all, {
    visible: new Set([eIn1, eIn2]),
    viewportHeight: 900,
  });
  assert.deepEqual(measured, ['in1', 'in2'], '已由 visibleSet 过滤时绝不测量视口外元素');
  assert.deepEqual([...withVis.keys()], [eIn1, eIn2]);
  assert.equal(withVis.get(eIn1), 120);
  assert.equal(withVis.get(eIn2), 360);

  // 2. 无 visibleSet 兜底路径：仅收录视口内条目并在跌出视口底部后提前中止扫描
  measured.length = 0;
  const fallback = flipMod.collectVisibleOffsets(box, all, { viewportHeight: 900, margin: 0 });
  assert.deepEqual([...fallback.keys()], [eIn1, eIn2], '兜底路径只收录视口内元素');
  assert.equal(measured.includes('below2'), false, '越过视口底部后应提前终止后续元素测量');
});

test('看板多点防飘移守卫：flip.ts 统一坐标系原点、Board.tsx 去除右栏双监听并静默按钮点击、GlideMenu 仅键盘聚焦留框', async () => {
  const { readFileSync } = await import('node:fs');
  const flipSrc = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');
  const boardSrc = readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  const motionSrc = readFileSync(new URL('../client/src/components/ui/motion.tsx', import.meta.url), 'utf8');

  assert.doesNotMatch(flipSrc, /rootBounds\?\.top/u, 'IntersectionObserver 不得把带 rootMargin 偏移的 rootBounds.top 当作容器原点');
  assert.match(flipSrc, /box\.getBoundingClientRect\(\)\.top - box\.scrollTop/u, 'IO 与 collectVisibleOffsets 须使用同一容器坐标原点');
  assert.doesNotMatch(boardSrc, /useFlip\(mainRef,\s*'[^']*\.br-card/u, 'flipMain 不得重复监听右侧栏 .br-card/.br-drow');
  assert.match(boardSrc, /holdStill\(450\)/u, '看板按钮操作须在 300ms 切换门闸期间静默 FLIP 防误滑');
  assert.match(motionSrc, /:focus-visible/u, 'GlideMenu 离开时仅键盘 focus-visible 保留滑框，鼠标点击不残影');
  // 浏览器滚动锚定补偿 scrollShift=+44 时：视口内未真实移动的卡片 dy=0 不起动画，下方真实上移 60px 的行精准滑 +60px
  const beforeAnchor = new Map([[a, 197], [b, 621]]);
  const afterAnchor = new Map([[a, 241], [b, 605]]);
  assert.deepEqual(moves(beforeAnchor, afterAnchor, 1000, 44), [{ el: b, dy: 60 }]);
});

test('侧栏切话题防跳动回归守卫：useFlip 微任务绘制前结算、叶级选择器齐步无嵌套、路由与侧栏点击静默锚定、窄侧栏静默提示单行不折', async () => {
  const { readFileSync } = await import('node:fs');
  const postcss = (await import('postcss')).default;
  const sideGroupMod = await import('../client/src/cv/sideGroupTopics.ts');
  const flipSrc = readFileSync(new URL('../client/src/cv/flip.ts', import.meta.url), 'utf8');
  const sideSrc = readFileSync(new URL('../client/src/cv/Sidebar.tsx', import.meta.url), 'utf8');
  const cssSrc = readFileSync(new URL('../client/src/cv/desktop-v4.css', import.meta.url), 'utf8');

  // 1. flip.ts 在 MutationObserver 微任务里同步结算，避免推迟到下一帧 rAF 先闪到新位置再回拽
  assert.match(flipSrc, /new MutationObserver\(settle\)/u, 'useFlip 须在 MutationObserver 微任务内直接调用 settle，避免 1 帧闪跳回拽');
  assert.doesNotMatch(flipSrc, /requestAnimationFrame\(settle\)/u, 'useFlip 不得把 settle 推迟到下一帧 requestAnimationFrame');
  assert.match(flipSrc, /if \(!box\.isConnected\) return;/u, 'settle 须先检查容器是否仍在文档树内');

  // 2. 侧栏 FLIP 选择器覆盖全部叶级行（含分组头与静默组尾）且绝不包含裸 .a-tp（防止与 .a-tpw 父子双倍叠加位移）
  assert.equal(typeof sideGroupMod.SIDEBAR_FLIP_SELECTOR, 'string', 'sideGroupTopics.ts 须导出 SIDEBAR_FLIP_SELECTOR');
  const parts = sideGroupMod.SIDEBAR_FLIP_SELECTOR.split(',').map((s) => s.trim()).filter(Boolean);
  for (const required of ['.sec', '.ss-more', '.a-grph', '.a-tpw', '.a-exp-div', '.a-gfoot', '.a-loadmore', '.a-archive-toggle']) {
    assert.ok(parts.includes(required), `SIDEBAR_FLIP_SELECTOR 缺少关键叶级行 ${required}`);
  }
  assert.equal(parts.includes('.a-tp'), false, 'SIDEBAR_FLIP_SELECTOR 不得含裸 .a-tp，避免与外层 .a-tpw 父子嵌套叠加位移');
  assert.equal(parts.includes('.a-grp'), false, 'SIDEBAR_FLIP_SELECTOR 不得含整组 .a-grp，避免与内部 .a-grph/.a-tpw 嵌套叠加');
  assert.match(sideSrc, /useFlip<HTMLDivElement>\(SIDEBAR_FLIP_SELECTOR\)/u, 'Sidebar 须直接使用 SIDEBAR_FLIP_SELECTOR 挂载 useFlip');

  // 3. 路由切换、侧栏内点击与筛选切换均静默 FLIP，并在 useLayoutEffect 绘制前锚定被点击导航行
  assert.match(sideSrc, /useLayoutEffect\(\(\) => \{[\s\S]{0,600}holdStill\(SIDEBAR_CLICK_STILL_MS\)[\s\S]{0,600}box\.scrollTop \+= moved;[\s\S]{0,120}\}, \[loc\.pathname, loc\.search\]\);/u, 'Sidebar 须在路由切换的 useLayoutEffect 中静默 FLIP 并在绘制前锚定点击行');
  assert.match(sideSrc, /onClickCapture=\{onSideScrollClickCapture\}/u, '侧栏滚动区须在捕获阶段拦截点击静默 FLIP 并记录锚点行');
  assert.match(sideSrc, /onClick=\{\(\) => setActiveOnlyStill\(false\)\}/u, '切「全部」筛选须静默 FLIP');
  assert.match(sideSrc, /onClick=\{\(\) => setActiveOnlyStill\(\(v: boolean\) => !v\)\}/u, '切「只看活跃」筛选须静默 FLIP');
  assert.match(sideSrc, /data-testid="side-group-hidden-calm"[\s\S]{0,180}className="a-gfoot-note"\s+title=\{`已隐藏 \$\{sel\.hiddenCalmCount\} 个静默话题`\}/u, '静默提示行须提供完整文案 title 供窄侧栏悬停查看');

  // 4. 窄侧栏 .a-gfoot-calm / .a-gfoot-note / .a-gfoot-btn / .a-gfoot-done 单行与省略守卫
  const root = postcss.parse(cssSrc);
  const rules = new Map();
  root.walkRules((rule) => {
    const decls = Object.fromEntries(rule.nodes.filter((n) => n.type === 'decl').map((d) => [d.prop, d.value.trim()]));
    for (const sel of rule.selectors) {
      rules.set(sel.replace(/\s+/gu, ' ').trim(), { ...(rules.get(sel.replace(/\s+/gu, ' ').trim()) ?? {}), ...decls });
    }
  });
  const calm = rules.get('.cv:not(.m) .a-side .a-gfoot-calm');
  assert.ok(calm, 'desktop-v4.css 须声明 .a-gfoot-calm 规则');
  assert.equal(calm['justify-content'], 'space-between');
  assert.equal(calm['min-height'], '28px');

  const note = rules.get('.cv:not(.m) .a-side .a-gfoot-note');
  assert.ok(note, 'desktop-v4.css 须声明 .a-gfoot-note 规则防止图标按块级折行');
  assert.equal(note.display, 'inline-flex');
  assert.equal(note['align-items'], 'center');
  assert.equal(note['min-width'], '0');
  assert.equal(note['white-space'], 'nowrap');

  const noteSpan = rules.get('.cv:not(.m) .a-side .a-gfoot-note > span');
  assert.ok(noteSpan, 'desktop-v4.css 须为 .a-gfoot-note > span 配置单行省略');
  assert.equal(noteSpan['white-space'], 'nowrap');
  assert.equal(noteSpan['text-overflow'], 'ellipsis');
  assert.equal(noteSpan.overflow, 'hidden');

  const noteSvg = rules.get('.cv:not(.m) .a-side .a-gfoot-note svg');
  assert.ok(noteSvg, 'desktop-v4.css 须锁定 .a-gfoot-note svg 尺寸与 flex: none');
  assert.equal(noteSvg.width, '12px');
  assert.equal(noteSvg.height, '12px');
  assert.equal(noteSvg.flex, 'none');

  const footBtn = rules.get('.cv:not(.m) .a-side .a-gfoot-btn');
  assert.ok(footBtn, 'desktop-v4.css 须声明 .a-gfoot-btn');
  assert.equal(footBtn['white-space'], 'nowrap');
  assert.equal(footBtn.flex, 'none');

  const footDone = rules.get('.cv:not(.m) .a-side .a-gfoot-done');
  assert.ok(footDone, 'desktop-v4.css 须声明 .a-gfoot-done 单行省略');
  assert.equal(footDone['white-space'], 'nowrap');
  assert.equal(footDone['text-overflow'], 'ellipsis');
});
