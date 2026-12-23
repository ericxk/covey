// Covey 2.0 聊天框核心改造单元测试：
// 覆盖 5 档温感滑块裁剪、AccountEntity 实时/降级适配与仅收录本话题观测模型、
// 三态运行栏单停止钮 showStripStop、停并重改收件判定、按话题草稿隔离与 EntityStore accountIds 索引。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import {
  availabilityLabel,
  buildComposerCatalog,
  clampEffortIndex,
  classifyAccountStatus,
  collectObservedModels,
  EFFORT_LEVELS,
  evaluateStopRecallOutcome,
  filterAndGroupModels,
  filterHarnesses,
  formatObservedModelName,
  getEffortSpec,
  hasActiveStopPageOp,
  mergeRecalledText,
  MODEL_BRAND_NAMES,
  normalizeHarnessId,
  resolveComposerActionState,
  resolveComposerPlaceholder,
  resolveLatestObservedModel,
  resolveRunningStripText,
} from '../src/features/topic/composerLogic.ts';
import { clearDraftAfterRetriedOp, TopicDraftStore } from '../src/features/topic/composerDrafts.ts';
import { TopicAttachmentStore } from '../src/features/topic/composerAttachments.ts';

test('5 档温感思考强度定义完备且裁剪严格受限于允许范围', () => {
  assert.equal(EFFORT_LEVELS.length, 5);
  assert.deepEqual(
    EFFORT_LEVELS.map((e) => e.key),
    ['low', 'medium', 'high', 'xhigh', 'max'],
  );
  assert.deepEqual(
    EFFORT_LEVELS.map((e) => e.label),
    ['低', '中', '高', '超高', '极高'],
  );

  assert.equal(clampEffortIndex(4, 3), 2);
  assert.equal(clampEffortIndex(3, 5), 3);
  assert.equal(clampEffortIndex(-2, 5), 0);
  assert.equal(clampEffortIndex(Number.NaN, 4), 0);
  assert.equal(getEffortSpec(3).key, 'xhigh');
  assert.equal(getEffortSpec(99).key, 'max');
});

