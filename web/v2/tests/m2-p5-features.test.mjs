// Covey 2.0 第一步业务视图、完整直接答题、附录 A6 #5 写操作白名单与静态门禁单测。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import { HubRequestError } from '@v2/net';
import {
  buildAnswerOpRequest,
  buildRetryTurnOpRequest,
  buildSayOpRequest,
  buildStopTurnOpRequest,
  buildWithdrawQueuedOpRequest,
  validateStep1OpRequest,
} from '@v2/shared';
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
  describePageOp,
  describeTurnStatus,
  evaluateBridgeHealth,
  extractNumericJobIdFromTurn,
  isTurnStepsLikelyPurged,
} from '../src/features/runtime/onlineDetail.ts';
import { WorkspaceEngine } from '../src/features/runtime/mockWorkspace.ts';
import { countTopicTones, filterTasksList } from '../src/features/cockpit/cockpitLogic.ts';
import {
  buildQuestionSubmitParams,
  canSubmitQuestionForm,
  clearQuestionDraft,
  describeClosedBy,
  displayOptionLabel,
  formatDraftForCopy,
  isOptionRecommended,
  loadQuestionDraft,
  normalizeSubQuestions,
  resolveSubQuestionKey,
  saveQuestionDraft,
  setTypedChoice,
  toggleOptionChoice,
  toggleSkipSubQuestion,
  toggleWriteOwnChoice,
} from '../src/features/cockpit/questionCardLogic.ts';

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

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v));
    },
    removeItem: (k) => {
      map.delete(k);
    },
  };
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

  const t0 = performance.now();
  const stress = '```' + 'a'.repeat(50_000) + ' ' + '`'.repeat(10_000) + ' T101';
  const stressSegs = splitTopicRefs(stress);
  const elapsed = performance.now() - t0;
  assert.ok(elapsed < 100, `ReDoS 压力耗时过长：${elapsed}ms`);
  assert.ok(stressSegs.length > 0);

  assert.deepEqual(
    extractTopicNumbers('参见 https://example.com/a，见T123 与 ` ``` ` 后的 T124'),
    [123, 124],
  );
  assert.deepEqual(extractTopicNumbers('````md\n```ts\nT125\n```\n````\nT126'), [126]);
  assert.deepEqual(extractTopicNumbers('```md\n行内出现 ``` 不应提前闭合\nT999\n```\nT1000'), [1000]);

  const srcRes = resolveFiveLevelQuestionSources({
    explicitSources: [{ number: 101, topicId: 't_101', title: '主来源', custody: 'owner' }],
    approvalTopics: [{ number: 102 }, { number: 101 }],
    handoffSource: { number: 103 },
    inboxReceiptTopics: [{ number: 104 }, { number: 105 }],
    fallbackTexts: ['正文涉及 T106、T107、T108'],
  });
  assert.equal(srcRes.items.length, 6);
  assert.equal(srcRes.omitted, 2);
});

