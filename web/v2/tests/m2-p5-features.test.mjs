// M2-P5 核心业务视图单测：T 号链接与 5 级出处、7 态运行详情、驾驶舱分桶与豁免、共创分支防竞态、Mock API 对接 optimisticOps 与静态巡检门禁。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import { HubRequestError } from '@v2/net';
import {
  extractTopicNumbers,
  resolveFiveLevelQuestionSources,
  splitTopicRefs,
} from '../src/features/links/topicRef.ts';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
  groupStepsIntoChapters,
  splitRecentChapters,
} from '../src/features/runtime/liveStages.ts';
import {
  bucketDeskTopics,
  filterTopicsList,
  isNearAutoSettle,
} from '../src/features/cockpit/cockpitLogic.ts';
import {
  BRANCH_DISCARD_REASON_MAX,
  BRANCH_MERGE_TEXT_MAX,
  canBranchFromTopic,
  createDistillRaceGuard,
  sanitizeBranchUrlParams,
  truncateByCodePoints,
  validateDiscardReason,
  validateMergeText,
} from '../src/features/branch/branchLogic.ts';
import {
  MAX_ACTIVE_PROJECTS,
  MockWorkspaceEngine,
} from '../src/features/runtime/mockWorkspace.ts';

const V2_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

function walkFiles(dir) {
  const out = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    if (statSync(full).isDirectory()) {
      out.push(...walkFiles(full));
    } else {
      out.push(full);
    }
  }
  return out;
}

test('T 号解析与行内代码/围栏代码块边界：避开 GPT4、下划线和 ISO 时间戳', () => {
  const text = [
    '核对 T101 与 `T42` 和 `T42_suffix`，忽略 GPT4、T0、T1000000、T12_foo 与 2026-12-20T16:00。',
    '```',
    'T777 在围栏代码块里不转芯片',
    '```',
    '末尾再提一次 T101 与 T88。',
  ].join('\n');

  const segs = splitTopicRefs(text);
  const topics = segs.filter((s) => s.kind === 'topic');
  assert.deepEqual(
    topics.map((t) => ({ number: t.number, codeLike: t.codeLike })),
    [
      { number: 101, codeLike: false },
      { number: 42, codeLike: true },
      { number: 101, codeLike: false },
      { number: 88, codeLike: false },
    ],
  );
  assert.deepEqual(extractTopicNumbers(text), [101, 42, 88]);
});

test('5 级问题卡出处解析：按优先级去重、限 6 条统计省略数并标 Level 5 inferred', () => {
  const res = resolveFiveLevelQuestionSources({
    explicitSources: [{ number: 101, title: '主来源', custody: 'owner' }],
    approvalTopics: [{ number: 102 }, { number: 101 }],
    handoffSource: { number: 103 },
    inboxReceiptTopics: [{ number: 104 }, { number: 105 }],
    fallbackTexts: ['正文涉及 T106、T107、T108 与重复的 T102'],
  });

  assert.equal(res.label, '依据来源');
  assert.equal(res.items.length, 6);
  assert.equal(res.omitted, 2);
  assert.deepEqual(
    res.items.map((x) => [x.number, x.level, Boolean(x.inferred)]),
    [
      [101, 1, false],
      [102, 2, false],
      [103, 3, false],
      [104, 4, false],
      [105, 4, false],
      [106, 5, true],
    ],
  );

  const single = resolveFiveLevelQuestionSources({
    explicitSources: [{ number: 12 }],
  });
  assert.equal(single.label, '说明来自');
  assert.equal(single.omitted, 0);
});

