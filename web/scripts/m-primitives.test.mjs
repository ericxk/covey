// 手机布局原语的几处判断（cv/m/gesture.ts）：底部弹层往下拖多少算关、横滑框两头要不要渐隐。
// 平台浮标在不在（cv/platformBadge.ts）：认 #root 下平台工具包挂的那颗胶囊，电脑和手机视口两种名字都认。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  SHEET_CLOSE_DY,
  SHEET_DIR_LOCK_RATIO,
  SHEET_FLICK_DY,
  beginSheetBodyDrag,
  hasActiveSelection,
  hscrollFade,
  moveSheetBodyDrag,
  sheetDragClose,
  sheetDragOffset,
  sheetScrimOpacity,
} from '../client/src/cv/m/gesture.ts';
import { BADGE_SELECTOR, badgeIn } from '../client/src/cv/platformBadge.ts';

const require = createRequire(import.meta.url);
const ts = require('typescript');
const HERE = dirname(fileURLToPath(import.meta.url));

test('底部弹层：往下拖够远就关，往上拖、拖一点点不关', () => {
  assert.equal(sheetDragClose(SHEET_CLOSE_DY, 2000), true);
  assert.equal(sheetDragClose(SHEET_CLOSE_DY - 1, 2000), false);
  assert.equal(sheetDragClose(-200, 100), false);
  assert.equal(sheetDragClose(0, 10), false);
});

test('底部弹层：轻轻往下一甩也关，太短的抖动不算', () => {
  assert.equal(sheetDragClose(40, 50), true);
  assert.equal(sheetDragClose(SHEET_FLICK_DY - 1, 5), false);
  assert.equal(sheetDragClose(40, 400), false);
  assert.equal(sheetDragClose(40, 0), false);
});

test('横滑框：两头还有藏着的内容才渐隐，滑到头那一头不隐', () => {
  assert.deepEqual(hscrollFade(0, 300, 300), { start: false, end: false });
  assert.deepEqual(hscrollFade(0, 300, 300.6), { start: false, end: false });
  assert.deepEqual(hscrollFade(0, 300, 900), { start: false, end: true });
  assert.deepEqual(hscrollFade(200, 300, 900), { start: true, end: true });
  assert.deepEqual(hscrollFade(600, 300, 900), { start: true, end: false });
  assert.deepEqual(hscrollFade(599.5, 300, 900), { start: true, end: false });
});

test('平台浮标：电脑和手机视口两种名字都认，别的节点不算', () => {
  const root = (attr) => ({ querySelector: (sel) => (sel === BADGE_SELECTOR && attr && /-watermark(-mobile)?$/u.test(attr) ? {} : null) });
  assert.equal(badgeIn(root('x-watermark')), true);
  assert.equal(badgeIn(root('x-watermark-mobile')), true);
  assert.equal(badgeIn(root('')), false);
  assert.equal(badgeIn(null), false);
  assert.match(BADGE_SELECTOR, /\$="-watermark"\]/u);
  assert.match(BADGE_SELECTOR, /\$="-watermark-mobile"\]/u);
});