test('附录 A4 轮次状态映射、未知态原样展示、空 live_state 不误报静默、主进程健康度与 page_op 投影', () => {
  const now = 1_700_000_500;

  // live_state 为 null 时，即使 started_at 已过 10 分钟，也绝不误报 3 分钟静默提醒
  const noLive = computeLiveSilence(null, now - 600, now);
  assert.equal(noLive.isQuietWarn, false);
  assert.equal(noLive.quietHint, null);

  // 有 live_state 且静默超阈值时准确提醒
  const withLive = computeLiveSilence(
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
  assert.equal(withLive.isQuietWarn, true);
  assert.equal(withLive.autoStopRemainingSec, 405);
  assert.match(withLive.quietHint ?? '', /已静默 3 分钟/);

  // 章节聚合：同一章节内出现 failed 步骤后，后续 done/running 不得覆写失败态
  const chapters = groupStepsIntoChapters([
    { job_key: 'j1', step_seq: 1, kind: 'stage', status: 'done', payload: { title: '核验阶段' } },
    { job_key: 'j1', step_seq: 2, kind: 'tool', status: 'failed', payload: { name: '执行报错' } },
    { job_key: 'j1', step_seq: 3, kind: 'tool', status: 'done', payload: { name: '收尾清理' } },
  ]);
  assert.equal(chapters[0].status, 'failed');
  assert.equal(formatDurationSeconds(195), '3 分 15 秒');
  assert.ok(getLiveStageMeta('tool_running').label.length > 0);
  const split = splitRecentChapters(
    Array.from({ length: 5 }, (_, idx) => ({
      id: `c${idx}`,
      title: `章节 ${idx + 1}`,
      status: 'done',
      steps: [],
    })),
  );
  assert.equal(split.earlier.length, 2);
  assert.equal(split.recent.length, 3);

  // describeTurnStatus：完整对齐附录 A4，未知状态原样展示且绝不归为 done
  const mkTurn = (patch) => ({
    id: '201',
    job_key: 'jk_201',
    topic_id: 't_1',
    track: 0,
    status: 'done',
    started_at: now - 10,
    rev: 1,
    ...patch,
  });
  assert.equal(describeTurnStatus(mkTurn({ status: 'running' })).category, 'running');
  assert.equal(describeTurnStatus(mkTurn({ status: 'waiting_workspace' })).category, 'queued');
  assert.equal(describeTurnStatus(mkTurn({ status: 'waiting_workspace' })).label, '排队');
  assert.equal(describeTurnStatus(mkTurn({ status: 'queued' })).category, 'queued');
  assert.equal(describeTurnStatus(mkTurn({ status: 'cancel_requested' })).label, '正在停');
  assert.equal(describeTurnStatus(mkTurn({ status: 'done' })).category, 'terminal');
  assert.equal(describeTurnStatus(mkTurn({ status: 'done' })).label, '做完');
  assert.equal(describeTurnStatus(mkTurn({ status: 'failed' })).category, 'terminal');
  assert.equal(describeTurnStatus(mkTurn({ status: 'failed' })).canRetry, true);
  assert.equal(describeTurnStatus(mkTurn({ status: 'interrupted' })).canRetry, true);
  assert.equal(describeTurnStatus(mkTurn({ status: 'cancelled' })).category, 'terminal');
  assert.equal(describeTurnStatus(mkTurn({ status: 'cancelled' })).label, '已停');
  assert.equal(describeTurnStatus(mkTurn({ status: 'cancelled', merged_into_job_id: 200 })).category, 'supplement');
  assert.equal(describeTurnStatus(mkTurn({ status: 'cancelled', never_started: true })).category, 'withdrawn');

  const unknownStatus = describeTurnStatus(mkTurn({ status: 'paused_by_policy' }));
  assert.equal(unknownStatus.category, 'unknown');
  assert.equal(unknownStatus.label, 'paused_by_policy');
  assert.notEqual(unknownStatus.tone, 'ok');

  assert.equal(extractNumericJobIdFromTurn(mkTurn({ id: '908', job_key: 'job_x' })), '908');
  assert.equal(extractNumericJobIdFromTurn(mkTurn({ id: 'turn_abc', job_key: 'job_x' })), '');
  assert.equal(isTurnStepsLikelyPurged(mkTurn({ finished_at: now - 25 * 3600 }), now), true);
  assert.equal(isTurnStepsLikelyPurged(mkTurn({ finished_at: now - 3600 }), now), false);

  // 主进程健康度：online 且 <=30s 正常、心跳超 30s 或离线报 offline、超 10m 报 stale、reconcile_degraded 报 degraded
  assert.equal(evaluateBridgeHealth({ online: true, at: now }, now).level, 'ok');
  assert.equal(evaluateBridgeHealth({ online: true, at: now - 15 }, now).level, 'ok');
  assert.equal(evaluateBridgeHealth({ online: true, at: now - 45 }, now).level, 'offline');
  assert.equal(evaluateBridgeHealth({ online: false, at: now - 45 }, now).level, 'offline');
  assert.equal(evaluateBridgeHealth({ online: false, at: now - 650 }, now).level, 'stale');
  assert.equal(
    evaluateBridgeHealth({ online: true, at: now, reconcile_degraded: true }, now).level,
    'degraded',
  );

  // page_op 回执投影：failed/expired 支持换新 op_id 重发，uncertain 不提供重发按钮
  const mkOp = (state) => ({
    id: 'op_1',
    op_id: 'op_1',
    topic_id: 't_1',
    kind: 'answer',
    state,
    created_at: now - 5,
    updated_at: now,
    rev: 1,
  });
  assert.equal(describePageOp(mkOp('accepted'), false).stateLabel, '已收下');
  assert.equal(describePageOp(mkOp('accepted'), true).detail?.includes('离线'), true);
  // 主进程离线时停在跑的任务不用等它，撤回排队的消息仍要等
  const stopRunning = { ...mkOp('accepted'), kind: 'stop', payload: { target_job_id: '401' } };
  const withdrawQueued = { ...mkOp('accepted'), kind: 'stop', payload: { job_id: '402' } };
  assert.equal(describePageOp(stopRunning, true).detail, '在跑的任务会直接停下，主进程恢复后收尾');
  assert.equal(describePageOp(withdrawQueued, true).detail, '主进程离线，恢复后立即办理');
  assert.equal(describePageOp(mkOp('running'), false).stateLabel, '在办');
  assert.equal(describePageOp(mkOp('done'), false).stateLabel, '已办完');
  assert.equal(describePageOp(mkOp('failed'), false).canRetryNewOpId, true);
  assert.equal(describePageOp(mkOp('expired'), false).canRetryNewOpId, true);
  assert.equal(describePageOp(mkOp('uncertain'), false).canRetryNewOpId, false);
});

test('附录 A6 #5 四类写操作允许键白名单与 answer 6 种互斥规则严格拦截', () => {
  // 合法构造：say / stop(target_job_id) / stop(job_id) / recover(retry)
  const sayReq = buildSayOpRequest({ topicId: 't_1', text: '继续执行', delivery: 'steer' });
  assert.equal(validateStep1OpRequest(sayReq), null);
  assert.equal('expect_rev' in sayReq, false);

  const stopRun = buildStopTurnOpRequest({ topicId: 't_1', targetJobId: '401' });
  assert.equal(validateStep1OpRequest(stopRun), null);
  assert.deepEqual(stopRun.payload, { target_job_id: '401' });

  const withdraw = buildWithdrawQueuedOpRequest({ topicId: 't_1', jobId: '402' });
  assert.equal(validateStep1OpRequest(withdraw), null);
  assert.deepEqual(withdraw.payload, { job_id: '402' });

  const retry = buildRetryTurnOpRequest({ topicId: 't_1', jobId: '403' });
  assert.equal(validateStep1OpRequest(retry), null);
  assert.deepEqual(retry.payload, { job_id: '403', action: 'retry' });

  // 合法 answer 6 种模式
  const validAnswers = [
    buildAnswerOpRequest({
      mode: 'normal',
      topicId: 't_1',
      token: 'tok_abc_1',
      answers: { q1: '方案 A', q2: ['项 1', '项 2'], q3: { skip: true } },
      note: '按此执行',
      fromProjectInline: true,
    }),
    buildAnswerOpRequest({ mode: 'skip', topicId: 't_1', token: 'tok_abc_1', note: '先按旧方案继续' }),
    buildAnswerOpRequest({ mode: 'delegate', topicId: 't_1', token: 'tok_abc_1', note: '按稳妥选' }),
    buildAnswerOpRequest({ mode: 'aside', topicId: 't_1', token: 'tok_abc_1' }),
    buildAnswerOpRequest({ mode: 'restore', topicId: 't_1', token: 'tok_abc_1' }),
    buildAnswerOpRequest({ mode: 'hold_auto', topicId: 't_1', token: 'tok_abc_1' }),
    buildAnswerOpRequest({ mode: 'stop_auto', topicId: 't_1', token: 'tok_abc_1' }),
    buildAnswerOpRequest({ mode: 'override_auto', topicId: 't_1', token: 'tok_abc_1' }),
  ];
  for (const req of validAnswers) {
    assert.equal(validateStep1OpRequest(req), null, `合法 answer 应通过校验：${JSON.stringify(req)}`);
  }

  // 非法用例逐项拦截
  assert.match(
    validateStep1OpRequest({ ...sayReq, expect_rev: 1 }) ?? '',
    /expect_rev/,
  );
  assert.match(
    validateStep1OpRequest({ kind: 'launch', target: { topic_id: 't_1' }, payload: { text: 'x' } }) ?? '',
    /不支持/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'say',
      target: { topic_id: 't_1' },
      payload: { text: 'hi', target_room: 'butler' },
    }) ?? '',
    /不允许包含字段/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'say',
      target: { topic_id: 't_1' },
      payload: { text: 'hi', files: ['a.png'] },
    }) ?? '',
    /附件/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'stop',
      target: { topic_id: 't_1' },
      payload: { target_job_id: '1', job_id: '2' },
    }) ?? '',
    /二选一/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'recover',
      target: { topic_id: 't_1' },
      payload: { job_id: '1', action: 'resume' },
    }) ?? '',
    /retry/,
  );
  // answer 互斥组合与附件拦截
  assert.match(
    validateStep1OpRequest({
      kind: 'answer',
      target: { topic_id: 't_1' },
      payload: { token: 'tok_abc_1', skip: true, delegate: true, note: '冲突' },
    }) ?? '',
    /互斥/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'answer',
      target: { topic_id: 't_1' },
      payload: { token: 'tok_abc_1', aside: true, note: '多余备注' },
    }) ?? '',
    /不允许包含字段/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'answer',
      target: { topic_id: 't_1' },
      payload: { token: 'tok_abc_1', hold_auto: true, answers: { q1: 'a' } },
    }) ?? '',
    /不允许包含字段/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'answer',
      target: { topic_id: 't_1' },
      payload: { token: 'tok_abc_1', skip: true, answers: {}, note: '   ' },
    }) ?? '',
    /非空补充说明/,
  );
  assert.match(
    validateStep1OpRequest({
      kind: 'answer',
      target: { topic_id: 't_1' },
      payload: { token: 'tok_abc_1', answers: { q1: 'a' }, reuse_images: ['img_1'] },
    }) ?? '',
    /附件/,
  );
});