test('7 态运行详情、静默提醒与三角色统一默认展开最近 3 章', () => {
  for (const key of [
    'queued',
    'starting',
    'preparing',
    'waiting_model',
    'reasoning',
    'streaming',
    'tool_running',
    'running_tool',
    'waiting_command',
    'waiting_user',
    'settling',
    'stopping',
  ]) {
    const meta = getLiveStageMeta(key);
    assert.ok(meta.label.length > 0);
    assert.ok(meta.shortLabel.length > 0);
  }

  assert.equal(formatDurationSeconds(45), '45 秒');
  assert.equal(formatDurationSeconds(195), '3 分 15 秒');

  const now = 1_700_000_500;
  const silence = computeLiveSilence(
    {
      stage: 'waiting_model',
      started_at: now - 210,
      stage_since: now - 195,
      last_activity_at: now - 195,
      quiet_warn_seconds: 180,
      auto_stop_seconds: 600,
    },
    now - 210,
    now,
  );
  assert.equal(silence.isQuietWarn, true);
  assert.equal(silence.autoStopRemainingSec, 405);
  assert.match(silence.quietHint ?? '', /已静默 3 分钟/);

  const steps = Array.from({ length: 5 }, (_, idx) => ({
    job_key: 'job_x',
    step_seq: idx + 1,
    kind: 'stage',
    status: idx === 4 ? 'running' : 'done',
    payload: { title: `章节 ${idx + 1}` },
  }));
  const chapters = groupStepsIntoChapters(steps);
  const { earlier, recent } = splitRecentChapters(chapters);
  assert.equal(earlier.length, 2);
  assert.equal(recent.length, 3);
  assert.equal(recent[2].title, '章节 5');
});

test('驾驶舱在手三段分桶、3 天自动沉降 5 条豁免红线与全部话题多维筛选', () => {
  const now = 1_700_500_000;
  const mk = (id, num, tone, extra = {}) => ({
    id,
    number: num,
    title: `话题 ${num}`,
    tone,
    project_id: null,
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: now - 55 * 3600,
    rev: 1,
    ...extra,
  });

  const tWait = mk('t1', 1, 'waiting');
  const tRun = mk('t2', 2, 'running');
  const tIdle = mk('t3', 3, 'idle');
  const tPinned = mk('t4', 4, 'idle', { pinned_at: now - 100 });
  const tUnread = mk('t5', 5, 'done', { unread: true });

  const buckets = bucketDeskTopics([tWait, tRun, tIdle]);
  assert.equal(buckets.action.length, 1);
  assert.equal(buckets.running.length, 1);
  assert.equal(buckets.continue.length, 1);

  assert.equal(isNearAutoSettle(tIdle, { nowSec: now }), true);
  assert.equal(isNearAutoSettle(tPinned, { nowSec: now }), false, '置顶豁免自动沉降');
  assert.equal(isNearAutoSettle(tUnread, { nowSec: now }), false, '未读豁免自动沉降');
  assert.equal(isNearAutoSettle(tWait, { nowSec: now }), false, '待处理豁免自动沉降');
  assert.equal(
    isNearAutoSettle(tIdle, { nowSec: now, inManualGroup: true }),
    false,
    '手动分组豁免自动沉降',
  );
  assert.equal(
    isNearAutoSettle(tIdle, { nowSec: now, hasActiveWatcher: true }),
    false,
    '活跃守候豁免自动沉降',
  );

  const filtered = filterTopicsList(
    [tWait, tRun, tIdle],
    () => undefined,
    { query: 'T2', status: 'running', desk: 'desk' },
  );
  assert.deepEqual(
    filtered.map((t) => t.id),
    ['t2'],
  );
});

test('共创分支边界：URL 忽略 excerpt、码点安全裁剪、防竞态手改保护与字数校验', () => {
  assert.equal(canBranchFromTopic({ kind: 'topic' }), true);
  assert.equal(canBranchFromTopic({ kind: 'topic', isGroupChat: true }), false);
  assert.equal(canBranchFromTopic({ kind: 'topic', readonlyReason: '已退群' }), false);
  assert.equal(canBranchFromTopic({ kind: 'topic', branchState: 'discarded' }), false);
  assert.equal(canBranchFromTopic({ kind: 'topic', supportsBranch: false }), false);

  const parsed = sanitizeBranchUrlParams('?from=t_101&seq=3&project=p_1&excerpt=INJECTED');
  assert.deepEqual(parsed, { from: 't_101', seq: 3, project: 'p_1' });
  assert.equal('excerpt' in parsed, false);

  const clipped = truncateByCodePoints('你好😀世界测试', 4);
  assert.equal(clipped.truncated, true);
  assert.equal(clipped.text, '你好😀…');

  const guard = createDistillRaceGuard();
  const s1 = guard.begin();
  guard.markManualEdit();
  assert.deepEqual(guard.canApply(s1), { apply: false, reason: 'manual_edit' });
  guard.finish(s1);

  const s2 = guard.begin();
  const s3 = guard.begin();
  assert.deepEqual(guard.canApply(s2), { apply: false, reason: 'stale' });
  assert.deepEqual(guard.canApply(s3), { apply: true });
  guard.finish(s3);

  assert.equal(validateMergeText('').ok, false);
  assert.equal(validateMergeText('a'.repeat(BRANCH_MERGE_TEXT_MAX + 1)).ok, false);
  assert.equal(validateMergeText('简洁明确的并回结论').ok, true);
  assert.equal(validateDiscardReason('b'.repeat(BRANCH_DISCARD_REASON_MAX + 1)).ok, false);
  assert.equal(validateDiscardReason('方向不合适，先不采纳').ok, true);
});

