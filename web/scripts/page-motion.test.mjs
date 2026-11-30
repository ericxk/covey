// 切页的方向（T1002 第二期，cv/pageMotion.ts 的 motionOf）：手机进出二级页左右推、一级页之间瞬切（T1081），电脑只淡入，同一页换页签不动。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FADE_MS, FRAMES, motionOf, PUSH_MS } from '../client/src/cv/pageMotion.ts';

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
  // T1081：底栏一级页之间瞬切（以前淡入 0.18 秒、从全透明开始；配合保活池，切回去就是原来那一页）
  assert.equal(motionOf('/', '/butler', false, true), 'none');
  assert.equal(motionOf('/butler', '/settings', false, true), 'none');
  assert.equal(motionOf('/settings', '/butler', true, true), 'none');
});

test('同一页里换页签不动：电脑上设置的各页、专项的简报和对话、记忆的两段', () => {
  assert.equal(motionOf('/settings/config', '/settings/quota', false, false), 'none');
  assert.equal(motionOf(P, `${P}/chat`, false, true), 'none');
  assert.equal(motionOf(`${P}/chat`, P, true, false), 'none');
  assert.equal(motionOf('/settings/memory', '/settings/memory/paths', false, true), 'none');
});

test('手机（T1022）：设置首页是列表，点进一类、周期任务是推入，返回是推回；话题页点搜索也是推入', () => {
  assert.equal(motionOf('/settings', '/settings/config', false, true), 'push');
  assert.equal(motionOf('/settings/config', '/settings', true, true), 'back');
  assert.equal(motionOf('/settings/config', '/settings', false, true), 'back', '返回键没有上一页时跳到设置首页');
  assert.equal(motionOf('/settings', '/schedules', false, true), 'push');
  assert.equal(motionOf('/topics', '/search', false, true), 'push');
  assert.equal(motionOf('/', '/topics', false, true), 'none', '话题页是底部标签，不是二级页');
});

test('电脑：换页一律淡入', () => {
  assert.equal(motionOf('/', T, false, false), 'fade');
  assert.equal(motionOf(T, '/', true, false), 'fade');
});

test('动效收短（T1081）：二级页推入推回不超过 140 毫秒、起点不透明；电脑淡入不从全透明开始', () => {
  assert.ok(PUSH_MS <= 140, `推入 ${PUSH_MS} 毫秒`);
  assert.equal(FRAMES.push[0].opacity, 1);
  assert.equal(FRAMES.back[0].opacity, 1);
  assert.ok(FRAMES.fade[0].opacity >= 0.5, '淡入起点不是全透明');
  assert.ok(FADE_MS <= 100);
});