test('完整直接答题纯逻辑：不预选第一项、5 题多题一卡、单选/多选/自由/自写/不回答/仅补充、草稿持久化与别处答掉复制', () => {
  const multiQuestion = {
    id: 'q_multi',
    token: 'tok_multi_01',
    topic_id: 't_1',
    project_id: 'p_1',
    title: '发布前多项确认',
    status: 'open',
    created_at: 1_700_000_000,
    rev: 1,
    questions: [
      {
        id: 'q_single',
        question: '选哪一套布局？',
        options: [
          { id: 'o1', label: '方案 A（推荐）' },
          { id: 'o2', label: '方案 B' },
        ],
      },
      {
        id: 'q_multi_pick',
        question: '需要开启哪些检查？',
        multiple: true,
        options: [
          { id: 'm1', label: '类型检查' },
          { id: 'm2', label: '无头截图' },
          { id: 'm3', label: '隔离构建' },
        ],
      },
      {
        id: 'q_free',
        question: '发布窗口时间？',
        options: [],
      },
      {
        id: 'q_other',
        question: '回退策略？',
        options: [{ id: 'r1', label: '自动回退' }],
      },
      {
        id: 'q_skip_one',
        question: '附加说明？',
        options: [{ id: 's1', label: '补充日志' }],
      },
    ],
  };

  const subQs = normalizeSubQuestions(multiQuestion);
  assert.equal(subQs.length, 5);
  assert.equal(isOptionRecommended(subQs[0].options[0]), true);
  assert.equal(displayOptionLabel(subQs[0].options[0].label), '方案 A');

  // 1) 取消默认预选：空表单绝不可提交
  let choices = {};
  assert.equal(canSubmitQuestionForm(subQs, choices, ''), false);

  // 2) 只写补充说明不答题 -> 允许提交且生成 skip: true 模式
  assert.equal(canSubmitQuestionForm(subQs, choices, '全部按默认稳妥方案走'), true);
  const noteOnlyParams = buildQuestionSubmitParams(multiQuestion, choices, '全部按默认稳妥方案走');
  assert.equal(noteOnlyParams.mode, 'skip');
  assert.equal(validateStep1OpRequest(buildAnswerOpRequest(noteOnlyParams)), null);

  // 3) 逐题作答：单选、多选、自由输入、都不合适自己写、不回答此题
  choices = toggleOptionChoice(choices, subQs[0], resolveSubQuestionKey(subQs[0], 0), '方案 A（推荐）');
  choices = toggleOptionChoice(choices, subQs[1], resolveSubQuestionKey(subQs[1], 1), '类型检查');
  choices = toggleOptionChoice(choices, subQs[1], resolveSubQuestionKey(subQs[1], 1), '隔离构建');
  choices = setTypedChoice(choices, subQs[2], resolveSubQuestionKey(subQs[2], 2), '今晚 22:00');
  choices = toggleWriteOwnChoice(choices, resolveSubQuestionKey(subQs[3], 3));
  choices = setTypedChoice(choices, subQs[3], resolveSubQuestionKey(subQs[3], 3), '先停发布并保留日志');
  choices = toggleSkipSubQuestion(choices, resolveSubQuestionKey(subQs[4], 4));

  assert.equal(canSubmitQuestionForm(subQs, choices, ''), true);
  const fullParams = buildQuestionSubmitParams(multiQuestion, choices, '测完发报告', {
    fromProjectInline: true,
  });
  assert.equal(fullParams.mode, 'normal');
  const fullReq = buildAnswerOpRequest(fullParams);
  assert.equal(validateStep1OpRequest(fullReq), null);
  assert.deepEqual(fullReq.payload, {
    token: 'tok_multi_01',
    answers: {
      q_single: '方案 A（推荐）',
      q_multi_pick: ['类型检查', '隔离构建'],
      q_free: '今晚 22:00',
      q_other: '先停发布并保留日志',
      q_skip_one: { skip: true },
    },
    note: '测完发报告',
    from_project_inline: true,
  });

  // 4) 本地草稿保存、重载恢复、清除与别处答掉后格式化复制
  const storage = makeMemoryStorage();
  saveQuestionDraft({ token: 'tok_multi_01', choices, note: '草稿备注', updatedAt: 100 }, storage);
  const restored = loadQuestionDraft('tok_multi_01', storage);
  assert.equal(restored?.note, '草稿备注');
  assert.deepEqual(restored?.choices.q_multi_pick.picked, ['类型检查', '隔离构建']);

  const copied = formatDraftForCopy(subQs, choices, '草稿备注');
  assert.match(copied, /方案 A（推荐）/);
  assert.match(copied, /类型检查、隔离构建/);
  assert.match(copied, /草稿备注/);

  clearQuestionDraft('tok_multi_01', storage);
  assert.equal(loadQuestionDraft('tok_multi_01', storage), null);

  assert.equal(describeClosedBy('lead', 'answered'), '专项负责人已代答');
  assert.equal(describeClosedBy('night_auto', 'answered'), '托管已自动推进');
  assert.equal(describeClosedBy('superseded', 'expired'), '话题已有新问题，本题已收起');
});

