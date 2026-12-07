// 手机布局原语的几处判断（cv/m/gesture.ts）：底部弹层往下拖多少算关、横滑框两头要不要渐隐。
// 平台浮标在不在（cv/platformBadge.ts）：认 #root 下平台工具包挂的那颗胶囊，电脑和手机视口两种名字都认。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { hscrollFade, sheetDragClose, SHEET_CLOSE_DY, SHEET_FLICK_DY } from '../client/src/cv/m/gesture.ts';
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
