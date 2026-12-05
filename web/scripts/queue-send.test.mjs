// 运行中排队式发送、单条撤回、对话区待执行气泡与原地修改（数据约定 v72 / v75）：服务端校验、快照整形、opTrack 预期与乐观更新、文案与转义清理。
// 跑：npm run test:queue-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as T from '../client/src/cv/opTrack.ts';
import * as W from '../client/src/cv/opWords.ts';
import * as Co from '../client/src/cv/collab.ts';
import * as Q from '../client/src/cv/queuedState.ts';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';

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

test('opTrack：say 在落入 topic.queued_jobs（含自动排队兜底）时均识别 web-<op_id>', () => {
  for (const payload of [{ text: '排到下一轮', delivery: 'queue' }, { text: '自动排队消息' }]) {
    const exp = T.expectation(
      { op_id: 'op9', kind: 'say', topic_key: 't1', payload },
      new Set(['k1']),
    );
    assert.ok(exp);
    assert.equal(exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: [] }, turns: [] } }), false);
    assert.equal(
      exp({ turns: { topic: { key: 't1', state: '在做', queued_jobs: [{ job_id: '5', message_id: 'web-op9', text: payload.text, created_at: 1 }] }, turns: [] } }),
      true,
    );
  }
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
  assert.equal(Q.cleanQueuedEscapes('再看 case009\\_a6c4733dad91 和 `raw\\_id`'), '再看 case009_a6c4733dad91 和 `raw\\_id`');
  const payload = Co.sayPayload(
    '下一轮跑全量',
    [],
    { where: 'topic', here: 't1', picks: [], integrator: null, quote: null, snap: undefined, butler: null, collabs: [] },
    { route: null, topicKey: 't1', owner: '', helpers: [], collab: '', line: '', change: false, choices: [], blocked: '', integrator: null, title: '', chip: '' },
    'queue',
  );
  assert.equal(payload.delivery, 'queue');
});

test('resolveSayDelivery：运行中不支持插话（autoQueue）按回车/发送自动走排队，支持插话仅显式排队才走排队', () => {
  // Antigravity 运行中（autoQueue=true）：普通回车或点发送按钮传 requested='steer'，也必须走 queue，避免先落入 PendingList 跳到第 1 条前面
  assert.equal(Q.resolveSayDelivery({ requested: 'steer', autoQueue: true, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: false }), 'queue');
  assert.equal(Q.resolveSayDelivery({ requested: undefined, autoQueue: true, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: false }), 'queue');
  assert.equal(Q.resolveSayDelivery({ requested: 'queue', autoQueue: true, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: false }), 'queue');

  // Claude Code / Codex 运行中（autoQueue=false）：回车/发送保持补充当前轮，仅 ⌘+Enter / 排队按钮走 queue
  assert.equal(Q.resolveSayDelivery({ requested: 'steer', autoQueue: false, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: false }), undefined);
  assert.equal(Q.resolveSayDelivery({ requested: 'queue', autoQueue: false, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: false }), 'queue');

  // 新话题、答题提交、旧服务端或空闲态均不带 queue
  assert.equal(Q.resolveSayDelivery({ requested: 'steer', autoQueue: true, queueSend: true, queueDelivery: true, fresh: true, hasCustomSubmit: false }), undefined);
  assert.equal(Q.resolveSayDelivery({ requested: 'queue', autoQueue: true, queueSend: true, queueDelivery: true, fresh: false, hasCustomSubmit: true }), undefined);
  assert.equal(Q.resolveSayDelivery({ requested: 'steer', autoQueue: true, queueSend: false, queueDelivery: true, fresh: false, hasCustomSubmit: false }), undefined);
  assert.equal(Q.resolveSayDelivery({ requested: 'steer', autoQueue: true, queueSend: true, queueDelivery: false, fresh: false, hasCustomSubmit: false }), undefined);
});

test('多条连续排队合并与稳定 key：乐观项始终排在已入队消息后面，确认后原地复用同一 key 不重挂不乱序', () => {
  const job1 = { job_id: '81', message_id: 'web-op1', text: '第一个问题', created_at: 100 };
  const p2 = { id: 'op2', text: '第二个问题', at: 200, baseSeq: 3, phase: 'sending', delivery: 'queue' };
  const p3 = { id: 'op3', text: '第三个问题', at: 300, baseSeq: 3, phase: 'sending', delivery: 'queue' };
  const pSteer = { id: 'op-s', text: '插话补充', at: 250, baseSeq: 3, phase: 'sending' };

  // 互斥判定：排队乐观项归 QueuedBubbles，不进 PendingList；普通 steer 归 PendingList，不进 QueuedBubbles
  assert.equal(Q.isPendingInQueueBubbles(p2, true), true);
  assert.equal(Q.isPendingInQueueBubbles(pSteer, true), false);
  assert.equal(Q.isPendingInQueueBubbles(p2, false), false);

  // 第 2、3 条刚发出：严格按 [job1, p2, p3] 排在队列末尾，稳定 key 均为 web-<op_id>
  const before = Q.buildQueuedEntries([job1], [p2, pSteer, p3], true);
  assert.deepEqual(
    before.map((e) => [e.kind, e.key, e.index]),
    [
      ['job', 'web-op1', 0],
      ['pending', 'web-op2', 1],
      ['pending', 'web-op3', 2],
    ],
  );

  // 第 2 条被后端确认落库，但 PendingList 的 useEffect 尚未清掉 p2：原地升级为 job，key 和顺序完全不变且不重复
  const job2 = { job_id: '82', message_id: 'web-op2', text: '第二个问题', created_at: 201 };
  const after = Q.buildQueuedEntries([job1, job2], [p2, pSteer, p3], true);
  assert.deepEqual(
    after.map((e) => [e.kind, e.key, e.index]),
    [
      ['job', 'web-op1', 0],
      ['job', 'web-op2', 1],
      ['pending', 'web-op3', 2],
    ],
  );

  // 状态文案在乐观态与确认态一致，绝不把第 2 条错标成下轮执行
  assert.equal(Q.queuedStatusLabel(0, 1), '排队中 · 下轮执行');
  assert.equal(Q.queuedStatusLabel(0, 2), '排队中 · 第 1 条');
  assert.equal(Q.queuedStatusLabel(1, 2), '排队中 · 第 2 条');
  assert.equal(Q.queuedStatusLabel(2, 3), '排队中 · 第 3 条');
});
