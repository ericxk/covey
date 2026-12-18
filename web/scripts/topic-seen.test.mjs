// 话题已读（data/topicSeen.ts + conv-store.ts + sendOp.ts + use-snapshot.ts + Conversation.tsx + Sidebar.tsx）：
// 1. 按轮次/任务版本去重，同一话题后续新轮次仍会自动发 seen，失败后按退避和次数上限再试，记失败要对上这一次的 op_id；
// 2. 已读意图挡住并发 /api/snapshot 轮询与侧栏悬停冻结回退，且绝不压住更新一轮的新结果；
// 3. 发件失败或超时后准确回滚。跑：npm run test:seen
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  SEEN_INTENT_MS,
  makeSeenIntent,
  restoreSeenTopic,
  seenCovers,
  seenToken,
  withSeenIntents,
} from '../client/src/data/topicSeen.ts';
import { SEEN_MAX_FAILS, bindSeenOp, failSeenSent, markSeenSent } from '../client/src/lib/conv-store.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

const topic = (key, extra = {}) => ({
  key,
  kind: 'topic',
  title: key,
  unseen: true,
  tone: 'result',
  round: 4,
  updated_at: 1000,
  latest_job_id: '11805',
  ...extra,
});

test('按轮次版本去重：同一版结果只发一次，新一轮结果再次发 seen；失败后按退避和次数上限才再发，不清掉记录', () => {
  const r4 = topic('t1338', { round: 4, latest_job_id: '11805', updated_at: 1000 });
  const r5 = topic('t1338', { round: 5, latest_job_id: '11810', updated_at: 2000 });
  const sig4 = seenToken(r4);
  const sig5 = seenToken(r5);
  assert.notEqual(sig4, sig5);
  const realNow = Date.now;
  let clock = 1_000_000;
  Date.now = () => clock;
  let n = 0;
  // 照 sendQuiet：放行以后马上绑上这一次的 op_id
  const send = (sig) => {
    if (!markSeenSent('t1338', sig)) return '';
    n += 1;
    bindSeenOp('t1338', `op-${n}`);
    return `op-${n}`;
  };
  try {
    assert.ok(send(sig4));
    assert.equal(send(sig4), '', '同一轮不重复发 seen');
    let cur = send(sig5);
    assert.ok(cur, '同一话题第 5 轮必须再次发 seen');
    assert.equal(send(sig5), '');

    // 第 5 轮失败：蓝点回来后页面马上再问，退避时间内不放行
    failSeenSent('t1338', cur);
    assert.equal(send(sig5), '', '刚失败不马上重发');
    clock += 1999;
    assert.equal(send(sig5), '');
    clock += 1;
    cur = send(sig5);
    assert.ok(cur, '第一次退避 2 秒后放行');
    // 退避按次数翻倍，连续失败到上限后不再自动发（算上第一次，同一版一共发了 sent 次）
    let sent = 2;
    for (let i = 0; i < 40; i += 1) {
      failSeenSent('t1338', cur);
      clock += 61_000;
      const got = send(sig5);
      if (got) {
        sent += 1;
        cur = got;
      }
    }
    assert.equal(sent, SEEN_MAX_FAILS, `同一版自动发的次数封顶 ${SEEN_MAX_FAILS} 次`);
    // 失败只记眼下这一次：重复报失败不再累加
    failSeenSent('t1338', cur);
    assert.equal(send(sig5), '');
    // 新一版结果不受上一版的失败影响
    const r6 = topic('t1338', { round: 6, latest_job_id: '11811', updated_at: 3000 });
    assert.ok(send(seenToken(r6)));
  } finally {
    Date.now = realNow;
  }
});

test('记失败要对上这一次的 op_id：旧版请求晚到的失败、没绑上的、别的 op_id 都不算', () => {
  const realNow = Date.now;
  let clock = 5_000_000;
  Date.now = () => clock;
  try {
    assert.equal(markSeenSent('t-op', 'v1'), true);
    bindSeenOp('t-op', 'op-v1');
    assert.equal(markSeenSent('t-op', 'v2'), true, '新一版照常发');
    bindSeenOp('t-op', 'op-v2');
    failSeenSent('t-op', 'op-v1');
    clock += 3000;
    assert.equal(markSeenSent('t-op', 'v2'), false, '第一版晚到的失败不能把第二版记成失败、放出重发');
    failSeenSent('t-op', 'op-other');
    assert.equal(markSeenSent('t-op', 'v2'), false, '对不上的 op_id 不算');
    // 网页服务换了号：跟着换绑，换号后的失败才算
    bindSeenOp('t-op', 'op-v2b', 'op-v2');
    failSeenSent('t-op', 'op-v2');
    clock += 3000;
    assert.equal(markSeenSent('t-op', 'v2'), false);
    failSeenSent('t-op', 'op-v2b');
    clock += 2000;
    assert.equal(markSeenSent('t-op', 'v2'), true, '换号后的那次失败才记，退避过了再发');
    // 已经绑上的不被别的 op_id 换掉
    bindSeenOp('t-op', 'op-stranger');
    failSeenSent('t-op', 'op-stranger');
    clock += 3000;
    assert.equal(markSeenSent('t-op', 'v2'), false);
  } finally {
    Date.now = realNow;
  }
});