test('任务列表筛选与 WorkspaceEngine 在线契约：202 收件、503 原 op_id 重试、failed 新 op_id 重发与同代重拉清缓存', async () => {
  const store = new EntityStore('light');
  const now = 1_700_000_000;
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-w1',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [
      {
        id: 't_1',
        number: 101,
        title: '接入包 5 新页面',
        tone: 'idle',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 1,
      },
      {
        id: 't_2',
        number: 102,
        title: '修复推送卡死',
        tone: 'idle',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now - 5,
        rev: 1,
      },
    ],
    active_runs: [
      {
        id: '501',
        job_key: 'jk_501',
        topic_id: 't_2',
        track: 0,
        status: 'running',
        started_at: now - 3,
        rev: 1,
      },
    ],
    pending_questions: [
      {
        id: 'q_1',
        token: 'tok_q_1',
        topic_id: 't_1',
        project_id: null,
        title: '选择发布策略',
        status: 'open',
        created_at: now - 2,
        rev: 1,
      },
    ],
  });
  store.flush();

  const topics = store
    .getAllTopicIds()
    .map((id) => store.getEntity('topic', id))
    .filter(Boolean);
  const counts = countTopicTones(topics, (t) => store.getTopicTone(t.id));
  assert.equal(counts.waiting, 1);
  assert.equal(counts.running, 1);
  assert.deepEqual(
    filterTasksList(topics, (t) => store.getTopicTone(t.id), { query: 'T101', status: 'waiting' }).map(
      (t) => t.id,
    ),
    ['t_1'],
  );

  // 构造在线 hubClient 桩
  const sent = [];
  let failNext503 = false;
  let stepFetches = 0;
  const hubClient = {
    async sendOp(req, opId) {
      sent.push({ req, opId });
      if (failNext503) {
        failNext503 = false;
        throw new HubRequestError(503, { code: 'hub_unavailable', message: '直连服务暂不可用' });
      }
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-w1',
        seq: 11,
        result: {
          op: {
            id: opId,
            op_id: opId,
            topic_id: req.target.topic_id,
            kind: req.kind,
            state: 'accepted',
            payload: req.payload,
            created_at: now,
            updated_at: now,
            rev: 1,
          },
        },
      };
    },
    async getTurnSteps(jobKey) {
      stepFetches += 1;
      return {
        items: [{ job_key: jobKey, step_seq: stepFetches, kind: 'tool', status: 'done', payload: {} }],
        has_more: false,
      };
    },
  };

  const engine = new WorkspaceEngine(store, hubClient);

  // 1) 503 未收下 -> 进入 inflight failed，按原 op_id 幂等重试
  failNext503 = true;
  await assert.rejects(() => engine.sendMessage('t_1', '请先跑单测', { delivery: 'steer' }), /暂不可用/);
  const failedOp = store.getInflightOps().find((o) => o.status === 'failed');
  assert.ok(failedOp, '503 后必须保留 failed 操作以便按原 op_id 重试');
  const originalOpId = failedOp.opId;
  await engine.retryFailedOp(originalOpId);
  assert.equal(sent[0].opId, originalOpId);
  assert.equal(sent[1].opId, originalOpId, '503 重试必须严格复用原 op_id');
  assert.equal('expect_rev' in sent[0].req, false, '第一步发话绝不传 expect_rev');
  assert.equal(store.getEntity('page_op', originalOpId)?.state, 'accepted');

  // 2) 服务端 page_op 变为 failed -> retryServerPageOp 必须生成新 op_id 重发
  store.upsertPageOp({
    id: originalOpId,
    op_id: originalOpId,
    topic_id: 't_1',
    kind: 'say',
    state: 'failed',
    payload: { text: '请先跑单测', delivery: 'steer' },
    created_at: now,
    updated_at: now + 5,
    rev: 2,
  });
  await engine.retryServerPageOp(store.getEntity('page_op', originalOpId));
  const retryCall = sent[sent.length - 1];
  assert.notEqual(retryCall.opId, originalOpId, 'failed/expired 重发必须换新 op_id');
  assert.deepEqual(retryCall.req.payload, { text: '请先跑单测', delivery: 'steer' });

  // 3) uncertain 的 page_op 绝不允许自动重发
  store.upsertPageOp({
    id: 'op_uncertain_1',
    op_id: 'op_uncertain_1',
    topic_id: 't_1',
    kind: 'answer',
    state: 'uncertain',
    payload: { token: 'tok_q_1', delegate: true },
    created_at: now,
    updated_at: now + 6,
    rev: 1,
  });
  await assert.rejects(
    () => engine.retryServerPageOp(store.getEntity('page_op', 'op_uncertain_1')),
    /换新编号重发/,
  );

  // 4) stopRunByJobId 缺纯数字 job_id 时拒绝发请求
  await assert.rejects(() => engine.stopRunByJobId('t_2', 'not-a-number'), /编号/);

  // 5) 提交问题卡后记录 selfSubmittedTokens，供双端收敛区分“自己刚提交”和“别处已答”
  await engine.submitQuestionAnswer({
    mode: 'delegate',
    topicId: 't_1',
    token: 'tok_q_1',
  });
  assert.equal(engine.wasAnsweredBySelf('tok_q_1'), true);
  assert.equal(engine.wasAnsweredBySelf('tok_other'), false);

  // 6) 同代重取 bootstrap 也必须触发步骤缓存清空并允许重新拉取 after_seq=0
  await engine.loadTurnSteps('jk_501');
  assert.equal(stepFetches, 1);
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-w1',
    head_seq: 12,
    min_seq: 1,
    desk_topics: topics,
  });
  store.flush();
  assert.equal(store.getTurnSteps('jk_501').length, 0);
  await engine.loadTurnSteps('jk_501');
  assert.equal(stepFetches, 2);
});

