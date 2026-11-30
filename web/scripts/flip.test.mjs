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
