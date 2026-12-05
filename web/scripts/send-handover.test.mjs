// 发送交接逐帧回归网 + 过程折叠栏归一与单源运行态校验。跑：npm run test:send-handover
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as Q from '../client/src/cv/queuedState.ts';
import * as L from '../client/src/cv/lib.ts';
import * as P from '../client/src/cv/processStream.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

/** 模拟对话区同一渲染帧的三个气泡槽位：正式轮次（turns）、PendingList、QueuedBubbles。 */
function inspectFrame(frame, textMatch) {
  const { turns, pending, queuedJobs, queueBubbleOn, room = false } = frame;
  const matched = [];
  const matches = (s) => (typeof textMatch === 'function' ? textMatch(s) : s.trim() === textMatch.trim());

  for (const t of turns) {
    if (t.role === 'owner' && matches(t.body)) {
      matched.push({ slot: 'turns', key: t.key });
    }
  }
  const pendVisible = Q.visiblePendingItems(pending, { turns, queuedJobs, queueBubbleOn, room });
  for (const p of pendVisible) {
    if (matches(p.text)) {
      matched.push({ slot: 'pending', key: p.id });
    }
  }
  const queueEntries = Q.buildQueuedEntries(queuedJobs, pending, queueBubbleOn, turns, room);
  for (const e of queueEntries) {
    const txt = e.kind === 'job' ? e.job.text : e.pending.text;
    if (matches(txt)) {
      matched.push({ slot: e.kind === 'job' ? 'queued:job' : 'queued:pending', key: e.key, index: e.index });
    }
  }
  return { count: matched.length, matched, pendVisible, queueEntries };
}

test('发送 → 排队 → 确认 → 升格开跑（逐帧）：任一帧同句话仅出现 1 个气泡，key 稳定不重挂，直达 turns 也不双显', () => {
  const t0 = 1_765_000_000_000;
  const runTurns = [
    { key: 't1:1', seq: 1, role: 'owner', status: 'done', body: '先跑第一轮', started_at: Math.floor(t0 / 1000) - 60 },
    { key: 't1:2', seq: 2, role: 'agent', status: 'running', job_id: '41', body: '正在执行', started_at: Math.floor(t0 / 1000) - 55 },
  ];
  const m1Text = '跑完之后再补一组边界测试';
  const m2Text = '最后顺手检查下样式';
  const p1 = { id: 'op1', text: m1Text, baseSeq: 2, at: t0, delivery: 'queue' };
  const p2 = { id: 'op2', text: m2Text, baseSeq: 2, at: t0 + 1000, delivery: 'queue' };
  const j1 = { job_id: '101', message_id: 'web-op1', text: m1Text, created_at: Math.floor(t0 / 1000) };
  const j2 = { job_id: '102', message_id: 'web-op2', text: m2Text, created_at: Math.floor(t0 / 1000) + 1 };

  // 第 0 帧：用户按下排队发送 M1，pending 入本地仓，queuedJobs 尚未返回
  const f0 = inspectFrame({ turns: runTurns, pending: [p1], queuedJobs: [], queueBubbleOn: true }, m1Text);
  assert.equal(f0.count, 1, '第 0 帧仅在 QueuedBubbles 渲染 1 次');
  assert.equal(f0.matched[0].slot, 'queued:pending');
  assert.equal(f0.matched[0].key, 'web-op1');

  // 第 1 帧：服务端确认入队（queuedJobs 已含 web-op1），但 effect 尚未删除 pending
  const f1 = inspectFrame({ turns: runTurns, pending: [p1], queuedJobs: [j1], queueBubbleOn: true }, m1Text);
  assert.equal(f1.count, 1, '第 1 帧确认瞬间不可双显');
  assert.equal(f1.matched[0].slot, 'queued:job');
  assert.equal(f1.matched[0].key, 'web-op1', '乐观项与确认项必须复用同一 React key');

  // 第 2 帧：effect 清理 pending 后并继续排队发 M2
  const f2m1 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1], queueBubbleOn: true }, m1Text);
  const f2m2 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1], queueBubbleOn: true }, m2Text);
  assert.equal(f2m1.count, 1);
  assert.equal(f2m2.count, 1);
  assert.equal(f2m1.matched[0].index, 0);
  assert.equal(f2m2.matched[0].index, 1, '第 2 条排队必须严格跟在第 1 条后');

  // 第 3 帧：M2 也确认入队
  const f3m1 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1, j2], queueBubbleOn: true }, m1Text);
  const f3m2 = inspectFrame({ turns: runTurns, pending: [p2], queuedJobs: [j1, j2], queueBubbleOn: true }, m2Text);
  assert.equal(f3m1.count, 1);
  assert.equal(f3m2.count, 1);

  // 第 4 帧：第 1 轮结束，M1 升格进 turns（queuedJobs 移出 j1 仅留 j2）
  const promotedTurns = [
    runTurns[0],
    { ...runTurns[1], status: 'done' },
    { key: 't1:3', seq: 3, role: 'owner', status: 'done', body: m1Text, started_at: Math.floor(t0 / 1000) + 5 },
    { key: 't1:4', seq: 4, role: 'agent', status: 'running', job_id: '101', body: '', started_at: Math.floor(t0 / 1000) + 6 },
  ];
  const f4m1 = inspectFrame({ turns: promotedTurns, pending: [], queuedJobs: [j2], queueBubbleOn: true }, m1Text);
  const f4m2 = inspectFrame({ turns: promotedTurns, pending: [], queuedJobs: [j2], queueBubbleOn: true }, m2Text);
  assert.equal(f4m1.count, 1, '升格瞬间 M1 仅由 turns 渲染 1 次');
  assert.equal(f4m1.matched[0].slot, 'turns');
  assert.equal(f4m2.count, 1);
  assert.equal(f4m2.matched[0].slot, 'queued:job');

  // 第 5 帧（极端竞态）：发 M3 带 delivery=queue 恰逢上一轮结束，服务端跳过 queuedJobs 直达 turns，且 effect 尚未清 pending
  const m3Text = '直达新一轮的消息';
  const p3 = { id: 'op3', text: m3Text, baseSeq: 4, at: t0 + 8000, delivery: 'queue' };
  const directTurns = [
    ...promotedTurns.slice(0, 3),
    { ...promotedTurns[3], status: 'done' },
    { key: 't1:5', seq: 5, role: 'owner', status: 'done', body: m3Text, started_at: Math.floor(t0 / 1000) + 9 },
  ];
  for (const queueBubbleOn of [true, false]) {
    const f5 = inspectFrame({ turns: directTurns, pending: [p3], queuedJobs: [], queueBubbleOn }, m3Text);
    assert.equal(f5.count, 1, `直达 turns（queueBubbleOn=${queueBubbleOn}）在 effect 清理前也不得双显`);
    assert.equal(f5.matched[0].slot, 'turns');
  }
});

