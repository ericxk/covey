// 运行中排队式发送、单条撤回与待执行队列（数据约定 v72）：服务端校验、快照整形、opTrack 预期与乐观更新、文案。
// 跑：npm run test:queue-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as T from '../client/src/cv/opTrack.ts';
import * as W from '../client/src/cv/opWords.ts';
import * as Co from '../client/src/cv/collab.ts';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';

test('数据约定版本已升级到 v72', () => {
  assert.equal(CONTRACT_VERSION, 72);
});

test('outbox 校验放行 say.delivery（steer / queue）并拒绝非法值', () => {
  assert.doesNotThrow(() => C.checkOutbox('say', { text: '你好', delivery: 'queue' }, { op_id: '1', kind: 'say', topic_key: 't1', payload: {} }));
  assert.doesNotThrow(() => C.checkOutbox('say', { text: '你好', delivery: 'steer' }, { op_id: '2', kind: 'say', topic_key: 't1', payload: {} }));
  assert.throws(() => C.checkOutbox('say', { text: '你好', delivery: 'drop' }, { op_id: '3', kind: 'say', topic_key: 't1', payload: {} }), /delivery/u);
});

test('outbox 校验放行 stop.job_id 并规整数字为字符串，拒绝 0 与非法值', () => {
  const p = { job_id: 42 };
  assert.doesNotThrow(() => C.checkOutbox('stop', p, { op_id: '1', kind: 'stop', topic_key: 't1', payload: p }));
  assert.equal(p.job_id, '42');
  assert.throws(() => C.checkOutbox('stop', { job_id: 'abc' }, { op_id: '2', kind: 'stop', topic_key: 't1', payload: {} }), /job_id/u);
  assert.throws(() => C.checkOutbox('stop', { job_id: '0' }, { op_id: '3', kind: 'stop', topic_key: 't1', payload: {} }), /job_id/u);
  assert.throws(() => C.checkOutbox('stop', { job_id: 0 }, { op_id: '4', kind: 'stop', topic_key: 't1', payload: {} }), /job_id/u);
});

test('queuedJobsOf 保留队头 20 条合法正整数任务、裁剪超长文本并跳过非法条目', () => {
  assert.equal(S.queuedJobsOf([]), undefined);
  assert.equal(S.queuedJobsOf('bad'), undefined);
  const long = '甲'.repeat(350);
  const parsed = S.queuedJobsOf([
    { job_id: '12', message_id: 'web-a', text: long, created_at: 1700000000 },
    { job_id: 'bad', message_id: 'web-b', text: '跳过' },
    { job_id: '0', message_id: 'web-0', text: '跳过零号' },
    { job_id: 13, message_id: 'web-c', text: '  第二条  ', created_at: 0 },
  ]);
  assert.equal(parsed?.length, 2);
  assert.equal(parsed?.[0].job_id, '12');
  assert.equal(parsed?.[0].text.length, 300);
  assert.deepEqual(parsed?.[1], { job_id: '13', message_id: 'web-c', text: '第二条', created_at: 0 });
  const many = Array.from({ length: 25 }, (_, i) => ({ job_id: String(i + 1), message_id: `m${i}`, text: `第 ${i + 1} 条` }));
  assert.equal(S.queuedJobsOf(many)?.length, 20);
  assert.equal(S.queuedJobsOf(many)?.[0].job_id, '1');
  assert.equal(S.queuedJobsOf(many)?.[19].job_id, '20');
});

test('opTrack：say(delivery=queue) 认 topic.queued_jobs 里的 web-<op_id>', () => {
  const exp = T.expectation(
    { op_id: 'op9', kind: 'say', topic_key: 't1', payload: { text: '排到下一轮', delivery: 'queue' } },
    new Set(['k1']),
  );
  assert.ok(exp);
  assert.equal(exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: [] }, turns: [] } }), false);
  assert.equal(
    exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: [{ job_id: '5', message_id: 'web-op9', text: '排到下一轮', created_at: 1 }] }, turns: [] } }),
    true,
  );
});

test('opTrack：stop(job_id) 只撤回对应排队条目，不把正在跑的主任务标成正在停', () => {
  const topic = {
    key: 't1',
    state: '在做',
    tone: 'running',
    progress: { phase: '跑测试' },
    queued_jobs: [
      { job_id: '5', message_id: 'web-a', text: '排第一', created_at: 1 },
      { job_id: '6', message_id: 'web-b', text: '排第二', created_at: 2 },
    ],
  };
  const next = T.optimisticTopic({ kind: 'stop', payload: { job_id: '5' } }, topic);
  assert.ok(next);
  assert.equal(next.progress?.stopping, undefined);
  assert.deepEqual(next.queued_jobs?.map((q) => q.job_id), ['6']);

  const last = T.optimisticTopic({ kind: 'stop', payload: { job_id: '6' } }, next);
  assert.ok(last);
  assert.equal(last.queued_jobs, undefined);

  const exp = T.expectation({ op_id: 'op-w', kind: 'stop', topic_key: 't1', payload: { job_id: '5' } }, new Set());
  assert.ok(exp);
  assert.equal(exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: topic.queued_jobs }, turns: [] } }), false);
  assert.equal(exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: [topic.queued_jobs[1]] }, turns: [] } }), true);
});

test('opLine 与 sayPayload 文案与字段', () => {
  assert.equal(W.opLine({ kind: 'stop', payload: { job_id: '5' }, state: 'new', message: '' }), '撤回排队消息：已发出，等 Covey 处理…');
  const payload = Co.sayPayload(
    '下一轮跑全量',
    [],
    { where: 'topic', here: 't1', picks: [], integrator: null, quote: null, snap: undefined, butler: null, collabs: [] },
    { route: null, topicKey: 't1', owner: '', helpers: [], collab: '', line: '', change: false, choices: [], blocked: '', integrator: null, title: '', chip: '' },
    'queue',
  );
  assert.equal(payload.delivery, 'queue');
});
