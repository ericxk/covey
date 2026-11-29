// 切页的方向（T1002 第二期，cv/pageMotion.ts 的 motionOf）：手机进出二级页左右推、一级页之间淡入，电脑只淡入，同一页换页签不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { motionOf } from '../client/src/cv/pageMotion.ts';

const T = '/topics/abc';
const P = '/projects/p1';

test('手机：从看板、大厅点进话题、专项详情是推入', () => {
  assert.equal(motionOf('/', T, false, true), 'push');
  assert.equal(motionOf('/butler', P, false, true), 'push');
  assert.equal(motionOf('/projects', P, false, true), 'push');
});

test('手机：后退、返回键的兜底跳转是推回来', () => {
  assert.equal(motionOf(T, '/', true, true), 'back');
  assert.equal(motionOf(T, '/', false, true), 'back');
  assert.equal(motionOf(P, '/projects', true, true), 'back');
});

test('手机：话题之间往前是推入，往回是推回', () => {
  assert.equal(motionOf(T, '/topics/xyz', false, true), 'push');
  assert.equal(motionOf('/topics/xyz', T, true, true), 'back');
});

test('手机：底部标签之间淡入（往回也是）', () => {
  assert.equal(motionOf('/', '/butler', false, true), 'fade');
  assert.equal(motionOf('/butler', '/settings', false, true), 'fade');
  assert.equal(motionOf('/settings', '/butler', true, true), 'fade');
});

test('同一页里换页签不动：设置的各页、专项的简报和对话', () => {
  assert.equal(motionOf('/settings/config', '/settings/quota', false, true), 'none');
  assert.equal(motionOf(P, `${P}/chat`, false, true), 'none');
  assert.equal(motionOf(`${P}/chat`, P, true, false), 'none');
});

test('电脑：换页一律淡入', () => {
  assert.equal(motionOf('/', T, false, false), 'fade');
  assert.equal(motionOf(T, '/', true, false), 'fade');
});
