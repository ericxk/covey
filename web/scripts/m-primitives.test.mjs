// 手机布局原语的几处判断（cv/m/gesture.ts）：底部弹层往下拖多少算关、横滑框两头要不要渐隐。
// 平台浮标在不在（cv/platformBadge.ts）：认 #root 下平台工具包挂的那颗胶囊，电脑和手机视口两种名字都认。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { hscrollFade, sheetDragClose, SHEET_CLOSE_DY, SHEET_FLICK_DY } from '../client/src/cv/m/gesture.ts';
import { BADGE_SELECTOR, badgeIn } from '../client/src/cv/platformBadge.ts';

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