test('运行中补充（steer）→ 同 seq 容钟差回显、顺序追加、带附件与大厅 ob- 回显：任意帧严格 1 个气泡', () => {
  const t0 = 1_765_000_100_000;
  const baseTurns = [
    { key: 't2:1', seq: 1, role: 'owner', status: 'done', body: '原始任务', started_at: Math.floor(t0 / 1000) - 30 },
    { key: 't2:2', seq: 2, role: 'agent', status: 'running', job_id: '55', body: '处理中', started_at: Math.floor(t0 / 1000) - 25 },
  ];
  const steerText = '顺手把超时改到 30 秒';
  const pSteer = { id: 'op-steer', text: steerText, baseSeq: 2, at: t0 };

  // 第 0 帧：发出补充，尚未回显 -> PendingList 渲染 1 次
  const f0 = inspectFrame({ turns: baseTurns, pending: [pSteer], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f0.count, 1);
  assert.equal(f0.matched[0].slot, 'pending');

  // 第 1 帧：服务端将补充插到运行轮之前（占 seq=2，运行轮挪到 seq=3），存在 45 秒跨机钟差，且 effect 尚未清 pending
  const echoedSteerTurns = [
    baseTurns[0],
    { key: 't2:2-s', seq: 2, role: 'owner', status: 'done', body: steerText, started_at: Math.floor((t0 - 45_000) / 1000) },
    { ...baseTurns[1], seq: 3 },
  ];
  const f1 = inspectFrame({ turns: echoedSteerTurns, pending: [pSteer], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f1.count, 1, '同 seq 补充回显渲染同帧必须立刻去重，禁止 1 帧双气泡');
  assert.equal(f1.matched[0].slot, 'turns');

  // 第 2 帧：effect 清理 pending 后保持 1 个气泡
  const f2 = inspectFrame({ turns: echoedSteerTurns, pending: [], queuedJobs: [], queueBubbleOn: true }, steerText);
  assert.equal(f2.count, 1);
  assert.equal(f2.matched[0].slot, 'turns');

  // 带附件发送：服务端在正文后附加了附件说明块，同帧也不得双显
  const attText = '看下这张截图';
  const pAtt = { id: 'op-att', text: attText, baseSeq: 3, at: t0 + 5000, files: [{ name: 'shot.png', src: 'blob:1' }] };
  const attTurns = [
    ...echoedSteerTurns,
    { key: 't2:4', seq: 4, role: 'owner', status: 'done', body: `${attText}\n\n附件：shot.png`, started_at: Math.floor(t0 / 1000) + 6 },
  ];
  const fAtt0 = inspectFrame({ turns: echoedSteerTurns, pending: [pAtt], queuedJobs: [], queueBubbleOn: false }, (s) => s.startsWith(attText));
  const fAtt1 = inspectFrame({ turns: attTurns, pending: [pAtt], queuedJobs: [], queueBubbleOn: false }, (s) => s.startsWith(attText));
  assert.equal(fAtt0.count, 1);
  assert.equal(fAtt0.matched[0].slot, 'pending');
  assert.equal(fAtt1.count, 1);
  assert.equal(fAtt1.matched[0].slot, 'turns');

  // 大厅 ob-<op_id> 落盘回显：即使正文经过服务端整理，key 对上即同步去重
  const pRoom = { id: 'op-room', text: '给管家留个言', baseSeq: 4, at: t0 + 9000 };
  const roomTurns = [
    ...attTurns,
    { key: 'ob-op-room', seq: 5, role: 'owner', status: 'done', body: '给管家留个言', started_at: Math.floor(t0 / 1000) + 10 },
  ];
  const fRoom = inspectFrame({ turns: roomTurns, pending: [pRoom], queuedJobs: [], queueBubbleOn: false, room: true }, '给管家留个言');
  assert.equal(fRoom.count, 1);
  assert.equal(fRoom.matched[0].slot, 'turns');
});

test('停止 → 正在停 → 轮次结束（逐帧）：turns 单源停下后绝不被滞后快照闪回“在做”，且新开一轮不误锁停止按钮', () => {
  const t0 = 1_765_000_200_000;
  const staleSnapRunning = { state: '在做', tone: 'running', unseen: false, board: 'done', progress: { stopping: true } };
  const runningTurns = [
    { key: 't3:1', seq: 1, role: 'owner', status: 'done', body: '跑个长任务' },
    { key: 't3:2', seq: 2, role: 'agent', status: 'running', job_id: '88', body: '执行中' },
  ];

  // 第 0 帧：运行中，未点停止
  const r0 = L.resolveTopicRunning({ turnsReady: true, turns: runningTurns, snapTopic: staleSnapRunning });
  const s0 = Q.computeStoppingState({
    running: r0, liveJob: '88', outbox: [], turnStopping: false, topicStopping: false, stopOp: null, nowMs: t0,
  });
  assert.equal(r0, true);
  assert.equal(s0, false);

  // 第 1 帧：点击停止（payload 携带 target_job_id='88'），请求发出中
  assert.deepEqual(Q.buildStopPayload(false, '88'), { target_job_id: '88' });
  const stopOpPosted = { id: 'op-stop', posted: true, job: '88' };
  const s1 = Q.computeStoppingState({
    running: true,
    liveJob: '88',
    outbox: [{ kind: 'stop', state: 'new', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: false,
    stopOp: { id: 'op-stop', posted: false, job: '88' },
    nowMs: t0 + 100,
  });
  assert.equal(s1, true, '点击停止后立刻进入正在停');

  // 第 2 帧：回执 done，服务端标记 turn.stopping=true
  const s2 = Q.computeStoppingState({
    running: true,
    liveJob: '88',
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: true,
    topicStopping: true,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 800,
  });
  assert.equal(s2, true);

  // 第 3 帧：turns 率先落地 status='failed'，但低频快照仍滞后显示 tone='running' 且 progress.stopping=true
  const endedTurns = [
    runningTurns[0],
    { ...runningTurns[1], status: 'failed', stopping: false },
  ];
  const r3 = L.resolveTopicRunning({ turnsReady: true, turns: endedTurns, snapTopic: staleSnapRunning });
  const s3 = Q.computeStoppingState({
    running: r3,
    liveJob: Q.runningTargetJobId(endedTurns, 't3'),
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: true,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 1500,
  });
  const tone3 = L.resolveTopicHeadTone({
    topic: staleSnapRunning,
    baseTone: 'running',
    turnsReady: true,
    running: r3,
    failed: true,
    pressing: false,
    lastStatus: 'failed',
    snapLive: true,
  });
  assert.equal(r3, false, 'turns 已结束时 running 必须立刻为 false，不被低频快照 OR 拉回');
  assert.equal(s3, false, 'turns 已结束时 stopping 必须立刻释放');
  assert.equal(tone3, 'cancelled', '页头状态胶囊必须立刻收口为已停止，不闪回在做');

  // 第 4 帧：仅过 2 秒用户又开了新一轮（job_id='89'），旧 stopOp（job='88'）不得误锁新一轮的停止按钮
  const nextTurns = [
    ...endedTurns,
    { key: 't3:3', seq: 3, role: 'owner', status: 'done', body: '换个思路再跑' },
    { key: 't3:4', seq: 4, role: 'agent', status: 'running', job_id: '89', body: '' },
  ];
  const r4 = L.resolveTopicRunning({ turnsReady: true, turns: nextTurns, snapTopic: { state: '已停止', tone: 'cancelled', unseen: false } });
  const s4 = Q.computeStoppingState({
    running: r4,
    liveJob: Q.runningTargetJobId(nextTurns, 't3'),
    outbox: [{ kind: 'stop', state: 'done', payload: { target_job_id: '88' } }],
    turnStopping: false,
    topicStopping: false,
    stopOp: stopOpPosted,
    stopPhase: 'done',
    stopAt: t0 + 400,
    nowMs: t0 + 3000,
  });
  const tone4 = L.resolveTopicHeadTone({
    topic: { state: '已停止', tone: 'cancelled', unseen: false },
    baseTone: 'cancelled',
    turnsReady: true,
    running: r4,
    failed: false,
    pressing: false,
    lastStatus: 'running',
    snapLive: true,
  });
  assert.equal(r4, true);
  assert.equal(s4, false, '新一轮 job #89 不得被旧停止操作 job #88 锁死');
  assert.equal(tone4, 'running');
});

test('过程区折叠栏归一与源码接线：远程截断和本地折叠同时存在时合为单条，发送交接渲染期过滤已接线', () => {
  const merged = P.buildFoldBarPlan({
    mode: 'narrative',
    truncated: true,
    earlierOpen: false,
    earlierCount: 18,
    earlierSteps: 76,
    totalLocalPlain: 0,
    allToolsOpen: false,
    chapterStepBudget: 120,
  });
  assert.equal(merged.mergedIntoTrunc, true);
  assert.equal(merged.mergedNote, '当前页折叠了 18 段较早进展');
  assert.equal(merged.expandLabel, '展开较早 16 段');

  const localOnly = P.buildFoldBarPlan({
    mode: 'plain',
    truncated: false,
    earlierOpen: false,
    earlierCount: P.STEPS_PAGE_SIZE + 15,
    earlierSteps: 0,
    totalLocalPlain: P.STEPS_PAGE_SIZE + 27,
    allToolsOpen: false,
    chapterStepBudget: null,
  });
  assert.equal(localOnly.mergedIntoTrunc, false);
  assert.match(localOnly.expandLabel, new RegExp(`展开较早 ${P.STEPS_PAGE_SIZE} 步`, 'u'));

  const wf = readCv('Waterfall.tsx');
  assert.match(wf, /buildFoldBarPlan\(/u);
  assert.match(wf, /chapterSlice\.earlierCount > 0 && !foldPlan\.mergedIntoTrunc/u);
  assert.match(wf, /plainSlice\.earlierCount > 0 && !foldPlan\.mergedIntoTrunc/u);
  assert.match(readCv('ConvBits.tsx'), /visiblePendingItems\(pending/u);
  assert.match(readCv('QueuedBubbles.tsx'), /buildQueuedEntries\(jobs, pending, queueBubbleOn, turns \?\? \[\], roomLead\)/u);
  assert.match(readCv('Conversation.tsx'), /resolveTopicRunning\(/u);
  assert.match(readCv('TopicPage.tsx'), /resolveTopicHeadTone\(/u);
});