test('Harness 适配器与观测模型收集：不写死过时模型表，不从模型名猜 Harness，状态朗读全中文', () => {
  // 1) 无账号无模型：诚实降级，不编造默认模型
  const empty = buildComposerCatalog([], []);
  assert.equal(empty.hasLiveAccounts, false);
  assert.equal(empty.availableCount, 0);
  assert.equal(empty.latestObservedModel, null);
  assert.deepEqual(empty.observedModels, []);
  assert.equal(empty.harnesses.length, 3);
  for (const h of empty.harnesses) {
    assert.equal(h.source, 'fallback');
    assert.equal(h.availability, 'fallback');
  }

  // 2) 接入真实 AccountEntity 与多轮真实观测模型（按最近使用去重倒序）
  const accounts = [
    { id: 'a1', harness: 'agy', provider: 'google', label: '主号 48%', status: 'ok', rev: 1 },
    { id: 'a2', harness: 'agy', provider: 'google', label: '副号 100%', status: 'ready', rev: 1 },
    { id: 'a3', harness: 'agy', provider: 'google', label: '备用号 80%', status: 'ok', rev: 1 },
    { id: 'a4', harness: 'claude', provider: 'anthropic', label: '限流冷却中', status: 'rate_limited', rev: 1 },
    { id: 'a5', harness: 'codex', provider: 'openai', label: '登录已过期', status: 'expired', rev: 1 },
    { id: 'a6', harness: 'dsh', provider: 'gateway', label: '密钥就绪', status: 'active', rev: 1 },
  ];
  const turns = [
    { id: '1', job_key: 'jk1', topic_id: 't1', track: 0, status: 'done', started_at: 10, model: 'claude-opus-4-6', rev: 1 },
    { id: '2', job_key: 'jk2', topic_id: 't1', track: 0, status: 'done', started_at: 20, model: '', rev: 1 },
    { id: '3', job_key: 'jk3', topic_id: 't1', track: 0, status: 'running', started_at: 30, model: 'flux/gemini-4-neon-261118', rev: 1 },
    { id: '4', job_key: 'jk4', topic_id: 't1', track: 0, status: 'running', started_at: 40, model: 'claude-opus-4-6', rev: 1 },
  ];

  const live = buildComposerCatalog(accounts, turns);
  assert.equal(live.hasLiveAccounts, true);
  assert.equal(live.availableCount, 2); // agy + dsh
  assert.equal(resolveLatestObservedModel(turns), 'claude-opus-4-6');
  assert.equal(live.latestObservedModel?.id, 'claude-opus-4-6');
  assert.equal(live.latestObservedModel?.name, 'Claude Opus 4.6');
  assert.equal(live.latestObservedModel?.tag, '最近');
  assert.deepEqual(
    live.observedModels.map((m) => m.id),
    ['claude-opus-4-6', 'flux/gemini-4-neon-261118'],
  );
  assert.equal(formatObservedModelName('claude-opus-5-5'), 'Claude Opus 5.5');
  assert.equal(formatObservedModelName('claude-opus-5-10'), 'Claude Opus 5.10');
  assert.equal(formatObservedModelName('claude-opus-4-7[1m]'), 'Claude Opus 4.7');
  assert.equal(formatObservedModelName('flux/gemini-4-neon-261118'), 'Gemini 4 Neon 261118');
  assert.equal(formatObservedModelName('team-plan:86:gemini-4-neon-261118'), 'Gemini 4 Neon 261118');
  assert.equal(formatObservedModelName('glm-4-plus'), 'GLM 4 Plus');
  assert.equal(formatObservedModelName('glm-4-5'), 'GLM 4.5');
  assert.equal(formatObservedModelName('glm-4.5'), 'GLM 4.5');
  assert.equal(formatObservedModelName('deepseek-v3'), 'DeepSeek V3');
  assert.equal(formatObservedModelName('deepseek-r1'), 'DeepSeek R1');
  assert.equal(formatObservedModelName('ali-deepseek-v4.1-flash'), 'DeepSeek V4.1 Flash');
  assert.equal(formatObservedModelName('qwen-2.5-coder'), 'Qwen 2.5 Coder');
  assert.equal(formatObservedModelName('qwen3-coder'), 'Qwen3 Coder');
  assert.equal(formatObservedModelName('minimax-m1'), 'MiniMax M1');
  assert.equal(formatObservedModelName('kimi-k2'), 'Kimi K2');
  assert.equal(formatObservedModelName('o3-mini'), 'o3-mini');
  assert.equal(formatObservedModelName('openai/o3-mini'), 'o3-mini');
  assert.equal(formatObservedModelName('o4-mini'), 'o4-mini');
  assert.equal(formatObservedModelName('o1-pro'), 'o1-pro');
  assert.equal(formatObservedModelName('o3'), 'o3');
  assert.equal(formatObservedModelName('acme/gpt-6-astra'), 'GPT-6 Astra');
  assert.equal(formatObservedModelName('gpt56_sol_reasoning_max'), 'GPT-5.6 Sol');
  assert.equal(formatObservedModelName('gpt-5-4'), 'GPT-5.4');
  assert.equal(formatObservedModelName('系统默认'), '系统默认');

  const agy = live.harnesses.find((h) => h.id === 'agy');
  assert.ok(agy);
  assert.equal(agy.source, 'live');
  assert.equal(agy.availability, 'available');
  assert.match(agy.gatewaySummary, /等 3 个账号/);

  assert.equal(live.harnesses.find((h) => h.id === 'claude')?.availability, 'degraded');
  assert.equal(live.harnesses.find((h) => h.id === 'codex')?.availability, 'offline');
  assert.equal(live.harnesses.find((h) => h.id === 'dsh')?.name, 'DeepSeek Harness');

  assert.equal(normalizeHarnessId('Antigravity'), 'agy');
  assert.equal(normalizeHarnessId('claude-code'), 'claude');
  assert.equal(classifyAccountStatus('healthy'), 'available');
  assert.equal(classifyAccountStatus('paused'), 'degraded');
  assert.equal(classifyAccountStatus('exhausted'), 'offline');
  assert.equal(availabilityLabel('available'), '可用');
  assert.equal(availabilityLabel('degraded'), '受限');
  assert.equal(availabilityLabel('offline'), '离线');
  assert.equal(availabilityLabel('fallback'), '未连实时状态');
});

