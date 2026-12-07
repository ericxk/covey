// 看大图的缩放和取图结果（cv/zoom.ts、cv/TurnImages.tsx 的 gotOf）：用户反馈手机上图放不大、刚发的图显示“已过期，网页上只留 90 天”。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { RETRY_MS, createImagePool, gotOf, keep, notLoaded, retryAfterMs } from '../client/src/cv/imageGot.ts';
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

test('Retry-After 解析：支持秒数和 HTTP 日期，非法或缺失时回退默认等待时长', () => {
  assert.equal(retryAfterMs({ 'retry-after': '5' }, 2000), 5000);
  assert.equal(retryAfterMs({ 'Retry-After': '0' }, 2000), 500, '低于下限时钳制到 500ms');
  assert.equal(retryAfterMs({ 'retry-after': '999' }, 2000), 60_000, '高于上限时钳制到 60s');
  const now = Date.parse('2026-12-07T06:00:00Z');
  assert.equal(retryAfterMs({ 'retry-after': 'Mon, 07 Dec 2026 06:00:08 GMT' }, 2000, now), 8000);
  assert.equal(retryAfterMs({ 'retry-after': 'bad-value' }, 2000, now), 2000);
  assert.equal(retryAfterMs(undefined, 2000, now), 2000);
});

test('图片缓存池：引用计数保护仍在显示的图不被容量淘汰，卸载后按 LRU 回收，同时限制并发数与取消排队', async () => {
  const revoked = [];
  const started = [];
  const gates = new Map();
  const pool = createImagePool({
    limit: 2,
    maxConcurrent: 2,
    fetchImage: (id) => {
      started.push(id);
      return new Promise((resolve) => {
        gates.set(id, resolve);
      });
    },
    revoke: (u) => revoked.push(u),
  });

  // 同时请求 3 张：并发上限 2，第 3 张排队不立刻发请求
  const l1 = pool.acquire('a:thumb', 'a');
  const l2 = pool.acquire('b:thumb', 'b');
  const l3 = pool.acquire('c:thumb', 'c');
  assert.deepEqual(started, ['a', 'b'], '并发上限为 2，第 3 张先排队');
  assert.equal(pool.stats().queued, 1);

  // c 还在排队时组件卸载：直接取消排队，不发多余请求
  l3.release();
  const r3 = await l3.promise;
  assert.equal(r3.got, 'failed');
  assert.equal(pool.stats().queued, 0);

  // a、b 加载成功并仍挂载在 DOM（refs === 1）
  gates.get('a')({ got: { url: 'blob:a' } });
  gates.get('b')({ got: { url: 'blob:b' } });
  assert.deepEqual((await l1.promise).got, { url: 'blob:a' });
  assert.deepEqual((await l2.promise).got, { url: 'blob:b' });
  await new Promise((r) => setTimeout(r, 0));

  // 再加载第 3 张 d，超过 limit=2，但 a 和 b 都在显示中（refs=1），绝不能吊销它们
  const l4 = pool.acquire('d:thumb', 'd');
  gates.get('d')({ got: { url: 'blob:d' } });
  assert.deepEqual((await l4.promise).got, { url: 'blob:d' });
  assert.deepEqual(revoked, [], '所有在显图片都受引用计数保护，不吊销');

  // 重新命中 a（LRU 移到尾部）后释放多余租约与 b：淘汰队头且闲置的 b，保住刚命中的 a
  const l1b = pool.acquire('a:thumb', 'a');
  await l1b.promise;
  l1b.release(); // refs: 2 -> 1（a 已移到 LRU 尾部）
  l2.release(); // refs: 1 -> 0（b 在队头且闲置，超限时先淘汰 b）
  assert.deepEqual(revoked, ['blob:b'], '卸载到 refs=0 且超限时淘汰最久未用的 b，保留刚命中的 a');
  assert.equal(pool.stats().size, 2);

  // 单持有者卸载后失效或直接失效：旧租约释放后才吊销损坏的 blob 地址
  pool.invalidate('a:thumb', 'blob:a');
  assert.equal(revoked.includes('blob:a'), false, '仍有持有者未释放时不提前吊销旧地址');
  l1.release();
  assert.ok(revoked.includes('blob:a'), '最后一个旧持有者释放后才真正吊销旧地址');
});

test('图片缓存池多持有者破图恢复：失效只脱离旧条目，绝不扣错新条目引用计数或误吊销新图', async () => {
  const revoked = [];
  let seq = 0;
  const pool = createImagePool({
    limit: 2,
    maxConcurrent: 2,
    fetchImage: async (id) => {
      seq += 1;
      return { got: { url: `blob:${id}:${seq}` } };
    },
    revoke: (u) => revoked.push(u),
  });

  // A 和 B 共同持有同一张图的第 1 份链接
  const leaseA = pool.acquire('x:thumb', 'x');
  const leaseB = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseA.promise).got, { url: 'blob:x:1' });
  assert.deepEqual((await leaseB.promise).got, { url: 'blob:x:1' });

  // B 报告 blob:x:1 破图并重拉拿到 blob:x:2，同时释放旧租约 B
  pool.invalidate('x:thumb', 'blob:x:1');
  leaseB.release();
  assert.deepEqual(revoked, [], 'A 仍在使用旧条目，此时不吊销 blob:x:1');

  const leaseB2 = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseB2.promise).got, { url: 'blob:x:2' });

  // A 后来卸载，只应释放自己持有的旧条目并吊销 blob:x:1，不能影响 B2 正在展示的 blob:x:2
  leaseA.release();
  assert.deepEqual(revoked, ['blob:x:1'], '旧条目归零后仅吊销 blob:x:1');

  // 即使后续新图超容量触发淘汰，blob:x:2 的引用计数仍为 1，绝不会被淘汰吊销
  const other1 = pool.acquire('y:thumb', 'y');
  const other2 = pool.acquire('z:thumb', 'z');
  await other1.promise;
  await other2.promise;
  other1.release();
  other2.release();
  assert.equal(revoked.includes('blob:x:2'), false, 'B2 仍在显示中的 blob:x:2 不得被误吊销');

  // 对已经切换为 blob:x:2 的 key 误传过期 badUrl（blob:x:1）时，直接忽略不破坏新条目
  pool.invalidate('x:thumb', 'blob:x:1');
  const leaseC = pool.acquire('x:thumb', 'x');
  assert.deepEqual((await leaseC.promise).got, { url: 'blob:x:2' }, '过期的 badUrl 不会清掉当前有效条目');
  leaseC.release();
  leaseB2.release();
});
