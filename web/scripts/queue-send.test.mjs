// 运行中排队式发送、单条撤回、对话区待执行气泡与原地修改（数据约定 v72 / v75）：服务端校验、快照整形、opTrack 预期与乐观更新、文案与转义清理。
// 跑：npm run test:queue-send
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as C from '../server/modules/workbench/workbench.outbox-check.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';
import * as T from '../client/src/cv/opTrack.ts';
import * as W from '../client/src/cv/opWords.ts';
import * as Co from '../client/src/cv/collab.ts';
import * as Q from '../client/src/cv/queuedState.ts';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';

test('数据约定版本不低于 v75', () => {
  assert.ok(CONTRACT_VERSION >= 75);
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

test('排队编辑会话在任务离队时保留草稿与同一 React key，不卸载重建', () => {
  const job1 = { job_id: '81', message_id: 'web-op1', text: '原排队内容 case009\\_x', created_at: 100 };
  const job2 = { job_id: '82', message_id: 'web-op2', text: '第二条排队', created_at: 200 };
  const entriesBefore = Q.buildQueuedEntries([job1, job2], [], true);

  let session = Q.openEditingSession(job1, entriesBefore[0].key, 0, entriesBefore.length);
  assert.equal(session.entryKey, 'web-op1');
  assert.equal(session.initialText, '原排队内容 case009_x');
  assert.equal(session.draft, '原排队内容 case009_x');

  // 用户修改草稿但尚未保存
  session = Q.updateEditingDraft(session, '用户刚改好的新草稿');
  assert.equal(session?.draft, '用户刚改好的新草稿');

  const rowsBefore = Q.buildQueuedRenderRows(entriesBefore, session, false);
  assert.deepEqual(
    rowsBefore.map((r) => (r.kind === 'editor' ? ['editor', r.key, r.gone, r.liveIndex] : ['card', r.entry.key])),
    [
      ['editor', 'web-op1', false, 0],
      ['card', 'web-op2'],
    ],
  );

  // 任务 81 离队开跑，从 queued_jobs 消失：同数组内复用同一 entryKey 切到 gone=true，草稿丝毫不动
  const entriesAfter = Q.buildQueuedEntries([job2], [], true);
  const rowsAfter = Q.buildQueuedRenderRows(entriesAfter, session, false);
  assert.deepEqual(
    rowsAfter.map((r) => (r.kind === 'editor' ? ['editor', r.key, r.gone, r.liveIndex] : ['card', r.entry.key])),
    [
      ['editor', 'web-op1', true, -1],
      ['card', 'web-op2'],
    ],
  );
  assert.equal(session?.draft, '用户刚改好的新草稿');
});

test('停止与补充附带 target_job_id：服务端校验规整、前端按话题过滤且排队不带目标任务号', () => {
  const stopP = { target_job_id: 99 };
  assert.doesNotThrow(() => C.checkOutbox('stop', stopP, { op_id: 's1', kind: 'stop', topic_key: 't1', payload: stopP }));
  assert.equal(stopP.target_job_id, '99');
  assert.throws(() => C.checkOutbox('stop', { target_job_id: '0' }, { op_id: 's2', kind: 'stop', topic_key: 't1', payload: {} }), /target_job_id/u);
  assert.throws(() => C.checkOutbox('stop', { target_job_id: 'bad' }, { op_id: 's3', kind: 'stop', topic_key: 't1', payload: {} }), /target_job_id/u);

  const sayP = { text: '补一句', target_job_id: 108 };
  assert.doesNotThrow(() => C.checkOutbox('say', sayP, { op_id: 'y1', kind: 'say', topic_key: 't1', payload: sayP }));
  assert.equal(sayP.target_job_id, '108');
  assert.throws(() => C.checkOutbox('say', { text: '补一句', target_job_id: '0' }, { op_id: 'y2', kind: 'say', topic_key: 't1', payload: {} }), /target_job_id/u);

  // 轮次过滤：负责人/大厅里只认当前 topic_key 正在跑的轮次，不误拿子话题的 job_id
  const turns = [
    { role: 'agent', status: 'done', job_id: '40', topic_key: 'lead-1' },
    { role: 'agent', status: 'running', job_id: '41', topic_key: 'child-topic' },
    { role: 'agent', status: 'running', job_id: '42', topic_key: 'lead-1' },
  ];
  assert.equal(Q.runningTargetJobId(turns, 'lead-1'), '42');
  assert.equal(Q.runningTargetJobId(turns.slice(0, 2), 'lead-1'), '');
  assert.deepEqual(Q.buildStopPayload(true, '42'), { room: true, target_job_id: '42' });
  assert.deepEqual(Q.buildStopPayload(false, ''), {});

  // 补充带 target_job_id，显式排队不带 target_job_id
  const input = { where: 'topic', here: 't1', picks: [], integrator: null, quote: null, snap: undefined, butler: null, collabs: [] };
  const plan = { route: null, topicKey: 't1', owner: '', helpers: [], collab: '', line: '', change: false, choices: [], blocked: '', integrator: null, title: '', chip: '' };
  assert.equal(Co.sayPayload('补一句', [], input, plan, undefined, '42').target_job_id, '42');
  assert.equal(Co.sayPayload('下一轮做', [], input, plan, 'queue', '42').target_job_id, undefined);
});

test('排队编辑避让底部浮动胶囊，手机端直接弹全屏编辑层', () => {
  const conv = readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(conv, /askSeen \|\| queueEditing \? null/u, '打开排队编辑器时收起回到最新/未读胶囊');
  assert.match(conv, /!queueEditing && running && topic && !isActivityRoom/u, '打开排队编辑器时收起底部运行胶囊（纯管家已解锁独立运行胶囊）');
  assert.match(conv, /onEditingChange=\{setQueueEditing\}/u, 'QueuedBubbles 向对话页同步编辑开关');
  const qb = readFileSync(new URL('../client/src/cv/QueuedBubbles.tsx', import.meta.url), 'utf8');
  assert.match(qb, /useState<boolean>\(\(\) => !desktop\)/u, '手机端打开排队编辑默认全屏');
  assert.doesNotMatch(qb, /key=\{`gone-\$\{/u, '离队提示不再换 key 导致组件卸载重建');
  const css = readFileSync(new URL('../client/src/cv/queuedBubbles.css', import.meta.url), 'utf8');
  assert.match(css, /\.cv \.feed\.qedit \.col\{padding-bottom:72px\}/u, '编辑态为消息流底部保留安全留白');
});

test('管家对话流底部排队气泡：主线与并行线合并展示、超 20 条总数提示、改词与撤回乐观更新及仅凭快照收敛', async () => {
  const CS = await import('../client/src/cv/convState.ts');
  const PO = await import('../client/src/data/pendingOps.ts');

  const butlerKey = 'butler-main';
  const mergedJobs = Array.from({ length: 20 }, (_, i) => ({
    job_id: String(101 + i),
    message_id: `web-bq-${i + 1}`,
    text: i === 0 ? '主线排队：看下今日构建' : i === 1 ? '并行线排队：帮我查下日志' : `管家排队消息 ${i + 1}`,
    created_at: 1700000000 + i,
  }));
  const butlerTopic = {
    key: butlerKey,
    kind: 'butler',
    title: '管家',
    state: '在做',
    tone: 'running',
    queued_jobs: mergedJobs,
    queued_total: 23,
  };

  // 1) 纯管家页无待答题时不拉单话题 /turns，直接从快照读取合并后的 queued_jobs 与 queued_total
  const rt = CS.selectOwnRuntime({
    kind: 'butler',
    activity: false,
    own: { data: undefined, ready: false },
    turns: [],
    roomTurns: [{ key: 'b:1', seq: 1, role: 'agent', status: 'running', job_id: '99', topic_key: butlerKey }],
    roomFetched: true,
    topicKey: butlerKey,
    topic: butlerTopic,
  });
  assert.equal(rt.queuedJobs.length, 20);
  assert.equal(rt.queuedTotal, 23);
  assert.equal(rt.queuedTotal - rt.queuedJobs.length, 3, '超过 20 条时露出还有 3 条排在后面的余量');

  // 2) 就地改词会话与渲染行构建
  const entries = Q.buildQueuedEntries(rt.queuedJobs.slice(0, 2), [], true);
  assert.equal(Q.queuedStatusLabel(0, entries.length), '排队中 · 第 1 条');
  assert.equal(Q.queuedStatusLabel(1, entries.length), '排队中 · 第 2 条');
  let session = Q.openEditingSession(rt.queuedJobs[1], entries[1].key, 1, entries.length);
  session = Q.updateEditingDraft(session, '并行线排队：改查构建报错日志');
  const rows = Q.buildQueuedRenderRows(entries, session, false);
  assert.deepEqual(
    rows.map((r) => (r.kind === 'editor' ? ['editor', r.jobId, r.gone] : ['card', r.entry.job.job_id])),
    [['card', '101'], ['editor', '102', false]],
  );

  // 3) pendingOps 乐观叠加：管家改词（queue_edit）与撤回（stop + job_id + room: true）在快照上即时生效并扣减 queued_total
  const snap = { butler_key: butlerKey, synced_at: null, projects: [], topics: [butlerTopic], questions: [] };
  const editReq = { op_id: 'op-be1', kind: 'queue_edit', topic_key: butlerKey, payload: { job_id: '102', text: '并行线排队：改查构建报错日志', room: true } };
  const dropReq = { op_id: 'op-bd1', kind: 'stop', topic_key: butlerKey, payload: { job_id: '101', room: true } };
  const editedSnap = PO.overlaySnapshot(snap, [{
    opId: editReq.op_id,
    kind: 'queue_edit',
    outboxKind: 'queue_edit',
    topicKey: butlerKey,
    phase: 'waiting',
    message: '',
    createdAt: 1000,
    updatedAt: 1000,
    settled: false,
    intent: PO.buildIntentFromOutbox(editReq),
  }], 2000);
  assert.equal(editedSnap.topics[0].queued_jobs?.[1].text, '并行线排队：改查构建报错日志');

  const droppedSnap = PO.overlaySnapshot(snap, [{
    opId: dropReq.op_id,
    kind: 'queue_drop',
    outboxKind: 'stop',
    topicKey: butlerKey,
    phase: 'waiting',
    message: '',
    createdAt: 1001,
    updatedAt: 1001,
    settled: false,
    intent: PO.buildIntentFromOutbox(dropReq),
  }], 2000);
  assert.equal(droppedSnap.topics[0].queued_jobs?.length, 19);
  assert.equal(droppedSnap.topics[0].queued_total, 22, '撤回排队气泡后 queued_total 同步减 1，不误报多出一条');

  // 4) opTrack 仅凭快照收敛（纯管家页不拉 /turns 时走 v.snap 分支）
  const editExp = T.expectation(editReq, new Set());
  assert.ok(editExp);
  assert.equal(editExp({ snap }), false);
  assert.equal(editExp({ snap: editedSnap }), true);
  const dropExp = T.expectation(dropReq, new Set());
  assert.ok(dropExp);
  assert.equal(dropExp({ snap }), false);
  assert.equal(dropExp({ snap: droppedSnap }), true);

  // 5) Conversation.tsx 与 QueuedBubbles.tsx 接线守卫：纯管家页传 roomLead=true、topicKey=管家 与 total=queuedTotal
  const conv = readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(conv, /const showQueuedBubbles: boolean = !isActivityRoom;/u);
  assert.match(conv, /<QueuedBubbles[\s\S]*?topicKey=\{topicKey\}[\s\S]*?jobs=\{queuedJobs\}[\s\S]*?total=\{queuedTotal\}[\s\S]*?roomLead=\{!!\(room\?\.lead \|\| isPureButlerRoom\)\}/u);
  const qb = readFileSync(new URL('../client/src/cv/QueuedBubbles.tsx', import.meta.url), 'utf8');
  assert.match(qb, /kind:\s*'queue_edit',\s*topic_key:\s*topicKey,\s*payload:\s*\{\s*job_id:\s*targetId,\s*text:\s*nextText,\s*\.\.\.\(roomLead \? \{ room: true \} : \{\}\)\s*\}/u);
  assert.match(qb, /kind:\s*'stop',\s*topic_key:\s*topicKey,\s*payload:\s*\{\s*job_id:\s*job\.job_id,\s*\.\.\.\(roomLead \? \{ room: true \} : \{\}\)\s*\}/u);
  assert.match(qb, /data-testid="queued-overflow">还有 \{extraCount\} 条排队消息排在后面/u);

  // 手机端 44px 实体热区与托管全屏编辑层避让右下水印守卫
  const mConvCss = readFileSync(new URL('../client/src/cv/m/conversation.css', import.meta.url), 'utf8');
  assert.match(mConvCss, /\.cv\.m \.qb-act,\s*\.cv\.m \.qb-more\s*\{[^}]*min-width:\s*var\(--hit\);[^}]*min-height:\s*var\(--hit\);/u);
  const chatV4Css = readFileSync(new URL('../client/src/cv/chat-v4.css', import.meta.url), 'utf8');
  assert.match(chatV4Css, /\.cv\.m\.has-plat-badge \.qbe-dialog-full \.qbe\.expanded \.qbe-foot\s*\{[^}]*padding-right:\s*var\(--wm-clear\)/u);
});

test('失败气泡重试与发件箱还原：彻底剥离陈旧 target_job_id、保留文字与附件，旧报错文案不露任务号', async () => {
  const FS = await import('../client/src/cv/failedSay.ts');
  const R = await import('../client/src/cv/recallState.ts');
  const PO = await import('../client/src/data/pendingOps.ts');
  const CS = await import('../client/src/lib/conv-store.ts');

  // 1) 从发件箱旧版失败记录还原（原 payload 带着陈旧 target_job_id 与截图附件）
  const failedRow = {
    op_id: 'op-stale-1',
    kind: 'say',
    topic_key: 't-slow',
    state: 'failed',
    message: '那一轮（#23282）已经结束，这条补充未并入 #23304；如需继续请重新发送',
    created_at: '2026-12-22T09:46:54.000Z',
    payload: {
      text: '又有问题了，特别慢',
      target_job_id: '23282',
      files: [{ id: 'f1', name: 'shot.png', mime: 'image/png', size: 2048 }],
      reuse_images: ['a'.repeat(32)],
    },
  };
  const idx = FS.failedSayIndex([failedRow], []);
  const entry = idx.get('op-stale-1');
  assert.ok(entry);
  assert.equal(entry.reason, '上一轮已结束，这条消息未并入当前任务，点「重试」可继续发送');
  assert.doesNotMatch(entry.reason, /#\d+/u);

  // 空闲时重试：不带 target_job_id，直接按新一轮发且保留文字与全部附件
  const idlePlan = R.buildResendPlan(entry.pending, {
    viewTopicKey: 't-slow',
    inRoom: false,
    roomLead: false,
    running: false,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: true,
  });
  assert.ok(idlePlan);
  assert.equal(idlePlan.mode, 'new');
  assert.equal('target_job_id' in idlePlan.payload, false);
  assert.equal(idlePlan.payload.text, '又有问题了，特别慢');
  assert.deepEqual(idlePlan.payload.files, [{ id: 'f1', name: 'shot.png', mime: 'image/png', size: 2048 }]);
  assert.deepEqual(idlePlan.payload.reuse_images, ['a'.repeat(32)]);

  // 新一轮运行中重试：不带 target_job_id，自动走 delivery: 'queue'
  const busyPlan = R.buildResendPlan(entry.pending, {
    viewTopicKey: 't-slow',
    inRoom: false,
    roomLead: false,
    running: true,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: true,
  });
  assert.ok(busyPlan);
  assert.equal(busyPlan.mode, 'queue');
  assert.equal(busyPlan.payload.delivery, 'queue');
  assert.equal('target_job_id' in busyPlan.payload, false);

  // 等回答期间重发普通失败消息（forceQueue=true）：排在问题后面，不误答问题卡、不带 target_job_id
  const waitingPlan = R.buildResendPlan(entry.pending, {
    viewTopicKey: 't-slow',
    inRoom: false,
    roomLead: false,
    running: false,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: false,
    forceQueue: true,
  });
  assert.ok(waitingPlan);
  assert.equal(waitingPlan.mode, 'queue');
  assert.equal(waitingPlan.payload.delivery, 'queue');
  assert.equal('target_job_id' in waitingPlan.payload, false);

  // 2) 网络未送达（unsent）沿用原 op_id 重试：prepareRetryPending 与 addPending 均彻底清除陈旧 targetJobId
  const opId = 'op-unsent-stale-target';
  try {
    CS.addPending(
      't-slow',
      { id: opId, text: '网络抖动前发的补充', at: 1000, baseSeq: 3, phase: 'sending' },
      't-slow',
      false,
      '23282',
    );
    CS.patchPending('t-slow', opId, { phase: 'failed', error: 'Network Error' });
    assert.equal(PO.pendingOps.get(opId)?.intent.type, 'say');
    assert.equal(PO.pendingOps.get(opId)?.intent.targetJobId, '23282');

    CS.prepareRetryPending(opId);
    const afterPrepare = PO.pendingOps.get(opId);
    assert.ok(afterPrepare);
    assert.equal(afterPrepare.phase, 'sending');
    assert.equal(afterPrepare.intent.type === 'say' ? afterPrepare.intent.targetJobId : undefined, undefined);

    CS.addPending(
      't-slow',
      { id: opId, text: '网络抖动前发的补充', at: 2000, baseSeq: 3, phase: 'sending', delivery: 'queue' },
      't-slow',
      false,
    );
    const afterRetryAdd = PO.pendingOps.get(opId);
    assert.ok(afterRetryAdd);
    assert.equal(afterRetryAdd.intent.type === 'say' ? afterRetryAdd.intent.targetJobId : undefined, undefined);
    const rebuilt = PO.toOutboxRequest(afterRetryAdd);
    assert.equal('target_job_id' in rebuilt.payload, false);
    assert.equal(rebuilt.payload.delivery, 'queue');
  } finally {
    PO.pendingOps.remove(opId);
  }
});