test('Harness 搜索与本话题观测模型搜索保持分组并准确过滤版本号', () => {
  const turns = [
    { id: '1', job_key: 'jk1', topic_id: 't1', track: 0, status: 'done', started_at: 10, model: 'claude-opus-4-6', rev: 1 },
    { id: '2', job_key: 'jk2', topic_id: 't1', track: 0, status: 'done', started_at: 20, model: 'flux/gemini-4-neon-261118', rev: 1 },
  ];
  const catalog = buildComposerCatalog(
    [
      { id: 'a1', harness: 'agy', provider: 'google', label: '主号 60%', status: 'ok', rev: 1 },
      { id: 'a2', harness: 'claude', provider: 'anthropic', label: '直连就绪', status: 'ok', rev: 1 },
    ],
    turns,
  );
  assert.equal(filterHarnesses(catalog.harnesses, 'google').length, 1);
  assert.equal(filterHarnesses(catalog.harnesses, '主号 60%')[0].id, 'agy');
  assert.equal(filterHarnesses(catalog.harnesses, '不存在的执行器').length, 0);

  const observed = collectObservedModels(turns);
  assert.deepEqual(
    filterAndGroupModels(observed, '').map((g) => g.group),
    ['本话题已运行'],
  );
  const byVersion = filterAndGroupModels(observed, '261118');
  assert.equal(byVersion.length, 1);
  assert.equal(byVersion[0].items[0].id, 'flux/gemini-4-neon-261118');
  assert.equal(filterAndGroupModels(observed, 'no-such-model').length, 0);
});

