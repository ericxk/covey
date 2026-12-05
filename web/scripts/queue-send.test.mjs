// 运行中排队式发送、单条撤回、对话区待执行气泡与原地修改（数据约定 v72 / v75）：服务端校验、快照整形、opTrack 预期与乐观更新、文案与转义清理。
// 跑：npm run test:queue-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as T from '../client/src/cv/opTrack.ts';
import * as W from '../client/src/cv/opWords.ts';
import * as Co from '../client/src/cv/collab.ts';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';

const qbSrc = readFileSync(new URL('../client/src/cv/QueuedBubbles.tsx', import.meta.url), 'utf8');
const cleanBody = qbSrc.slice(qbSrc.indexOf('export function cleanQueuedEscapes'), qbSrc.indexOf('interface EditingSession'));
const cleanJs = ts.transpileModule(cleanBody, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const { cleanQueuedEscapes } = await import(`data:text/javascript,${encodeURIComponent(cleanJs)}`);

test('数据约定版本已升级到 v75', () => {
  assert.equal(CONTRACT_VERSION, 75);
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

test('outbox 校验放行 queue_edit 并规整 job_id 与正文，拒绝非法参数和超长文本', () => {
  const p = { job_id: 18, text: '  修改后的排队内容  ' };
  assert.doesNotThrow(() => C.checkOutbox('queue_edit', p, { op_id: '1', kind: 'queue_edit', topic_key: 't1', payload: p }));
  assert.equal(p.job_id, '18');
  assert.equal(p.text, '修改后的排队内容');
  assert.doesNotThrow(() => C.checkOutbox('queue_edit', { job_id: '18', text: '' }, { op_id: '2', kind: 'queue_edit', topic_key: 't1', payload: {} }));
  assert.throws(() => C.checkOutbox('queue_edit', { job_id: '0', text: 'abc' }, { op_id: '3', kind: 'queue_edit', topic_key: 't1', payload: {} }), /job_id/u);
  assert.throws(() => C.checkOutbox('queue_edit', { job_id: '18', text: 123 }, { op_id: '4', kind: 'queue_edit', topic_key: 't1', payload: {} }), /text/u);
  assert.throws(() => C.checkOutbox('queue_edit', { job_id: '18', text: '甲'.repeat(20001) }, { op_id: '5', kind: 'queue_edit', topic_key: 't1', payload: {} }), /20000/u);
  assert.throws(() => C.checkOutbox('queue_edit', { job_id: '18', text: '缺话题' }, { op_id: '6', kind: 'queue_edit', topic_key: '', payload: {} }), /topic_key/u);
});

test('queuedJobsOf 保留队头 20 条合法正整数任务、4000 字上限并解析 truncated/attachments/body_empty', () => {
  assert.equal(S.queuedJobsOf([]), undefined);
  assert.equal(S.queuedJobsOf('bad'), undefined);
  const long = '甲'.repeat(4200);
  const parsed = S.queuedJobsOf([
    { job_id: '12', message_id: 'web-a', text: long, created_at: 1700000000, truncated: true, attachments: ['图片 1: shot.png', '', 123] },
    { job_id: 'bad', message_id: 'web-b', text: '跳过' },
    { job_id: '0', message_id: 'web-0', text: '跳过零号' },
    { job_id: 13, message_id: 'web-c', text: '  第二条  ', created_at: 0, body_empty: true, attachments: ['文件 1: report.pdf'] },
  ]);
  assert.equal(parsed?.length, 2);
  assert.equal(parsed?.[0].job_id, '12');
  assert.equal(parsed?.[0].text.length, 4000);
  assert.equal(parsed?.[0].truncated, true);
  assert.deepEqual(parsed?.[0].attachments, ['图片 1: shot.png']);
  assert.deepEqual(parsed?.[1], {
    job_id: '13',
    message_id: 'web-c',
    text: '第二条',
    created_at: 0,
    attachments: ['文件 1: report.pdf'],
    body_empty: true,
  });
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

test('opTrack：queue_edit 原地乐观更新正文、保留顺序与附件，并校验同步收敛', () => {
  const topic = {
    key: 't1',
    state: '在做',
    tone: 'running',
    queued_jobs: [
      { job_id: '5', message_id: 'web-a', text: '原问题', created_at: 1, attachments: ['图片 1: a.png'], body_empty: false },
      { job_id: '6', message_id: 'web-b', text: '排第二', created_at: 2 },
    ],
  };
  const next = T.optimisticTopic({ kind: 'queue_edit', payload: { job_id: '5', text: '改后的问题' } }, topic);
  assert.ok(next);
  assert.deepEqual(next.queued_jobs?.map((q) => [q.job_id, q.text]), [['5', '改后的问题'], ['6', '排第二']]);
  assert.deepEqual(next.queued_jobs?.[0].attachments, ['图片 1: a.png']);
  assert.equal(next.queued_jobs?.[0].body_empty, undefined);

  const onlyAtt = T.optimisticTopic({ kind: 'queue_edit', payload: { job_id: '5', text: '' } }, topic);
  assert.ok(onlyAtt);
  assert.equal(onlyAtt.queued_jobs?.[0].body_empty, true);
  assert.equal(onlyAtt.queued_jobs?.[0].text, '图片 1: a.png');

  const exp = T.expectation({ op_id: 'op-e', kind: 'queue_edit', topic_key: 't1', payload: { job_id: '5', text: '改后的问题' } }, new Set());
  assert.ok(exp);
  assert.equal(exp({ turns: { topic, turns: [] } }), false);
  assert.equal(exp({ turns: { topic: next, turns: [] } }), true);
  assert.equal(exp({ turns: { topic: { ...topic, queued_jobs: [topic.queued_jobs[1]] }, turns: [] } }), true);
});

test('opLine、sayPayload 与历史排队词中下划线清理', () => {
  assert.equal(W.opLine({ kind: 'stop', payload: { job_id: '5' }, state: 'new', message: '' }), '撤回排队消息：已发出，等 Covey 处理…');
  assert.equal(W.opLine({ kind: 'queue_edit', payload: { job_id: '5', text: '新内容' }, state: 'new', message: '' }), '修改排队消息：已发出，等 Covey 处理…');
  assert.equal(cleanQueuedEscapes('再看 case009\\_a6c4733dad91 和 `raw\\_id`'), '再看 case009_a6c4733dad91 和 `raw\\_id`');
  const payload = Co.sayPayload(
    '下一轮跑全量',
    [],
    { where: 'topic', here: 't1', picks: [], integrator: null, quote: null, snap: undefined, butler: null, collabs: [] },
    { route: null, topicKey: 't1', owner: '', helpers: [], collab: '', line: '', change: false, choices: [], blocked: '', integrator: null, title: '', chip: '' },
    'queue',
  );
  assert.equal(payload.delivery, 'queue');
});