test('强化静态门禁：readyToLookup、零随机圆点、零旧耦合、全套 glossary 禁词、CSS 令牌与安全护栏', () => {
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
    '主话题',
    '主对话',
  ];

  const tokensCss = readFileSync(join(V2_ROOT, 'src', 'styles', 'tokens.css'), 'utf8');
  const definedTokens = new Set(
    Array.from(tokensCss.matchAll(/(--v2-[a-z0-9-]+)\s*:/gu), (m) => m[1]),
  );

  const checkedFiles = [
    ...walkFiles(join(V2_ROOT, 'src', 'features')),
    ...walkFiles(join(V2_ROOT, 'src', 'shell')),
    join(V2_ROOT, 'src', 'App.tsx'),
    join(V2_ROOT, 'src', 'routes.tsx'),
    join(V2_ROOT, 'src', 'routeTable.ts'),
  ];
  for (const file of checkedFiles) {
    const content = readFileSync(file, 'utf8');
    assert.doesNotMatch(content, /@lark-apaas|@client\//u, `${file} 不得耦合旧前端或妙搭`);
    assert.doesNotMatch(content, /--(?:ui|cv|z)-[a-z0-9-]+/u, `${file} 不得引用旧样式变量`);
    assert.doesNotMatch(content, /dangerouslySetInnerHTML|\binnerHTML\b|javascript:/u, `${file} 禁止不安全 HTML/JS 注入`);
    for (const m of content.matchAll(/var\((--v2-[a-z0-9-]+)\)/gu)) {
      assert.equal(
        definedTokens.has(m[1]),
        true,
        `${file} 引用了未在 tokens.css 定义的令牌：${m[1]}`,
      );
    }
    if (file.endsWith('.tsx')) {
      assert.doesNotMatch(content, /className=[^\n]*\bitalic\b/u, `${file} 中文界面不得使用斜体`);
    }
    for (const word of forbiddenCopy) {
      assert.equal(content.includes(word), false, `${file} 出现禁用/生造词：${word}`);
    }
  }
});