test('Covey 三态运行栏状态机与单停止钮去重（showStripStop / stripStopDisabled）', () => {
  // 1) 空闲无草稿：仅显示禁用 ↑，不显示任何停止钮
  const idleEmpty = resolveComposerActionState({
    hasRunning: false,
    isStopping: false,
    hasDraft: false,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(idleEmpty.mode, 'idle');
  assert.equal(idleEmpty.showRunStrip, false);
  assert.equal(idleEmpty.showStripStop, false);
  assert.equal(idleEmpty.showStop, false);
  assert.equal(idleEmpty.showSend, true);
  assert.equal(idleEmpty.sendDisabled, true);

  // 2) 运行空草稿：右下角显示 ↺ + 单个 ■，提示条不放重复停止钮（showStripStop === false）
  const runEmpty = resolveComposerActionState({
    hasRunning: true,
    isStopping: false,
    hasDraft: false,
    sending: false,
    canStop: true,
    canStopAndRecall: true,
  });
  assert.equal(runEmpty.mode, 'running_empty');
  assert.equal(runEmpty.showRunStrip, true);
  assert.equal(runEmpty.showStripStop, false);
  assert.equal(runEmpty.stripStopDisabled, true);
  assert.equal(runEmpty.showStop, true);
  assert.equal(runEmpty.stopDisabled, false);
  assert.equal(runEmpty.showStopRecall, true);
  assert.equal(runEmpty.showSend, false);

  // 3) 运行有草稿且 canStop=true：右下角排队+↑，提示条放置单个可用停止钮（showStripStop=true, stripStopDisabled=false）
  const runDraft = resolveComposerActionState({
    hasRunning: true,
    isStopping: false,
    hasDraft: true,
    sending: false,
    canStop: true,
    canStopAndRecall: true,
  });
  assert.equal(runDraft.mode, 'running_draft');
  assert.equal(runDraft.showStripStop, true);
  assert.equal(runDraft.stripStopDisabled, false);
  assert.equal(runDraft.showStop, false);
  assert.equal(runDraft.showQueue, true);
  assert.equal(runDraft.showSend, true);
  assert.equal(runDraft.sendActionKind, 'steer');

  // 4) 运行有草稿但无有效 job_id（canStop=false）：提示条停止钮置灰
  const runDraftNoStop = resolveComposerActionState({
    hasRunning: true,
    isStopping: false,
    hasDraft: true,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(runDraftNoStop.showStripStop, true);
  assert.equal(runDraftNoStop.stripStopDisabled, true);

  // 5) 正在停止中键入草稿：主发送自动走 queue、隐藏冗余排队钮，提示条停止钮置灰
  const stoppingDraft = resolveComposerActionState({
    hasRunning: true,
    isStopping: true,
    hasDraft: true,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(stoppingDraft.mode, 'running_draft');
  assert.equal(stoppingDraft.sendActionKind, 'queue');
  assert.equal(stoppingDraft.showQueue, false);
  assert.equal(stoppingDraft.showStripStop, true);
  assert.equal(stoppingDraft.stripStopDisabled, true);

  // 提示条与输入框统一写 Covey，绝不靠前端猜 Harness
  const placeholder = resolveComposerPlaceholder({
    hasRunning: true,
    isStopping: false,
    openQuestionCount: 0,
  });
  assert.match(placeholder, /Covey 将在本轮看到/);
  assert.equal(
    resolveComposerPlaceholder({ hasRunning: false, isStopping: false, openQuestionCount: 0, compact: true }),
    '输入发给 Covey 的话…',
  );
  assert.equal(
    resolveRunningStripText({ runningJobId: '502', isStopping: false, stageLabel: '读取文件' }),
    'Covey 正在执行 #502 · 读取文件',
  );
  assert.match(
    resolveRunningStripText({ runningJobId: '502', isStopping: true }),
    /正在停止任务 #502/,
  );
});

test('停并重改收件判定：accepted/running 保持等待与 isStopping，done/cancelled 才回填，failed/expired/uncertain 不回填', () => {
  const baseOp = {
    id: 'op_stop_1',
    op_id: 'op_stop_1',
    kind: 'stop',
    topic_id: 'tA',
    payload: { target_job_id: '502' },
    state: 'accepted',
    created_at: 100,
    updated_at: 100,
    rev: 1,
  };
  const runningTurn = {
    id: '502',
    job_id: 502,
    job_key: 'jk_502',
    topic_id: 'tA',
    track: 0,
    status: 'running',
    started_at: 90,
    rev: 1,
  };

  // 1) 刚收到 HTTP 202 accepted：仍在途（hasActiveStopPageOp=true），不回填
  assert.equal(hasActiveStopPageOp([baseOp], '502'), true);
  assert.equal(hasActiveStopPageOp([baseOp], '999'), false);
  assert.equal(
    hasActiveStopPageOp([{ ...baseOp, payload: { job_id: '502' } }], '502'),
    false,
  );
  assert.deepEqual(evaluateStopRecallOutcome(baseOp, runningTurn), { outcome: 'pending' });
  assert.deepEqual(
    evaluateStopRecallOutcome({ ...baseOp, state: 'running' }, runningTurn),
    { outcome: 'pending' },
  );

  // 2) done（轮次仍 running）或轮次变 cancelled：允许回填；done 期间仍视为正在停且发话走排队
  const doneOp = { ...baseOp, state: 'done' };
  const doneRes = evaluateStopRecallOutcome(doneOp, runningTurn);
  assert.equal(doneRes.outcome, 'restore');
  assert.equal(doneRes.notice, '停止已送到，原话已放回输入框');
  assert.equal(hasActiveStopPageOp([doneOp], '502'), true);

  const doneGapState = resolveComposerActionState({
    hasRunning: true,
    isStopping: hasActiveStopPageOp([doneOp], '502'),
    hasDraft: true,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(doneGapState.sendActionKind, 'queue');
  assert.equal(doneGapState.showQueue, false);
  assert.equal(doneGapState.stripStopDisabled, true);

  // 失败/超时/不确定解除正在停，允许重新点停止
  assert.equal(hasActiveStopPageOp([{ ...baseOp, state: 'failed' }], '502'), false);
  assert.equal(hasActiveStopPageOp([{ ...baseOp, state: 'expired' }], '502'), false);
  assert.equal(hasActiveStopPageOp([{ ...baseOp, state: 'uncertain' }], '502'), false);

  const cancelledRes = evaluateStopRecallOutcome(
    undefined,
    { ...runningTurn, status: 'cancelled' },
  );
  assert.equal(cancelledRes.outcome, 'restore');

  // 3) failed / expired / uncertain：绝不回填并给出明确原因
  const failedRes = evaluateStopRecallOutcome(
    { ...baseOp, state: 'failed', message: '进程已退出' },
    runningTurn,
  );
  assert.equal(failedRes.outcome, 'abort');
  assert.equal(failedRes.tone, 'error');
  assert.match(failedRes.notice, /进程已退出/);

  const expiredRes = evaluateStopRecallOutcome({ ...baseOp, state: 'expired' }, runningTurn);
  assert.equal(expiredRes.outcome, 'abort');
  assert.equal(expiredRes.tone, 'warning');
  assert.match(expiredRes.notice, /超时作废/);

  const uncertainRes = evaluateStopRecallOutcome({ ...baseOp, state: 'uncertain' }, runningTurn);
  assert.equal(uncertainRes.outcome, 'abort');
  assert.equal(uncertainRes.tone, 'warning');
  assert.match(uncertainRes.notice, /不确定/);

  // 4) 轮次自行 done 结束：不回填
  const selfDone = evaluateStopRecallOutcome(baseOp, { ...runningTurn, status: 'done' });
  assert.equal(selfDone.outcome, 'abort');
  assert.equal(selfDone.tone, 'info');

  assert.equal(mergeRecalledText('', '原话'), '原话');
  assert.equal(mergeRecalledText('新打的字', '原话'), '原话\n新打的字');
});

test('按话题内存草稿仓：切话题保留草稿、发送途中补打字不被清空、跨话题回填只写原话题', () => {
  const drafts = new TopicDraftStore();
  drafts.set('tA', '甲里没写完的草稿');
  assert.equal(drafts.get('tB'), '');
  assert.equal(drafts.get('tA'), '甲里没写完的草稿');

  // 发送途中又补打了字：快照不一致时不清空
  assert.equal(drafts.clearIfUnchanged('tA', '第一句'), false);
  assert.equal(drafts.get('tA'), '甲里没写完的草稿');

  // 内容未变时准确清空
  assert.equal(drafts.clearIfUnchanged('tA', '甲里没写完的草稿'), true);
  assert.equal(drafts.get('tA'), '');

  // 跨话题回填只写入原话题，不污染当前所在话题
  drafts.set('tB', '乙正在写的字');
  drafts.restoreRecalled('tA', '甲正在跑的原话');
  assert.equal(drafts.get('tA'), '甲正在跑的原话');
  assert.equal(drafts.get('tB'), '乙正在写的字');

  // 失败回执重试成功后按内容匹配清空（忽略首尾空格），已改新内容则保留
  drafts.set('tC', '  重试发送的原话 \n');
  assert.equal(drafts.clearIfMatchesText('tC', '别的句子'), false);
  assert.equal(drafts.get('tC'), '  重试发送的原话 \n');
  assert.equal(drafts.clearIfMatchesText('tC', '重试发送的原话'), true);
  assert.equal(drafts.get('tC'), '');

  // 带 # 引用标签的消息重试成功时同步清草稿与引用；用户改过正文或引用则全部保留
  const atts = new TopicAttachmentStore();
  drafts.set('tD', '请检查报告');
  atts.add('tD', {
    id: 'ref_1',
    kind: 'ref',
    refKind: 'file',
    key: 'file:a.md',
    label: 'a.md',
    detail: 'a.md',
    textToken: '[引用文件：a.md]',
  });
  assert.equal(
    clearDraftAfterRetriedOp(
      { kind: 'stop', topicId: 'tD', payload: { text: '请检查报告\n\n[引用文件：a.md]' } },
      drafts,
      atts,
    ),
    false,
  );
  assert.equal(
    clearDraftAfterRetriedOp(
      { kind: 'say', topicId: 'tD', payload: { text: '另一段话' } },
      drafts,
      atts,
    ),
    false,
  );
  assert.equal(drafts.get('tD'), '请检查报告');
  assert.equal(atts.get('tD').length, 1);
  assert.equal(
    clearDraftAfterRetriedOp(
      { kind: 'say', topicId: 'tD', payload: { text: '请检查报告\n\n[引用文件：a.md]' } },
      drafts,
      atts,
    ),
    true,
  );
  assert.equal(drafts.get('tD'), '');
  assert.equal(atts.get('tD').length, 0);
});

test('模型品牌大小写表与旧工作台 modelName.ts 保持单源同步（防两套前端漂移）', () => {
  const webDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
  const legacyModelNameSrc = fs.readFileSync(
    path.join(webDir, 'client/src/cv/modelName.ts'),
    'utf8',
  );
  const match = /const\s+BRANDS:\s*Record<string,\s*string>\s*=\s*\{([\s\S]*?)\};/u.exec(
    legacyModelNameSrc,
  );
  assert.ok(match, 'web/client/src/cv/modelName.ts 应定义 BRANDS 品牌表');
  const legacyBrands = {};
  for (const lineMatch of match[1].matchAll(/([a-z0-9_]+)\s*:\s*'([^']+)'/gu)) {
    legacyBrands[lineMatch[1]] = lineMatch[2];
  }
  assert.ok(Object.keys(legacyBrands).length >= 6);
  for (const [key, val] of Object.entries(legacyBrands)) {
    assert.equal(
      MODEL_BRAND_NAMES[key],
      val,
      `composerLogic.ts MODEL_BRAND_NAMES[${key}] 须与 modelName.ts BRANDS 保持一致`,
    );
  }
});

test('EntityStore accountIds 索引在 bootstrap 与增量 delta 下准确更新且零唤醒无关订阅', () => {
  const store = new EntityStore('light');
  let accountIndexHits = 0;
  let deskIndexHits = 0;
  store.subscribeKey('index:accounts', () => {
    accountIndexHits += 1;
  });
  store.subscribeKey('index:desk', () => {
    deskIndexHits += 1;
  });

  store.applyBootstrap({
    generation: 'gen-acc-1',
    head_seq: 1,
    accounts: [
      { id: 'acc_2', harness: 'codex', provider: 'openai', label: '就绪', status: 'ok', rev: 1 },
      { id: 'acc_1', harness: 'agy', provider: 'google', label: '主号 70%', status: 'ok', rev: 1 },
    ],
  });
  store.flush();

  assert.deepEqual(store.getAccountIds(), ['acc_1', 'acc_2']);
  assert.equal(accountIndexHits, 1);
  const deskBefore = deskIndexHits;

  store.applyDelta({
    t: 'delta',
    generation: 'gen-acc-1',
    seq: 2,
    entity: 'account',
    id: 'acc_3',
    op: 'upsert',
    rev: 1,
    patch: { harness: 'claude', provider: 'anthropic', label: '可用', status: 'ok' },
  });
  store.flush();

  assert.deepEqual(store.getAccountIds(), ['acc_1', 'acc_3', 'acc_2']);
  assert.equal(accountIndexHits, 2);
  assert.equal(deskIndexHits, deskBefore);

  store.applyDelta({
    t: 'delta',
    generation: 'gen-acc-1',
    seq: 3,
    entity: 'account',
    id: 'acc_1',
    op: 'upsert',
    rev: 2,
    patch: { label: '主号 45%' },
  });
  store.flush();

  assert.equal(accountIndexHits, 2);
  assert.equal(store.getEntity('account', 'acc_1')?.label, '主号 45%');
});

test('test_composer_regression_guards：聊天框 7 条交互与展示防错门禁（禁猜 Harness/假模型表/localStorage/无实效钮/底部透缝）', () => {
  const topicDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src/features/topic');
  const logicSrc = fs.readFileSync(path.join(topicDir, 'composerLogic.ts'), 'utf8');
  const composerSrc = fs.readFileSync(path.join(topicDir, 'TopicComposer.tsx'), 'utf8');
  const panelsSrc = fs.readFileSync(path.join(topicDir, 'ComposerPanels.tsx'), 'utf8');
  const pageSrc = fs.readFileSync(path.join(topicDir, 'TopicPage.tsx'), 'utf8');
  const cssSrc = fs.readFileSync(path.join(topicDir, 'composer.css'), 'utf8');

  // 防错 1 & 2：停并重改必须通过 useTopicPageOpIds 与收件/轮次判定等待真正停下，并按原话题隔离回填
  assert.match(pageSrc, /\buseTopicPageOpIds\b/);
  assert.match(pageSrc, /\bhasActiveStopPageOp\b/);
  assert.match(pageSrc, /\bevaluateStopRecallOutcome\b/);
  assert.match(pageSrc, /\boriginTopicId\b/);

  // 防错 3：提示条停止钮受状态机 showStripStop 与 stripStopDisabled 唯一控制，杜绝重复或灰掉
  assert.match(composerSrc, /\bactionState\.showStripStop\b/);
  assert.match(composerSrc, /\bactionState\.stripStopDisabled\b/);

  // 防错 4：禁止前端正则猜 Harness
  assert.doesNotMatch(logicSrc, /\binferHarnessFromModelId\b/);

  // 防错 5 & 6：剥离注释后禁止代码读写 localStorage，禁止写死过时默认模型表与 3 个无实效按钮
  const stripComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
  for (const src of [logicSrc, composerSrc, panelsSrc]) {
    const codeOnly = stripComments(src);
    assert.doesNotMatch(codeOnly, /\blocalStorage\b/);
    assert.doesNotMatch(codeOnly, /data-composer-pin-harness|data-composer-pin-model|data-refresh-models/);
  }
  assert.doesNotMatch(logicSrc, /gpt-5\.4-codex|gemini-3-flash|claude-haiku-4-5/);

  // 防错 7：抵消主舞台 20px 下内边距消除滚动透缝，且 TopicPage 外层不叠加 pb-2
  assert.match(cssSrc, /bottom:\s*-20px;/);
  assert.match(cssSrc, /margin-bottom:\s*-20px;/);
  assert.doesNotMatch(pageSrc, /data-topic-page=\{topicId\}[^>]*\bpb-2\b/);
});
