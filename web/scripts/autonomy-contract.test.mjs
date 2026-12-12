import assert from 'node:assert/strict';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

const baseRow = {
  key: 'abcdef0123456789',
  topic_key: 't1',
  turn_key: '',
  state: 'answered',
  ver: 1,
  data: { questions: [{ id: 'fmt', question: '导出用哪种格式？', options: [{ label: 'CSV（推荐）' }, { label: 'JSON' }] }] },
};

test('checkOutbox 放行自动推进卡上的「停下来」「改选」，只要 token', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  assert.doesNotThrow(() => C.checkOutbox('answer', { token: 'abcdef0123456789', stop_auto: true }, { topic_key: 't1' }));
  assert.doesNotThrow(() => C.checkOutbox('answer', { token: 'abcdef0123456789', override_auto: true }, { topic_key: 't1' }));
  assert.throws(() => C.checkOutbox('answer', { stop_auto: true }, { topic_key: 't1' }), /token/u);
  // 不是 true 的不算：照普通回答要答案或补充说明
  assert.throws(() => C.checkOutbox('answer', { token: 'abcdef0123456789', stop_auto: 'yes' }, { topic_key: 't1' }));
});

test('questionView 透传自动推进卡的 auto_control，形状不对的丢掉', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.snapshot.ts'));
  const control = {
    state: 'running', state_label: '在做', can_stop: true, can_override: true, stopped_at: 'x', override_token: 'NOT-HEX',
  };
  const view = S.questionView({ ...baseRow, data: { ...baseRow.data, auto_control: control } });
  assert.deepEqual(view.auto_control, { state: 'running', state_label: '在做', can_stop: true, can_override: true });
  const overridden = S.questionView({
    ...baseRow,
    data: { ...baseRow.data, auto_control: { state: 'overridden', state_label: '已改选', can_stop: false, can_override: false, overridden_at: 1765500000, override_token: '0123456789abcdef' } },
  });
  assert.deepEqual(overridden.auto_control, {
    state: 'overridden', state_label: '已改选', can_stop: false, can_override: false, overridden_at: 1765500000, override_token: '0123456789abcdef',
  });
  assert.equal(S.questionView({ ...baseRow, data: { ...baseRow.data, auto_control: { state: 'bogus', can_stop: true } } }).auto_control, undefined);
  assert.equal('auto_control' in S.questionView(baseRow), false);
});

test('autoControlOf 只认 true 的按钮和认得的状态', async () => {
  const H = await import(resolve(root, 'server/modules/workbench/workbench.shapes.ts'));
  assert.equal(H.autoControlOf(null), undefined);
  assert.equal(H.autoControlOf([]), undefined);
  assert.deepEqual(H.autoControlOf({ state: 'advanced', state_label: '已自动推进', can_stop: 1, can_override: 'true' }),
    { state: 'advanced', state_label: '已自动推进', can_stop: false, can_override: false });
});