test('[回归 M1] 503/断网失败后从问题卡二次提交须复用原 op_id，且 400/409 不进入原号重试', async () => {
  const store = new EntityStore('light');
  const now = 1_700_000_000;
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-m1',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [
      {
        id: 't_1',
        number: 1,
        title: 'M1 幂等回归',
        tone: 'waiting',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 1,
      },
    ],
  });

  const sent = [];
  let nextMode = '503';
  const engine = new WorkspaceEngine(store, {
    async sendOp(req, opId) {
      sent.push({ req, opId });
      if (nextMode === '503') {
        throw new HubRequestError(503, { code: 'hub_unavailable', message: '服务暂不可用' });
      }
      if (nextMode === 'network') {
        throw new TypeError('Failed to fetch');
      }
      if (nextMode === '400') {
        throw new HubRequestError(400, { code: 'bad_request', message: '参数非法' });
      }
      if (nextMode === '409') {
        throw new HubRequestError(409, { code: 'rev_conflict', message: '状态冲突' });
      }
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-m1',
        seq: sent.length + 1,
        result: {
          op: {
            id: opId,
            op_id: opId,
            topic_id: req.target.topic_id,
            kind: req.kind,
            state: 'accepted',
            payload: req.payload,
            created_at: now,
            updated_at: now,
            rev: 1,
          },
        },
      };
    },
  });

  const params = {
    mode: 'normal',
    topicId: 't_1',
    token: 'tok_m1_503',
    answers: { q1: '方案 A' },
  };

  // 1) 首次 503，二次直接从问题卡主按钮走 submitQuestionAnswer -> 必须复用同一个 op_id
  nextMode = '503';
  await assert.rejects(() => engine.submitQuestionAnswer(params), /暂不可用/);
  assert.equal(store.getInflightOps().filter((o) => o.status === 'failed').length, 1);

  nextMode = 'ok';
  await engine.submitQuestionAnswer(params);
  assert.equal(sent.length, 2);
  assert.equal(sent[1].opId, sent[0].opId, '503 后从问题卡二次提交必须复用首次 op_id');

  // 2) 断网 TypeError 后二次提交同样复用原 op_id
  const netParams = {
    mode: 'normal',
    topicId: 't_1',
    token: 'tok_m1_net',
    answers: { q1: '方案 B' },
  };
  nextMode = 'network';
  await assert.rejects(() => engine.submitQuestionAnswer(netParams), /Failed to fetch/);
  nextMode = 'ok';
  await engine.submitQuestionAnswer(netParams);
  assert.equal(sent[3].opId, sent[2].opId, '断网后从问题卡二次提交必须复用首次 op_id');

  // 3) 400 / 409 客户端拒绝不得滞留 inflight 原号重试队列，且后续重新提交使用新 op_id
  const badParams = {
    mode: 'normal',
    topicId: 't_1',
    token: 'tok_m1_4xx',
    answers: { q1: '方案 C' },
  };
  nextMode = '400';
  await assert.rejects(() => engine.submitQuestionAnswer(badParams), /参数非法/);
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed').length,
    0,
    '400 拒绝不得进入原号重试队列',
  );

  nextMode = '409';
  await assert.rejects(() => engine.submitQuestionAnswer(badParams), /状态冲突/);
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed').length,
    0,
    '409 冲突不得进入原号重试队列',
  );

  nextMode = 'ok';
  await engine.submitQuestionAnswer(badParams);
  assert.notEqual(sent[sent.length - 1].opId, sent[sent.length - 2].opId, '409 后重新提交须用新 op_id');
});

