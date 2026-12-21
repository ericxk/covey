// M2-P5 核心业务视图与交互单测：覆盖 5 组逻辑对抗、21+ 写命令契约对拍、在线严格回滚、共创边界、驾驶舱 4 态与增强静态门禁。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore, deriveOptimisticPatch } from '@v2/store';
import { HubRequestError } from '@v2/net';
import { HUB_WRITE_OPS } from '@v2/shared';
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
  checkActiveProjectCap,
  filterAndSortCockpitProjects,
  filterTopicsList,
  isNearAutoSettle,
  isProjectArchiveExempt,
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
  BUTLER_TRACK_RESUMABLE_SEC,
  MAX_ACTIVE_PROJECTS,
  MockWorkspaceEngine,
} from '../src/features/runtime/mockWorkspace.ts';

const V2_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const VALID_OPS = new Set(HUB_WRITE_OPS);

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

test('T 号解析与边界防护：跳过 URL、路径、版本、小数、时间、未闭合围栏代码块且防 ReDoS', () => {
  const text = [
    '核对 T101 与 `T42` 和 `T42_suffix`，忽略 GPT4、T0、T1000000、T12_foo 与 2026-12-20T16:00。',
    '跳过 URL https://example.com/issues/T201 与 https://a.b/?x=T202',
    '跳过路径 foo/T203/bar、C:\\dir\\T204\\a、file-T205.txt、v1.0-T206、T207.45、UTC+8 T12:30。',
    '```',
    'T777 在闭合围栏代码块里不转芯片',
    '```',
    '正常芯片 T88 与 <img src=x onerror=alert(1)> T99。',
    '```ts',
    'const x = "T888 在流式未闭合围栏代码块里也不转芯片";',
  ].join('\n');

  const segs = splitTopicRefs(text);
  const topics = segs.filter((s) => s.kind === 'topic');
  assert.deepEqual(
    topics.map((t) => ({ number: t.number, codeLike: t.codeLike })),
    [
      { number: 101, codeLike: false },
      { number: 42, codeLike: true },
      { number: 88, codeLike: false },
      { number: 99, codeLike: false },
    ],
  );
  assert.deepEqual(extractTopicNumbers(text), [101, 42, 88, 99]);

  // 线性扫描防 ReDoS
  const t0 = performance.now();
  const stress = '```' + 'a'.repeat(50_000) + ' ' + '`'.repeat(10_000) + ' T101';
  const stressSegs = splitTopicRefs(stress);
  const elapsed = performance.now() - t0;
  assert.ok(elapsed < 100, `ReDoS 压力耗时过长：${elapsed}ms`);
  assert.ok(stressSegs.length > 0);
});