test('MockWorkspaceEngine 对接 EntityStore 与 optimisticOps：单路停止、409 回滚、分组 50 上限与共创并回/舍弃', async () => {
  let fakeNow = 1_700_001_000;
  const store = new EntityStore('light');
  const engine = new MockWorkspaceEngine(store, undefined, {
    mockOnly: true,
    nowSec: () => fakeNow,
  });
  engine.loadDemoBootstrap();

  // 1) 管家并行支线按 target_job_id 单路停止：停支线 1（4011），主线（4010）仍保持 running
  await engine.stopRunByJobId('butler', '4011', 'job_butler_s1');
  const tracks = engine.getButlerTracks();
  assert.equal(tracks.find((t) => t.jobId === '4011')?.status, 'stopped');
  assert.equal(tracks.find((t) => t.jobId === '4010')?.status, 'running');
  assert.equal(store.getInflightOps().length, 0);

  // 2) 排队气泡原地改词与撤回
  await engine.editButlerQueueItem('bq_1', '改词后的排队消息');
  assert.equal(engine.getButlerQueued()[0]?.text, '改词后的排队消息');
  await engine.editButlerQueueItem('bq_1', null);
  assert.equal(engine.getButlerQueued().length, 0);

  // 3) 问题卡拍板与撤销同步更新 EntityStore
  await engine.answerQuestion('q_1', 'opt_parallel', '先灰度一周');
  assert.equal(store.getEntity('question', 'q_1')?.status, 'answered');
  assert.equal(store.getEntity('project', 'p_1')?.pending_count, 0);
  await engine.undoQuestionAnswer('q_1');
  assert.equal(store.getEntity('question', 'q_1')?.status, 'open');
  assert.equal(store.getEntity('project', 'p_1')?.pending_count, 1);

  // 4) 共创分支提炼并回（next_turn 写入原话题待附入背景，原话题下一轮发话自动消费）
  const distilled = await engine.distillBranch('t_101');
  assert.ok(distilled.text.length > 0);
  const beforeNotes = engine.getTopicExtra('t_101').pendingBranchNotes.length;
  await engine.mergeBranch('t_101', '保留横向滚动加右缘渐隐方案', 'next_turn');
  assert.equal(engine.getTopicExtra('t_101').pendingBranchNotes.length, beforeNotes + 1);
  await engine.sendMessage('t_101', '按这份共创结论开始执行');
  assert.equal(engine.getTopicExtra('t_101').pendingBranchNotes.length, 0);

  // 5) 舍弃共创分支：终态不可复活，二次舍弃不覆写首次不采纳原因
  engine.openOrCreateBranch('t_102', '测试备选思路');
  await engine.discardBranch('t_102', '改动面过大先放弃');
  assert.equal(engine.getBranchForOrigin('t_102')?.state, 'discarded');
  assert.equal(engine.getBranchForOrigin('t_102')?.discardReason, '改动面过大先放弃');
  await engine.discardBranch('t_102', '二次覆盖尝试');
  assert.equal(engine.getBranchForOrigin('t_102')?.discardReason, '改动面过大先放弃');
  await assert.rejects(() => engine.sendBranchMessage('t_102', '继续发'), /已舍弃/);

  // 6) 分组全生命周期与 50/50 活跃专项满额拦截
  const gid = await engine.createGroup({
    title: '测试分组',
    avatarColor: '#0F766E',
    avatarIcon: 'folder',
    topicIds: ['t_106'],
  });
  assert.equal(store.getEntity('project', gid)?.mode, 'group');
  assert.equal(store.getEntity('topic', 't_106')?.project_id, gid);

  // 填满 50 个活跃专项验证上限拦截
  for (let i = 2; i <= MAX_ACTIVE_PROJECTS; i += 1) {
    store.applyDelta({
      t: 'delta',
      generation: store.getCursorMeta().generation,
      seq: store.getSeq() + 1,
      entity: 'project',
      id: `p_cap_${i}`,
      op: 'upsert',
      rev: 1,
      patch: {
        id: `p_cap_${i}`,
        title: `满额专项 ${i}`,
        mode: 'project',
        status: 'active',
        tone: 'idle',
        pending_count: 0,
        running_count: 0,
        updated_at: fakeNow,
      },
    });
  }
  await assert.rejects(() => engine.upgradeGroupToProject(gid, 'silent'), /活跃专项已达上限/);

  // 降级专项同步把托管子话题转回我在手，解散分组不删话题
  await engine.downgradeProjectToGroup('p_1');
  assert.equal(store.getEntity('project', 'p_1')?.mode, 'group');
  assert.equal(store.getEntity('topic', 't_102')?.custody, 'owner');
  await engine.dissolveGroup(gid);
  assert.equal(store.getEntity('project', gid), undefined);
  assert.equal(store.getEntity('topic', 't_106')?.project_id, null);

  // 7) 服务端显式返回 409 rev_conflict 时，optimisticOps 必须回滚叠加层不走本地 Mock 吞错
  const conflictEngine = new MockWorkspaceEngine(
    store,
    {
      async sendOp() {
        throw new HubRequestError(409, { code: 'rev_conflict', message: '版本冲突' });
      },
    },
    { mockOnly: false },
  );
  const origTitle = store.getEntity('topic', 't_101')?.title;
  await assert.rejects(() => conflictEngine.renameTopic('t_101', '应被回滚的标题'), /版本冲突/);
  assert.equal(store.getEntity('topic', 't_101')?.title, origTitle);
});