test('记录最多留 200 个话题：再多时丢最早的一个，后面的照样去重', () => {
  for (let i = 0; i < 201; i += 1) assert.equal(markSeenSent(`k-${i}`, 'v'), true);
  assert.equal(markSeenSent('k-1', 'v'), false, '第 2 个还在，照样去重');
  assert.equal(markSeenSent('k-200', 'v'), false, '第 201 个照样去重');
  assert.equal(markSeenSent('k-0', 'v'), true, '最早的一个被挤掉，可以再发');
});

test('已读意图挡住并发快照回写，但不压住新一轮结果；过期后自动失效', () => {
  const now = 50_000;
  const r4 = topic('t1', { round: 4, latest_job_id: '100', updated_at: 1000 });
  const intent = makeSeenIntent(r4, now);
  assert.ok(intent);
  const intents = new Map([['t1', intent]]);

  // 并发快照仍带回旧的第 4 轮 unseen=true：被意图盖住，保持 unseen=false, tone=done
  const stale = [r4, topic('t2', { unseen: false, tone: 'done' })];
  const overlaid = withSeenIntents(stale, intents, now + 500);
  assert.equal(overlaid[0].unseen, false);
  assert.equal(overlaid[0].tone, 'done');
  assert.equal(overlaid[1], stale[1]);

  // 同一轮的 updated_at 轻微推进（如后台补写任务字段），仍算同一版结果
  assert.equal(seenCovers({ ...r4, updated_at: 1020 }, intent), true);

  // 第 5 轮新结果到来：旧的第 4 轮意图不能压住它
  const r5 = topic('t1', { round: 5, latest_job_id: '101', updated_at: 1030 });
  assert.equal(seenCovers(r5, intent), false);
  const nextList = [r5];
  assert.equal(withSeenIntents(nextList, intents, now + 1000), nextList, '新一轮原样保留 unseen=true');

  // 服务端已确认 unseen=false 时原样返回同一数组引用
  const confirmed = [{ ...r4, unseen: false, tone: 'done' }];
  assert.equal(withSeenIntents(confirmed, intents, now + 1000), confirmed);

  // 超过 SEEN_INTENT_MS 后不再覆盖
  const expiredList = [r4];
  assert.equal(withSeenIntents(expiredList, intents, now + SEEN_INTENT_MS), expiredList);

  // 非普通话题（管家/负责人）不建意图也不被覆盖
  assert.equal(makeSeenIntent(topic('bt', { kind: 'butler' }), now), null);
});

test('seen 失败回滚只恢复同一版结果，不覆盖已到达的新一轮', () => {
  const now = 10_000;
  const r4 = topic('t1', { round: 4, latest_job_id: '100', updated_at: 1000 });
  const intent = makeSeenIntent(r4, now);
  const optimistic = { ...r4, unseen: false, tone: 'done' };
  const rolled = restoreSeenTopic(optimistic, intent);
  assert.equal(rolled.unseen, true);
  assert.equal(rolled.tone, 'result');

  const r5Done = { ...r4, round: 5, latest_job_id: '101', updated_at: 2000, unseen: false, tone: 'done' };
  assert.equal(restoreSeenTopic(r5Done, intent), r5Done);
});

test('前后端关键接线：Conversation 按可见态门控、sendOp 登记统一 pendingOps 并按失败回滚、use-snapshot 与 Sidebar 统一叠加', () => {
  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /usePageVisible\(\)/u);
  assert.match(conv, /const topicUnread: boolean = Boolean\(topicView\?\.unreadResult\);/u);
  assert.match(conv, /!paneActive \|\| !pageVisible \|\| !topicUnread/u);
  assert.match(conv, /markSeenSent\(topicKey, seenSig\)/u);

  const sendOp = read('cv/sendOp.ts');
  assert.match(sendOp, /registerPendingOp\(qc, body, 'sending'\)/u);
  assert.match(sendOp, /noteSeenFailed\(/u);

  const snap = read('hooks/use-snapshot.ts');
  assert.match(snap, /pendingOps\.reconcileSnapshot\(data\)/u);
  assert.match(snap, /cachedOverlaySnapshot\(res\.data, snapOps\)/u);

  const side = read('cv/Sidebar.tsx');
  assert.match(side, /const snapOps = useSnapshotOps\(\);/u);
  assert.match(side, /cachedOverlaySnapshot\(hold\.view, snapOps\)/u);
});
