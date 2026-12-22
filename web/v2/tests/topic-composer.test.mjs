// Covey 2.0 聊天框核心改造单元测试：
// 覆盖 5 档温感思考滑块与裁剪、AccountEntity 实时/降级状态适配、观测模型补录、
// 搜索/分组、三态运行栏状态机、本地预览持久化与 EntityStore accountIds 订阅隔离。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EntityStore } from '@v2/store';
import {
  buildComposerCatalog,
  clampEffortIndex,
  classifyAccountStatus,
  EFFORT_LEVELS,
  filterAndGroupModels,
  filterHarnesses,
  getEffortSpec,
  loadComposerPreviewPrefs,
  normalizeHarnessId,
  resolveComposerActionState,
  resolveComposerPlaceholder,
  resolveLatestObservedModel,
  resolveRunningStripText,
  saveComposerPreviewPrefs,
} from '../src/features/topic/composerLogic.ts';

function makeMemoryStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => {
      map.set(k, String(v));
    },
  };
}

test('5 档温感思考强度定义完备且档位裁剪严格受限于模型支持上限', () => {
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

test('Harness 状态适配器：无实时账号时诚实降级参考目录，有 AccountEntity 时聚合状态与额度摘要', () => {
  // 1) 无实时账号：全部为 reference 降级，不伪造可用数或写库连接
  const fallback = buildComposerCatalog([], null);
  assert.equal(fallback.hasLiveAccounts, false);
  assert.equal(fallback.availableCount, 0);
  assert.equal(fallback.configWriteConnected, false);
  assert.equal(fallback.harnesses.length, 3);
  for (const h of fallback.harnesses) {
    assert.equal(h.source, 'reference');
    assert.equal(h.availability, 'fallback');
  }

  // 2) 接入真实 AccountEntity：按 Harness 聚合并区分 available / degraded / offline 与扩展执行器
  const accounts = [
    { id: 'a1', harness: 'agy', provider: 'google', label: '主号 48%', status: 'ok', rev: 1 },
    { id: 'a2', harness: 'agy', provider: 'google', label: '副号 100%', status: 'ready', rev: 1 },
    { id: 'a3', harness: 'agy', provider: 'google', label: '备用号 80%', status: 'ok', rev: 1 },
    { id: 'a4', harness: 'claude', provider: 'anthropic', label: '限流冷却中', status: 'rate_limited', rev: 1 },
    { id: 'a5', harness: 'codex', provider: 'openai', label: '登录已过期', status: 'expired', rev: 1 },
    { id: 'a6', harness: 'dsh', provider: 'gateway', label: '密钥就绪', status: 'active', rev: 1 },
  ];
  const live = buildComposerCatalog(accounts, null);
  assert.equal(live.hasLiveAccounts, true);
  assert.equal(live.availableCount, 2); // agy + dsh
  assert.equal(live.configWriteConnected, false);

  const agy = live.harnesses.find((h) => h.id === 'agy');
  assert.ok(agy);
  assert.equal(agy.source, 'live');
  assert.equal(agy.availability, 'available');
  assert.equal(agy.accountCount, 3);
  // 超过 2 条账号摘要显式标出剩余条数，不静默截尾
  assert.match(agy.gatewaySummary, /等 3 个账号/);

  const claude = live.harnesses.find((h) => h.id === 'claude');
  assert.equal(claude?.availability, 'degraded');
  assert.match(claude?.gatewaySummary ?? '', /Anthropic · 限流冷却中/);

  const codex = live.harnesses.find((h) => h.id === 'codex');
  assert.equal(codex?.availability, 'offline');

  const dsh = live.harnesses.find((h) => h.id === 'dsh');
  assert.ok(dsh);
  assert.equal(dsh.name, 'DeepSeek Harness');
  assert.equal(dsh.availability, 'available');

  assert.equal(normalizeHarnessId('Antigravity'), 'agy');
  assert.equal(normalizeHarnessId('claude-code'), 'claude');
  assert.equal(classifyAccountStatus('healthy'), 'available');
  assert.equal(classifyAccountStatus('paused'), 'degraded');
  assert.equal(classifyAccountStatus('exhausted'), 'offline');
});

test('观测模型识别：已知模型自动对齐 Harness，未知新版本号补录到本话题已观测分组不丢失', () => {
  const turns = [
    { id: '1', job_key: 'jk1', topic_id: 't1', track: 0, status: 'done', started_at: 10, model: 'claude-sonnet-4-6', rev: 1 },
    { id: '2', job_key: 'jk2', topic_id: 't1', track: 0, status: 'done', started_at: 20, model: '', rev: 1 },
    { id: '3', job_key: 'jk3', topic_id: 't1', track: 0, status: 'running', started_at: 30, model: 'gw/gpt-5.4-codex', rev: 1 },
  ];
  assert.equal(resolveLatestObservedModel(turns), 'gw/gpt-5.4-codex');

  const matched = buildComposerCatalog([], 'gw/gpt-5.4-codex');
  assert.equal(matched.initialHarnessId, 'codex');
  assert.equal(matched.initialModelId, 'gpt-5.4-codex');

  const unknown = buildComposerCatalog([], 'custom-gw/claude-opus-5-9-beta');
  assert.equal(unknown.initialHarnessId, 'claude');
  assert.equal(unknown.initialModelId, 'custom-gw/claude-opus-5-9-beta');
  const claude = unknown.harnesses.find((h) => h.id === 'claude');
  assert.equal(claude?.models[0].group, '本话题已观测');
  assert.equal(claude?.models[0].observed, true);
  assert.equal(claude?.models[0].id, 'custom-gw/claude-opus-5-9-beta');
});

test('Harness 搜索与模型搜索分组保持分组顺序并准确过滤版本号', () => {
  const catalog = buildComposerCatalog(
    [
      { id: 'a1', harness: 'agy', provider: 'google', label: '主号 60%', status: 'ok', rev: 1 },
      { id: 'a2', harness: 'claude', provider: 'anthropic', label: '直连就绪', status: 'ok', rev: 1 },
    ],
    null,
  );
  assert.equal(filterHarnesses(catalog.harnesses, 'google').length, 1);
  assert.equal(filterHarnesses(catalog.harnesses, '主号 60%')[0].id, 'agy');
  assert.equal(filterHarnesses(catalog.harnesses, '不存在的执行器').length, 0);

  const agyModels = catalog.harnesses.find((h) => h.id === 'agy').models;
  const allGroups = filterAndGroupModels(agyModels, '');
  assert.deepEqual(
    allGroups.map((g) => g.group),
    ['主力推理', '快速轻量'],
  );

  const byVersion = filterAndGroupModels(agyModels, '261118');
  assert.equal(byVersion.length, 1);
  assert.equal(byVersion[0].items[0].id, 'gemini-4-neon-261118');
  assert.equal(filterAndGroupModels(agyModels, 'no-such-model').length, 0);
});

test('Covey 三态运行栏状态机：空闲 ↑ / 运行空草稿 ↺+■ / 运行有草稿 排队+↑ / 正在停转排队', () => {
  // 1) 空闲无草稿：仅显示禁用的 ↑
  const idleEmpty = resolveComposerActionState({
    hasRunning: false,
    isStopping: false,
    hasDraft: false,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(idleEmpty.mode, 'idle');
  assert.equal(idleEmpty.showSend, true);
  assert.equal(idleEmpty.sendDisabled, true);
  assert.equal(idleEmpty.showStop, false);
  assert.equal(idleEmpty.showStopRecall, false);
  assert.equal(idleEmpty.showQueue, false);

  // 2) 空闲有草稿：仅显示可用 ↑
  const idleDraft = resolveComposerActionState({
    hasRunning: false,
    isStopping: false,
    hasDraft: true,
    sending: false,
    canStop: false,
    canStopAndRecall: false,
  });
  assert.equal(idleDraft.sendDisabled, false);
  assert.equal(idleDraft.sendActionKind, 'normal');

  // 3) 运行空草稿且有可回填原话：显示 ↺ 停并重改 + ■ 停止，不显示 ↑ 与排队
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
  assert.equal(runEmpty.showStop, true);
  assert.equal(runEmpty.stopDisabled, false);
  assert.equal(runEmpty.showStopRecall, true);
  assert.equal(runEmpty.showSend, false);
  assert.equal(runEmpty.showQueue, false);

  // 4) 运行有草稿：显示 排队 + ↑（补充进当前轮），隐藏 ↺ 与 ■
  const runDraft = resolveComposerActionState({
    hasRunning: true,
    isStopping: false,
    hasDraft: true,
    sending: false,
    canStop: true,
    canStopAndRecall: true,
  });
  assert.equal(runDraft.mode, 'running_draft');
  assert.equal(runDraft.showQueue, true);
  assert.equal(runDraft.showSend, true);
  assert.equal(runDraft.sendActionKind, 'steer');
  assert.equal(runDraft.showStop, false);
  assert.equal(runDraft.showStopRecall, false);

  // 5) 正在停止中键入草稿：主发送自动转 queue，不再显示冗余排队钮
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

  // 文案提示随状态准确切换
  assert.match(
    resolveComposerPlaceholder({ hasRunning: true, isStopping: false, openQuestionCount: 0, harnessName: 'Codex' }),
    /Codex.*⌘Enter/,
  );
  assert.equal(
    resolveComposerPlaceholder({ hasRunning: false, isStopping: false, openQuestionCount: 0, harnessName: 'Codex', compact: true }),
    '输入发给 Covey 的话…',
  );
  assert.match(
    resolveRunningStripText({ harnessName: 'Antigravity', runningJobId: '502', isStopping: false, stageLabel: '读取文件' }),
    /#502 · 读取文件/,
  );
});

test('本地预览偏好读写外边界校验：合法字段往返保留，非法 JSON 或越界档位安全忽略', () => {
  const storage = makeMemoryStorage();
  saveComposerPreviewPrefs(
    't_demo',
    {
      harnessId: 'claude',
      modelId: 'claude-sonnet-4-6',
      effortIdx: 2,
      fast: true,
      pinnedHarnessId: 'claude',
      pinnedModelId: 'claude-sonnet-4-6',
    },
    storage,
  );
  assert.deepEqual(loadComposerPreviewPrefs('t_demo', storage), {
    harnessId: 'claude',
    modelId: 'claude-sonnet-4-6',
    effortIdx: 2,
    fast: true,
    pinnedHarnessId: 'claude',
    pinnedModelId: 'claude-sonnet-4-6',
  });

  storage.setItem('covey.v2.composer.preview.v1:t_bad', '{not-json');
  assert.equal(loadComposerPreviewPrefs('t_bad', storage), null);

  storage.setItem(
    'covey.v2.composer.preview.v1:t_bounds',
    JSON.stringify({ harnessId: 'agy', effortIdx: 99, fast: 'yes' }),
  );
  assert.deepEqual(loadComposerPreviewPrefs('t_bounds', storage), { harnessId: 'agy' });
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

  // 增量新增 account 仅更新 index:accounts，不触碰 index:desk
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

  // 非结构字段更新（仅改 label/status）不重算 index:accounts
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