test('静态门禁：TopicByNumberRedirect 收口 readyToLookup、TopicChip 零 12 色随机圆点、无禁词与旧样式污染', () => {
  const routesSrc = readFileSync(join(V2_ROOT, 'src', 'routes.tsx'), 'utf8');
  assert.match(routesSrc, /const\s+readyToLookup\s*=\s*conn\.bootstrapped\s*\|\|\s*conn\.connState\s*===\s*'offline'\s*\|\|\s*conn\.connState\s*===\s*'halted'/u);
  assert.doesNotMatch(routesSrc, /\[[^\]]*conn\.connState[^\]]*\]/u);

  const chipSrc = readFileSync(join(V2_ROOT, 'src', 'features', 'links', 'TopicChip.tsx'), 'utf8');
  assert.doesNotMatch(chipSrc, /topicColor|topicIndex|t-chip-dot/u, 'TopicChip 不得渲染 12 色随机哈希圆点');

  const forbiddenCopy = [
    '下窗',
    '轻分组',
    '快事',
    '新建话题',
    '开新话题',
    '主线程',
    '私聊区',
    '定时任务',
    '小模型判断',
    '话题摘要',
    '进行中',
    '已完成',
  ];

  const featureFiles = [
    ...walkFiles(join(V2_ROOT, 'src', 'features')),
    join(V2_ROOT, 'src', 'routes.tsx'),
  ];
  for (const file of featureFiles) {
    const content = readFileSync(file, 'utf8');
    assert.doesNotMatch(content, /@lark-apaas|@client\//u, `${file} 不得耦合旧前端或妙搭`);
    assert.doesNotMatch(content, /--(?:ui|cv|z)-[a-z0-9-]+/u, `${file} 不得引用旧样式变量`);
    for (const word of forbiddenCopy) {
      assert.equal(content.includes(word), false, `${file} 出现禁用/生造词：${word}`);
    }
  }
});