test('[回归 M2] 503/断网失败不得提前置位 wasAnsweredBySelf，别处抢答保草稿；确认 202 后才置位（含 retryFailedOp）', async () => {
  const store = new EntityStore('light');
  const now = 1_700_000_000;
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-m2',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [
      {
        id: 't_1',
        number: 1,
        title: 'M2 草稿保护回归',
        tone: 'waiting',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 1,
      },
    ],
  });

  let shouldFail = true;
  const engine = new WorkspaceEngine(store, {
    async sendOp(req, opId) {
      if (shouldFail) {
        throw new HubRequestError(503, { code: 'hub_unavailable', message: '服务暂不可用' });
      }
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-m2',
        seq: 2,
        result: {
          op: {
            id: opId,
            op_id: opId,
            topic_id: req.target.topic_id,
            kind: req.kind,
            state: 'accepted',
            payload: req.payload,
            created_at: now,
            updated_at: now,
            rev: 1,
          },
        },
      };
    },
  });

  const storage = makeMemoryStorage();
  saveQuestionDraft(
    {
      token: 'tok_m2_steal',
      choices: { q1: { picked: ['选项 A'], typed: '', skip: false, other: false } },
      note: '待保留的本地草稿',
      updatedAt: now,
    },
    storage,
  );

  // 1) 首次提交遇 503 失败 -> wasAnsweredBySelf 必须为 false，别处抢答时本地草稿不被误清
  shouldFail = true;
  await assert.rejects(
    () =>
      engine.submitQuestionAnswer({
        mode: 'normal',
        topicId: 't_1',
        token: 'tok_m2_steal',
        answers: { q1: '选项 A' },
        note: '待保留的本地草稿',
      }),
    /暂不可用/,
  );
  assert.equal(engine.wasAnsweredBySelf('tok_m2_steal'), false, '503 失败时绝不得提前置位 self 标记');
  assert.equal(loadQuestionDraft('tok_m2_steal', storage)?.note, '待保留的本地草稿');

  // 2) 另一张题卡遇 503 后经顶部条 retryFailedOp 重试成功 -> 收到 202 后正确置位 self 标记
  await assert.rejects(
    () =>
      engine.submitQuestionAnswer({
        mode: 'normal',
        topicId: 't_1',
        token: 'tok_m2_retry',
        answers: { q1: '选项 B' },
      }),
    /暂不可用/,
  );
  assert.equal(engine.wasAnsweredBySelf('tok_m2_retry'), false);
  const failedRec = store.getInflightOps().find((o) => o.payload?.token === 'tok_m2_retry');
  assert.ok(failedRec);

  shouldFail = false;
  await engine.retryFailedOp(failedRec.opId);
  assert.equal(engine.wasAnsweredBySelf('tok_m2_retry'), true, 'retryFailedOp 收到 202 确认后必须置位 self 标记');

  // 3) hold_auto / aside 等非作答指令确认后不得误标 self 已回答，override_auto 重开须清除旧 self 标记
  await engine.submitQuestionAnswer({
    mode: 'hold_auto',
    topicId: 't_1',
    token: 'tok_m2_ctrl',
  });
  await engine.submitQuestionAnswer({
    mode: 'aside',
    topicId: 't_1',
    token: 'tok_m2_ctrl',
  });
  assert.equal(engine.wasAnsweredBySelf('tok_m2_ctrl'), false);

  await engine.submitQuestionAnswer({
    mode: 'override_auto',
    topicId: 't_1',
    token: 'tok_m2_retry',
  });
  assert.equal(engine.wasAnsweredBySelf('tok_m2_retry'), false, '改选重开后必须清除旧 self 标记');
});

test('[回归] 步骤 payload 为 null 时章节归组不抛错且退化为步骤号', () => {
  const chapters = groupStepsIntoChapters([
    { job_key: 'jk_null', step_seq: 1, kind: 'stage', status: 'done', payload: null },
    { job_key: 'jk_null', step_seq: 2, kind: 'tool', status: 'running', payload: null },
  ]);
  assert.equal(chapters.length, 1);
  assert.equal(chapters[0].title, '步骤 #1');
  assert.equal(chapters[0].steps.length, 2);
});