test('Sheet 聚焦副作用不依赖 onClose（Esc 走 ref），防止父层重渲染抢走改名与分享输入框焦点', () => {
  const sheetPath = join(HERE, '..', 'client', 'src', 'cv', 'm', 'Sheet.tsx');
  const src = readFileSync(sheetPath, 'utf8');
  const sf = ts.createSourceFile(sheetPath, src, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const effects = [];
  const walk = (n) => {
    if (ts.isCallExpression(n) && ts.isIdentifier(n.expression) && n.expression.text === 'useEffect') {
      const bodyText = n.arguments[0] ? src.slice(n.arguments[0].pos, n.arguments[0].end) : '';
      const depsNode = n.arguments[1];
      if (bodyText.includes('.focus(') && bodyText.includes('Escape')) {
        const deps = depsNode && ts.isArrayLiteralExpression(depsNode)
          ? depsNode.elements.map((e) => src.slice(e.pos, e.end).trim())
          : null;
        effects.push({ bodyText, deps });
      }
    }
    ts.forEachChild(n, walk);
  };
  walk(sf);
  assert.equal(effects.length, 1, 'Sheet.tsx 必须且仅有一处聚焦与 Esc 监听的 useEffect');
  assert.deepEqual(effects[0].deps, ['open'], `聚焦 useEffect 依赖只能是 [open]，不能包含 onClose，当前为 ${JSON.stringify(effects[0].deps)}`);
  assert.match(effects[0].bodyText, /\.current\(\)/u, 'Esc 回调须通过 ref.current() 调用最新 onClose');
  assert.doesNotMatch(effects[0].bodyText, /\bonClose\s*\(/u, '聚焦 useEffect 内不得直接闭合调用 onClose');
});

test('底部抽屉正文滚顶接管下拉关闭：scrollTop<=0 接管、1.3 方向锁定、选区保护与阻尼回弹', () => {
  assert.equal(SHEET_DIR_LOCK_RATIO, 1.3);

  // 1. 正在选字保护：非折叠且有选中文本时拒绝接管
  assert.equal(hasActiveSelection({ isCollapsed: false, toString: () => '选中的文字' }), true);
  assert.equal(hasActiveSelection({ isCollapsed: true, toString: () => '' }), false);
  assert.equal(hasActiveSelection({ isCollapsed: false, toString: () => '   ' }), false);
  assert.equal(hasActiveSelection(null), false);

  // 2. scrollTop > 0 时不允许接管下拉关闭
  const notAtTop = beginSheetBodyDrag({ x: 120, y: 200, at: 100, atTop: false, selecting: false });
  assert.equal(notAtTop, null, '正文未滚到顶部时不得启动下拉关闭手势');

  // 3. 正在选字时不启动接管
  const selectingStart = beginSheetBodyDrag({ x: 120, y: 200, at: 100, atTop: true, selecting: true });
  assert.equal(selectingStart, null, '存在文本选区时不得启动下拉关闭手势');

  // 4. 横滑或斜滑（dy / |dx| < 1.3）锁为原生滚动，不劫持横向滑块
  const horiz = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  assert.ok(horiz);
  const horizStep = moveSheetBodyDrag(horiz, { x: 130, y: 235, at: 130, atTop: true, selecting: false });
  assert.equal(horizStep.state.mode, 'scroll', 'dy=35, dx=30（比值 1.17 < 1.3）必须让给滚动');
  assert.equal(horizStep.offset, 0);

  // 5. 向上拖（dy < 0）锁为滚动
  const up = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  const upStep = moveSheetBodyDrag(up, { x: 101, y: 185, at: 120, atTop: true, selecting: false });
  assert.equal(upStep.state.mode, 'scroll');

  // 6. 滚到顶后竖直向下拖（dy / |dx| >= 1.3）接管拖拽并平滑阻尼 + 联动遮罩透明度
  const down = beginSheetBodyDrag({ x: 100, y: 200, at: 100, atTop: true, selecting: false });
  const lockStep = moveSheetBodyDrag(down, { x: 105, y: 220, at: 130, atTop: true, selecting: false });
  assert.equal(lockStep.state.mode, 'drag', 'dy=20, dx=5（比值 4 >= 1.3）必须接管下拉关闭');
  assert.ok(lockStep.offset > 0 && lockStep.offset <= 20);
  const farStep = moveSheetBodyDrag(lockStep.state, { x: 108, y: 420, at: 260, atTop: true, selecting: false });
  assert.equal(farStep.state.mode, 'drag');
  assert.ok(farStep.offset < 220 && farStep.offset > SHEET_CLOSE_DY, '超过阈值后应带阻尼衰减而非生硬直拉');
  assert.ok(sheetDragOffset(220) < 220 && sheetDragOffset(0) === 0);
  assert.ok(sheetScrimOpacity(farStep.offset, 500) < 1 && sheetScrimOpacity(farStep.offset, 500) >= 0.35);

  // 7. Sheet.tsx 与 primitives.css 接线守卫
  const sheetSrc = readFileSync(join(HERE, '..', 'client', 'src', 'cv', 'm', 'Sheet.tsx'), 'utf8');
  const primCss = readFileSync(join(HERE, '..', 'client', 'src', 'cv', 'm', 'primitives.css'), 'utf8');
  assert.match(sheetSrc, /beginSheetBodyDrag/u, 'Sheet.tsx 须接入正文滚顶接管下拉手势');
  assert.match(sheetSrc, /touchmove/u, 'Sheet.tsx 须监听非 passive touchmove 以在 iOS WebKit 接管滚顶下滑');
  assert.match(sheetSrc, /is-spring/u, 'Sheet.tsx 取消下拉时须触发平滑阻尼回弹');
  assert.match(primCss, /\.m-sheet\.is-entered,\.cv \.m-scrim\.is-entered\{animation:none\}/u, '首次入场后须锁定 is-entered 避免移除 is-spring 时重播入场动画');
  assert.match(primCss, /\.m-sheet\.is-spring/u, 'primitives.css 须在 @layer ui 内定义平滑回弹过渡');
  assert.match(primCss, /\.m-sheet\.is-dragging\{[^}]*animation:none/u, '拖拽态须取消入场动画，防止 forwards/both 锁死 transform');
  assert.doesNotMatch(primCss, /animation:m-sheet-in[^;]*(both|forwards)/u, '.m-sheet 入场动画不得用 both/forwards 锁住 transform');
  assert.match(sheetSrc, /addEventListener\('animationend',\s*lockSheet\)/u, 'Sheet.tsx 须在首次 animationend 后锁定 is-entered');
  assert.match(sheetSrc, /addEventListener\('animationend',\s*lockScrim\)/u, 'Sheet.tsx 须在遮罩首次 animationend 后锁定 is-entered');
  assert.match(sheetSrc, /sheetEl\.classList\.add\('is-entered',\s*'is-dragging'\)/u, '入场中途开始下拉时须立即锁定 is-entered 防止松手回弹重播入场动画');
  assert.match(sheetSrc, /useState<boolean>\(false\)/u, 'Sheet.tsx 须用 React 状态维护 entered，防止父组件改 className 冲掉 is-entered');
  assert.match(sheetSrc, /data-entered=\{entered \? '1' : undefined\}/u, 'Sheet.tsx 须输出 data-entered 锁住入场动画');
  assert.match(primCss, /\.m-sheet\[data-entered="1"\],\.cv \.m-scrim\[data-entered="1"\]\{animation:none\}/u, 'primitives.css 须按 data-entered="1" 关闭入场动画');
});