test('5 级问题卡出处解析：去重限 6 条、标 Level 5 inferred 并兼容 maxItems=NaN', () => {
  const res = resolveFiveLevelQuestionSources({
    explicitSources: [{ number: 101, topicId: 't_101', title: '主来源', custody: 'owner' }],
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

  const nanRes = resolveFiveLevelQuestionSources({
    explicitSources: [{ number: 12 }],
    maxItems: Number.NaN,
  });
  assert.equal(nanRes.items.length, 1);
  assert.equal(nanRes.label, '说明来自');
});

test('7 态运行详情、静默提醒与章节聚合失败态最高优先级', () => {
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

  // 同一章节内出现 failed 步骤后，后续 done/running 步骤不得覆写章节失败态
  const mixedSteps = [
    { job_key: 'j1', step_seq: 1, kind: 'stage', status: 'done', payload: { title: '核验阶段' } },
    { job_key: 'j1', step_seq: 2, kind: 'tool', status: 'failed', payload: { name: '执行报错' } },
    { job_key: 'j1', step_seq: 3, kind: 'tool', status: 'done', payload: { name: '收尾清理' } },
    { job_key: 'j1', step_seq: 4, kind: 'tool', status: 'running', payload: { name: '补充检查' } },
  ];
  const mixedChapters = groupStepsIntoChapters(mixedSteps);
  assert.equal(mixedChapters.length, 1);
  assert.equal(mixedChapters[0].status, 'failed');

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

test('驾驶舱分桶、专项 4 态筛选、7 天豁免、待决置顶与 50 活跃专项单入口校验', () => {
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
  assert.equal(isNearAutoSettle(tIdle, { nowSec: now, inManualGroup: true }), false);
  assert.equal(isNearAutoSettle(tIdle, { nowSec: now, hasActiveWatcher: true }), false);

  const mkProj = (id, status, extra = {}) => ({
    id,
    title: `专项 ${id}`,
    mode: 'project',
    status,
    tone: 'idle',
    pending_count: 0,
    running_count: 0,
    updated_at: now - 100,
    rev: 1,
    ...extra,
  });

  const projs = [
    mkProj('p_active_old', 'active', { updated_at: now - 500 }),
    mkProj('p_active_new', 'active', { updated_at: now - 10 }),
    mkProj('p_archived_no_q', 'archived', { updated_at: now - 10 * 86_400 }),
    mkProj('p_finished_no_q', 'finished', { updated_at: now - 10 * 86_400 }),
    mkProj('p_paused_with_q', 'paused', { updated_at: now - 800 }),
  ];
  const pendingSet = new Set(['p_paused_with_q']);
  const activeView = filterAndSortCockpitProjects(projs, pendingSet, {
    statusFilter: 'active',
    nowSec: now,
  });
  // 已收起/已收尾且无待决问题的绝不混入活跃区；实表有未决问题的专项始终置顶
  assert.deepEqual(
    activeView.map((p) => p.id),
    ['p_paused_with_q', 'p_active_new', 'p_active_old'],
  );
  assert.deepEqual(
    filterAndSortCockpitProjects(projs, pendingSet, { statusFilter: 'archived', nowSec: now }).map(
      (p) => p.id,
    ),
    ['p_archived_no_q'],
  );
  // 7 天归档豁免
  assert.equal(isProjectArchiveExempt(mkProj('p_recent', 'active', { updated_at: now - 2 * 86_400 }), { nowSec: now }), true);
  assert.equal(isProjectArchiveExempt(mkProj('p_stale', 'active', { updated_at: now - 8 * 86_400 }), { nowSec: now }), false);
  assert.equal(isProjectArchiveExempt(mkProj('p_stale_q', 'active', { updated_at: now - 8 * 86_400 }), { hasPendingQuestion: true, nowSec: now }), true);

  // 50 活跃专项单入口：自身已活跃幂等豁免
  const full50 = Array.from({ length: MAX_ACTIVE_PROJECTS }, (_, i) => mkProj(`p_${i + 1}`, 'active'));
  assert.equal(checkActiveProjectCap(full50, 'p_1').ok, true, '自身已是活跃专项应幂等豁免');
  assert.equal(checkActiveProjectCap(full50, 'g_new').ok, false, '非活跃项满额应拦截');

  const filtered = filterTopicsList(
    [tWait, tRun, tIdle],
    () => undefined,
    { query: 'T2', status: 'running', desk: 'desk' },
  );
  assert.deepEqual(filtered.map((t) => t.id), ['t2']);
});

test('[对抗 1] 在线模式 200 OK 不伪造假回复、不篡改 seq/rev、200 ok:false 严格回滚且消费服务端 ID', async () => {
  const store = new EntityStore('light');
  store.applyBootstrap({
    generation: 'real-gen',
    head_seq: 100,
    min_seq: 1,
    hub_rev: 'hub-real',
    desk_topics: [
      {
        id: 't_real_1',
        number: 501,
        title: '真实话题',
        tone: 'idle',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: 1_700_000_000,
        rev: 7,
      },
    ],
    topic_desks: [],
    projects_summary: [],
    pending_questions: [],
    active_runs: [],
  });

  const sentReqs = [];
  let nextOk = true;
  const realHubClient = {
    async sendOp(req, opId) {
      sentReqs.push({ req, opId });
      if (!nextOk) {
        return {
          op_id: opId || 'op-reject',
          ok: false,
          generation: 'real-gen',
          seq: 105,
          result: { message: '后端校验拒绝' },
        };
      }
      return {
        op_id: opId || 'op-1',
        ok: true,
        generation: 'real-gen',
        seq: 105,
        result: { topic_id: 't_server_999', project_id: 'p_server_888' },
      };
    },
  };

  const engine = new MockWorkspaceEngine(store, realHubClient, { mockOnly: false });
  await engine.sendMessage('t_real_1', '请问真后端进度');
  assert.equal(
    engine.getTopicTurns('t_real_1').some((t) => t.text.includes('收到，已按你的要求')),
    false,
    '在线模式 200 OK 绝不得伪造本地假回复',
  );
  assert.equal(store.getSeq(), 100, '在线模式在真 WS delta 抵达前绝不得篡改 cursor.seq');
  assert.equal(store.getRawEntity('topic', 't_real_1')?.rev, 7, '绝不得篡改 raw.rev');
  assert.equal(sentReqs[0].req.expect_rev, 7, '非创建写操作必须透传 expect_rev');

  const returnedTopicId = await engine.launchTopic({ title: '真实新建话题' });
  assert.equal(returnedTopicId, 't_server_999', 'launchTopic 必须消费服务端返回的 topic_id');

  const returnedGroupId = await engine.createGroup({
    title: '真实分组',
    avatarColor: '#0F766E',
    avatarIcon: 'folder',
    topicIds: [],
  });
  assert.equal(returnedGroupId, 'p_server_888', 'createGroup 必须消费服务端返回的 project_id');

  // HTTP 200 { ok: false } 必须抛错并彻底撤除乐观 overlay
  nextOk = false;
  await assert.rejects(() => engine.renameTopic('t_real_1', '会被拒的新标题'), /后端校验拒绝/);
  assert.equal(store.getEntity('topic', 't_real_1')?.title, '真实话题');
  assert.equal(store.getRawEntity('topic', 't_real_1')?.rev, 7);
});

test('[对抗 2] 在线模式严禁吞错：断网 TypeError、超时 AbortError、503、404、409 均须抛错并严格回滚', async () => {
  const errors = [
    new TypeError('Failed to fetch'),
    Object.assign(new Error('Aborted'), { name: 'AbortError' }),
    new HubRequestError(503, { code: 'hub_unavailable', message: '服务暂不可用' }),
    new HubRequestError(404, { code: 'not_found', message: '目标不存在' }),
    new HubRequestError(409, { code: 'rev_conflict', message: '版本冲突' }),
  ];

  for (const thrown of errors) {
    const store = new EntityStore('light');
    const engine = new MockWorkspaceEngine(
      store,
      {
        async sendOp() {
          throw thrown;
        },
      },
      { mockOnly: false },
    );
    engine.loadDemoBootstrap();
    const beforeTitle = store.getEntity('topic', 't_101')?.title;
    await assert.rejects(() => engine.renameTopic('t_101', '绝不应生效的假标题'));
    assert.equal(
      store.getEntity('topic', 't_101')?.title,
      beforeTitle,
      `错误 ${thrown.name}/${thrown.message} 必须回滚 overlay`,
    );
  }
});

test('[对抗 3] 共创分支：discarded 终态不可覆写复活、merge 校验 4000 码点、discard 校验 300 码点且零孤立代理对', async () => {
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
  assert.equal(clipped.text.isWellFormed(), true);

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

  const store = new EntityStore('light');
  const engine = new MockWorkspaceEngine(store, undefined, { mockOnly: true });
  engine.loadDemoBootstrap();

  // 超过 300 码点必须显式拒绝而非 UTF-16 slice 截断劈开 emoji
  engine.openOrCreateBranch('t_102', '初始摘录');
  await assert.rejects(
    () => engine.discardBranch('t_102', 'a'.repeat(299) + '😀' + '超限内容'),
    /300 字/,
  );

  // 精确 300 码点（含 emoji，UTF-16 长度 301）完整保留且无孤立代理对
  const exact300 = 'a'.repeat(299) + '😀';
  await engine.discardBranch('t_102', exact300);
  const discardedReason = engine.getBranchForOrigin('t_102')?.discardReason ?? '';
  assert.equal(discardedReason, exact300);
  assert.equal(discardedReason.isWellFormed(), true);

  // openOrCreateBranch 绝不得覆写或复活已 discarded 分支
  engine.openOrCreateBranch('t_102', '再次点开共创');
  assert.equal(engine.getBranchForOrigin('t_102')?.state, 'discarded');
  assert.equal(engine.getBranchForOrigin('t_102')?.discardReason, exact300);
  await assert.rejects(() => engine.sendBranchMessage('t_102', '复活尝试'), /已舍弃/);

  // mergeBranch 引擎侧显式拒绝 >4000 码点正文
  await assert.rejects(
    () => engine.mergeBranch('t_101', '字'.repeat(BRANCH_MERGE_TEXT_MAX + 1), 'next_turn'),
    /4000 字/,
  );
});

test('[对抗 4] 真实空白工作区在线启动零 mockSeeds 假数据泄露', () => {
  const store = new EntityStore('light');
  store.applyBootstrap({
    generation: 'real-empty',
    head_seq: 1,
    min_seq: 1,
    hub_rev: 'hub-real',
    desk_topics: [],
    topic_desks: [],
    projects_summary: [],
    pending_questions: [],
    active_runs: [],
    timers: [],
  });
  const engine = new MockWorkspaceEngine(store, undefined, { mockOnly: false });
  assert.equal(engine.getTopicTurns('butler').length, 0);
  assert.equal(engine.getButlerTracks().length, 0);
  assert.equal(engine.getButlerQueued().length, 0);
  assert.equal(engine.getWatchers().length, 0);
  assert.equal(engine.getTopicTurns('t_101').length, 0);
  assert.equal(engine.getSessionHealth('global'), null);
  assert.equal(engine.getSessionHealth('butler'), null);
});

test('[对抗 5] 全部 21+ 写命令契约逐项对拍、全传 expect_rev、乐观叠加兼容与解散/排队硬守卫', async () => {
  // 校验 deriveOptimisticPatch 兼容后端规范载荷
  assert.deepEqual(
    deriveOptimisticPatch({ kind: 'topic_desk', target: { topic_id: 't_1' }, payload: { state: 'closed' } }),
    { entity: 'topic_desk', id: 't_1', fields: { in_desk: false, closed: true } },
  );
  assert.deepEqual(
    deriveOptimisticPatch({ kind: 'topic_desk', target: { topic_id: 't_1' }, payload: { state: 'open' } }),
    { entity: 'topic_desk', id: 't_1', fields: { in_desk: true, closed: false } },
  );
  assert.deepEqual(
    deriveOptimisticPatch({ kind: 'topic_custody', target: { topic_id: 't_1' }, payload: { custody: 'delegated' } }),
    { entity: 'topic', id: 't_1', fields: { custody: 'lead' } },
  );
  assert.deepEqual(
    deriveOptimisticPatch({ kind: 'topic_custody', target: { topic_id: 't_1' }, payload: { custody: 'owner_driven' } }),
    { entity: 'topic', id: 't_1', fields: { custody: 'owner' } },
  );
  assert.deepEqual(
    deriveOptimisticPatch({ kind: 'topic_move', target: { topic_id: 't_1' }, payload: { project_key: 'p_1' } }),
    { entity: 'topic', id: 't_1', fields: { project_id: 'p_1' } },
  );

  const store = new EntityStore('light');
  const recorded = [];
  let seq = 100;
  const engine = new MockWorkspaceEngine(
    store,
    {
      async sendOp(req, opId) {
        recorded.push(req);
        seq += 1;
        return {
          op_id: opId || `op-${seq}`,
          ok: true,
          generation: store.getCursorMeta().generation,
          seq,
          result: {
            topic_id: `t_srv_${seq}`,
            project_id: `p_srv_${seq}`,
            text: '服务端提炼结论',
            fallback: false,
            rounds: 2,
          },
        };
      },
    },
    { mockOnly: false },
  );
  engine.loadDemoBootstrap();

  // 触发全套 21+ 规范写命令
  await engine.launchTopic({ title: '测试标题', prompt: '第一句说明', projectId: 'p_1' });
  await engine.togglePin('t_101', false);
  await engine.setTopicRead('t_101', false);
  await engine.setTopicRead('t_101', true);
  await engine.setTopicDesk('t_101', false);
  await engine.setTopicCustody('t_101', 'lead', '请负责人接力');
  await engine.renameTopic('t_101', '改名标题');
  await engine.moveTopicToProject('t_101', 'g_1');
  await engine.stopRunByJobId('butler', '4011', 'job_butler_s1');
  await engine.sendMessage('t_101', '话题消息');
  await engine.sendMessage('butler', '管家消息');
  await engine.sendMessage('project:p_1', '负责人消息');
  await engine.answerQuestion('q_1', 'opt_parallel', '备注');
  await engine.editButlerQueueItem('bq_1', '改词');
  await engine.editButlerQueueItem('bq_1', null);
  await engine.createGroup({ title: '新分组', avatarColor: '#0F766E', avatarIcon: 'folder', topicIds: ['t_106'] });
  await engine.upgradeGroupToProject('g_1', 'tidy_now');
  await engine.downgradeProjectToGroup('p_1');
  await engine.dissolveGroup('g_1');
  await engine.renameProject('p_1', '新专项名');
  await engine.sendBranchMessage('t_101', '共创消息');
  await engine.distillBranch('t_101');
  await engine.mergeBranch('t_101', '共创结论', 'next_turn');
  assert.equal(engine.getBranchForOrigin('t_101')?.state, 'merged');
  const seqBeforeDiscard = store.getCursorMeta().seq;
  await engine.discardBranch('t_101', '不采纳原因');
  assert.equal(engine.getBranchForOrigin('t_101')?.state, 'discarded');
  assert.equal(store.getCursorMeta().seq, seqBeforeDiscard, '在线确认舍弃绝不推进 EntityStore 游标 seq');
  // 校验失败时绝不误锁 discarded
  const failStore = new EntityStore('light');
  const failEngine = new MockWorkspaceEngine(
    failStore,
    {
      async sendOp() {
        throw new Error('503 服务暂不可用');
      },
    },
    { mockOnly: false },
  );
  failEngine.openOrCreateBranch('t_102');
  await assert.rejects(() => failEngine.discardBranch('t_102', '原因'), /503/);
  assert.equal(failEngine.getBranchForOrigin('t_102')?.state, 'exploring');
  await engine.cancelWatcher('tm_bg_1', 'bg');
  await engine.cancelWatcher('tm_rev_1', 'revisit');
  await engine.revertFailover('butler');
  await engine.restoreFollowGlobalConfig('project:p_1');
  await engine.recoverTurn('t_106', '2092', 'retry');

  // 1) 全部 kind 属于 39 个规范写命令
  assert.deepEqual(recorded.filter((r) => !VALID_OPS.has(r.kind)), []);

  // 2) 非创建类写命令 100% 透传 expect_rev
  const nonCreate = recorded.filter(
    (r) => r.kind !== 'launch' && !(r.kind === 'group_op' && r.payload.action === 'group_create'),
  );
  const missingExpectRev = nonCreate.filter((r) => r.expect_rev === undefined);
  assert.equal(missingExpectRev.length, 0, `缺失 expect_rev：${JSON.stringify(missingExpectRev)}`);

  // 3) 关键 16 项契约字段精准对拍
  const byIndex = (i) => recorded[i];
  // launch
  assert.equal(byIndex(0).kind, 'launch');
  assert.ok(typeof byIndex(0).payload.text === 'string' && byIndex(0).payload.model && byIndex(0).payload.effort);
  assert.equal(byIndex(0).payload.project_key, 'p_1');
  assert.equal(byIndex(0).target.project_id, undefined);
  // topic_desk
  assert.deepEqual(byIndex(4).payload, { state: 'closed' });
  // topic_custody
  assert.deepEqual(byIndex(5).payload, { custody: 'delegated', note: '请负责人接力' });
  // topic_move
  assert.deepEqual(byIndex(7).target, { topic_id: 't_101' });
  assert.deepEqual(byIndex(7).payload, { project_key: 'g_1' });
  // stop
  assert.deepEqual(byIndex(8).payload, { target_job_id: '4011' });
  // say (butler / project)
  assert.equal(byIndex(10).payload.target_room, 'butler');
  assert.equal(byIndex(10).target.topic_id, undefined);
  assert.equal(byIndex(11).target.project_id, 'p_1');
  assert.equal(byIndex(11).payload.target_room, 'lead:p_1');
  // answer
  assert.equal(byIndex(12).payload.token, 'tok_q1');
  assert.ok(byIndex(12).payload.answers && typeof byIndex(12).payload.answers.q_1 === 'string');
  assert.equal('option_id' in byIndex(12).payload, false);
  // queue_edit & withdraw via stop
  assert.equal(byIndex(13).kind, 'queue_edit');
  assert.deepEqual(byIndex(13).payload, { job_id: '4012', text: '改词' });
  assert.equal(byIndex(14).kind, 'stop');
  assert.deepEqual(byIndex(14).payload, { job_id: '4012' });
  // group_create & group_upgrade
  assert.deepEqual(byIndex(15).payload, { action: 'group_create', name: '新分组', topic_keys: ['t_106'] });
  assert.deepEqual(byIndex(16).payload, { action: 'group_upgrade', wake: true });
  assert.equal('mode' in byIndex(16).payload, false);
  // renameProject
  assert.deepEqual(byIndex(19).payload, { action: 'project_rename', title: '新专项名' });
  // branch say/distill/merge/discard
  assert.equal(byIndex(20).kind, 'say');
  assert.equal('delivery_mode' in byIndex(20).payload, false);
  assert.deepEqual(byIndex(21).payload, {});
  assert.equal(byIndex(22).target.topic_id, 'branch_t101_1', 'branch_merge 目标必须是共创分支 ID');
  assert.deepEqual(byIndex(22).payload, { text: '共创结论', mode: 'next_turn' });
  assert.deepEqual(byIndex(23).payload, { reason: '不采纳原因' });
  // bg_stop & revisit_cancel
  assert.deepEqual(byIndex(24).target, { topic_id: 't_101' });
  assert.deepEqual(byIndex(24).payload, { bg_id: 'bg-01a2b3c4' });
  assert.deepEqual(byIndex(25).target, { topic_id: 't_102' });
  assert.ok(typeof byIndex(25).payload.set_at === 'number' && byIndex(25).payload.set_at > 0);
  // switch
  assert.equal(byIndex(26).payload.model, 'claude:claude-opus-4-6');
  assert.equal(byIndex(26).payload.effort, 'high');
  assert.deepEqual(byIndex(27).target, { project_id: 'p_1' });
  assert.deepEqual(byIndex(27).payload, { follow: true });
  // recover
  assert.equal(byIndex(28).kind, 'recover');
  assert.deepEqual(byIndex(28).payload, { job_id: '2092', action: 'retry' });

  // 4) 解散带负责人的专项硬拦截 & 排队缺项显式报错
  await assert.rejects(() => engine.dissolveGroup('p_1'), /带负责人的专项不能直接解散/);
  await assert.rejects(() => engine.editButlerQueueItem('nonexistent_q', '新内容'), /已被消费或撤回/);
});

test('MockWorkspaceEngine mockOnly 完整业务闭环：定向停止写 30 分钟窗、分组 50 上限三路径单入口与降级清孤儿问题', async () => {
  let fakeNow = 1_700_001_000;
  const store = new EntityStore('light');
  const engine = new MockWorkspaceEngine(store, undefined, {
    mockOnly: true,
    nowSec: () => fakeNow,
  });
  engine.loadDemoBootstrap();

  // 1) 定向停 4011 保 4010，并写入 30 分钟可续窗口
  await engine.stopRunByJobId('butler', '4011', 'job_butler_s1');
  const tracks = engine.getButlerTracks();
  const stoppedTrack = tracks.find((t) => t.jobId === '4011');
  assert.equal(stoppedTrack?.status, 'stopped');
  assert.equal(stoppedTrack?.resumableUntil, fakeNow + BUTLER_TRACK_RESUMABLE_SEC);
  assert.equal(tracks.find((t) => t.jobId === '4010')?.status, 'running');

  // 2) 排队改词、撤回后再次编辑显式报错
  await engine.editButlerQueueItem('bq_1', '改词后的排队消息');
  assert.equal(engine.getButlerQueued()[0]?.text, '改词后的排队消息');
  await engine.editButlerQueueItem('bq_1', null);
  assert.equal(engine.getButlerQueued().length, 0);
  await assert.rejects(() => engine.editButlerQueueItem('bq_1', '已撤回再改'), /已被消费或撤回/);

  // 3) 共创提炼并回消费
  const distilled = await engine.distillBranch('t_101');
  assert.ok(distilled.text.length > 0);
  const beforeNotes = engine.getTopicExtra('t_101').pendingBranchNotes.length;
  await engine.mergeBranch('t_101', '保留横向滚动加右缘渐隐方案', 'next_turn');
  assert.equal(engine.getTopicExtra('t_101').pendingBranchNotes.length, beforeNotes + 1);
  await engine.sendMessage('t_101', '按这份共创结论开始执行');
  assert.equal(engine.getTopicExtra('t_101').pendingBranchNotes.length, 0);

  // 4) 分组 50/50 满额拦截（覆盖开启负责人、直接创建专项、恢复已收起专项三路径）
  const gid = await engine.createGroup({
    title: '测试分组',
    avatarColor: '#0F766E',
    avatarIcon: 'folder',
    topicIds: ['t_106'],
  });
  store.applyDelta({
    t: 'delta',
    generation: store.getCursorMeta().generation,
    seq: store.getSeq() + 1,
    entity: 'project',
    id: 'p_archived_test',
    op: 'upsert',
    rev: 1,
    patch: {
      id: 'p_archived_test',
      title: '已收起专项',
      mode: 'project',
      status: 'archived',
      tone: 'done',
      pending_count: 0,
      running_count: 0,
      updated_at: fakeNow - 86_400,
    },
  });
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
  await assert.rejects(() => engine.createProject({ title: '满额新建专项' }), /活跃专项已达上限/);
  await assert.rejects(() => engine.restoreProject('p_archived_test'), /活跃专项已达上限/);

  // 降级专项同步清理孤儿 open 问题卡并转回我在手；解散手动分组保留话题并设在手
  await engine.downgradeProjectToGroup('p_1');
  assert.equal(store.getEntity('project', 'p_1')?.mode, 'group');
  assert.equal(store.getEntity('topic', 't_102')?.custody, 'owner');
  assert.equal(store.getPendingQuestionIds().includes('q_1'), false, '降为分组同步清理孤儿待决问题');

  await engine.dissolveGroup(gid);
  assert.equal(store.getEntity('project', gid), undefined);
  assert.equal(store.getEntity('topic', 't_106')?.project_id, null);
  assert.equal(store.getEntity('topic_desk', 't_106')?.in_desk, true);
});

test('强化静态门禁：readyToLookup 收口、零随机圆点、零旧耦合、全套 glossary 禁词与安全护栏', () => {
  const routesSrc = readFileSync(join(V2_ROOT, 'src', 'routes.tsx'), 'utf8');
  assert.match(
    routesSrc,
    /const\s+readyToLookup\s*=\s*conn\.bootstrapped\s*\|\|\s*conn\.connState\s*===\s*'offline'\s*\|\|\s*conn\.connState\s*===\s*'halted'/u,
  );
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
    '单路',
    '多路',
    '一路',
    '支线',
    '尚未同步',
    '未同步',
    '梳理',
    '亲管',
    '我来亲管',
    '升级为专项',
    '等你回答',
    '唤醒轮',
    '执行线',
    '历史归档',
    '历史目录',
    '数据契约',
    '验收标准',
    '账本',
    '台账',
  ];

  const featureFiles = [
    ...walkFiles(join(V2_ROOT, 'src', 'features')),
    join(V2_ROOT, 'src', 'routes.tsx'),
  ];
  for (const file of featureFiles) {
    const content = readFileSync(file, 'utf8');
    assert.doesNotMatch(content, /@lark-apaas|@client\//u, `${file} 不得耦合旧前端或妙搭`);
    assert.doesNotMatch(content, /--(?:ui|cv|z)-[a-z0-9-]+/u, `${file} 不得引用旧样式变量`);
    assert.doesNotMatch(content, /dangerouslySetInnerHTML|\binnerHTML\b|javascript:/u, `${file} 禁止不安全 HTML/JS 注入`);
    if (file.endsWith('.tsx')) {
      assert.doesNotMatch(content, /className=[^\n]*\bitalic\b/u, `${file} 中文界面不得使用斜体`);
    }
    for (const word of forbiddenCopy) {
      assert.equal(content.includes(word), false, `${file} 出现禁用/生造词：${word}`);
    }
  }
});
