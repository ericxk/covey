// 看大图的缩放和取图结果（cv/zoom.ts、cv/TurnImages.tsx 的 gotOf）：主人反馈手机上图放不大、刚发的图显示“已过期，网页上只留 90 天”。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { RETRY_MS, gotOf, keep, notLoaded } from '../client/src/cv/imageGot.ts';
import { FIT, MAX_SCALE, SWIPE_PX, TAP_SCALE, clampView, isDoubleTap, pinch, swipeOf, toggleAt, transformOf, wheelScale, zoomAt, zoomed } from '../client/src/cv/zoom.ts';

const stage = { w: 390, h: 700 };
const img = { w: 320, h: 690 }; // 手机竖截图放进舞台

const near = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;

test('放大到点的位置：那一处图不动', () => {
  const p = { x: 100, y: -200 };
  const v = zoomAt(FIT, 2, p);
  // 图上原来在 p 的那一点：(p - x) / s 不变
  assert.ok(near((p.x - v.x) / v.s, p.x));
  assert.ok(near((p.y - v.y) / v.s, p.y));
});

test('收进范围：倍数 1 到最大，图比舞台大的一边不露空白，小的一边居中', () => {
  assert.deepEqual(clampView({ s: 0.5, x: 30, y: 40 }, stage, img), FIT);
  assert.equal(clampView({ s: 99, x: 0, y: 0 }, stage, img).s, MAX_SCALE);
  const v = clampView({ s: 2, x: 9999, y: -9999 }, stage, img);
  assert.equal(v.x, (320 * 2 - 390) / 2);
  assert.equal(v.y, -(690 * 2 - 700) / 2);
  const wide = clampView({ s: 1.1, x: 50, y: 0 }, stage, { w: 300, h: 200 });
  assert.equal(wide.x, 0, '放大后还比舞台窄：横向居中');
});

test('双指捏合：两指拉开一倍就放大一倍，图跟着两指中点走', () => {
  const v = pinch(FIT, { x: -50, y: 0 }, { x: 50, y: 0 }, { x: -100, y: 0 }, { x: 100, y: 0 });
  assert.ok(near(v.s, 2));
  assert.ok(near(v.x, 0) && near(v.y, 0), '中点没动');
  const moved = pinch(FIT, { x: -50, y: 0 }, { x: 50, y: 0 }, { x: -40, y: 30 }, { x: 60, y: 30 });
  assert.ok(near(moved.s, 1));
  assert.ok(near(moved.x, 10) && near(moved.y, 30), '两指一起挪：图跟着挪');
});

test('双击：没放大就放到 TAP_SCALE 倍，放大了就回原样', () => {
  const v = toggleAt(FIT, { x: 0, y: 100 }, stage, img);
  assert.equal(v.s, TAP_SCALE);
  assert.ok(zoomed(v));
  assert.deepEqual(toggleAt(v, { x: 0, y: 0 }, stage, img), FIT);
});

test('两下点击：300 毫秒、30 像素以内才算双击', () => {
  assert.equal(isDoubleTap(null, { t: 0, x: 0, y: 0 }), false);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 250, x: 10, y: 10 }), true);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 400, x: 0, y: 0 }), false);
  assert.equal(isDoubleTap({ t: 0, x: 0, y: 0 }, { t: 100, x: 80, y: 0 }), false);
});

test('没放大时左右滑换一张：要够远、以横向为主', () => {
  assert.equal(swipeOf(-SWIPE_PX - 1, 10), 1);
  assert.equal(swipeOf(SWIPE_PX + 1, 0), -1);
  assert.equal(swipeOf(20, 0), 0);
  assert.equal(swipeOf(80, 120), 0, '竖着滑不换');
});

test('滚轮：往上放大、往下缩小，触控板捏合（带 Ctrl）更灵', () => {
  assert.ok(wheelScale(1, -100, false) > 1);
  assert.ok(wheelScale(2, 100, false) < 2);
  assert.ok(wheelScale(1, -10, true) > wheelScale(1, -10, false));
});

test('变换写法', () => {
  assert.equal(transformOf({ s: 2, x: 10, y: -5 }), 'translate3d(10.0px, -5.0px, 0) scale(2.0000)');
});

test('取图结果：只有 410 是过期；404 是网页上没有、其余是暂时取不到，都写“没加载出来”、不记住、稍后再取', () => {
  assert.equal(gotOf(410), 'gone');
  assert.equal(gotOf(404), 'missing');
  for (const st of [undefined, 0, 500, 502, 503, 429]) assert.equal(gotOf(st), 'failed');
  assert.equal(notLoaded('missing'), true);
  assert.equal(notLoaded('failed'), true);
  assert.equal(notLoaded('gone'), false);
  assert.equal(notLoaded(null), false);
  assert.equal(keep('gone'), true);
  assert.equal(keep({ url: 'blob:x' }), true);
  assert.equal(keep('missing'), false);
  assert.equal(keep('failed'), false);
  assert.ok(RETRY_MS.length >= 2 && RETRY_MS.every((ms, i) => i === 0 || ms > RETRY_MS[i - 1]), '越等越久');
});
