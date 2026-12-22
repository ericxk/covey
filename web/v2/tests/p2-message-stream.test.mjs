// Covey 2.0 消息流 P2 与巡检修复纯逻辑 + 静态防错单元测试：
// 1) 无框 1px 竖线过程流归类与单行摘要（零假 diff / 零假时长 / 绝对路径脱敏）；
// 2) 并行子话题委派卡与同批翻页条（稳定 T 号排序、真实状态占比、无静默截尾）；
// 3) 「运行」抽屉按话题/按类型分组与真实可停/只读边界；
// 4) 消息底部动作条引文格式化、外观密度解析与 EntityStore 状态切换；
// 5) 巡检缺陷与 P2 静态防错门禁。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import {
  classifyProcessStep,
  sanitizeStepPath,
  summarizeProcessStream,
} from '../src/features/runtime/processStreamLogic.ts';
import { buildSiblingBatch } from '../src/features/topic/siblingDelegationLogic.ts';
import {
  buildQuoteFollowUpText,
  buildTopicNumberCopyText,
  buildTurnCitationText,
  mergeQuotedTextIntoDraft,
  QUOTE_PREVIEW_MAX_CHARS,
} from '../src/features/topic/turnActionsLogic.ts';
import { buildRuntimeDrawerModel } from '../src/shell/runtimeDrawerLogic.ts';
import {
  parseDensityMode,
  parseThemePreference,
  resolveEffectiveTheme,
} from '../src/shell/appearance.ts';

const V2_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

test('无框竖线过程流：准确归类思考/读取/编辑/命令并剥离本机绝对路径，无字段时不伪造 diff 或耗时', () => {
  assert.equal(sanitizeStepPath('/mnt/secret/repo/src/TopicPage.tsx'), 'TopicPage.tsx');
  assert.equal(sanitizeStepPath('C:\\Users\\demo\\a.ts'), 'a.ts');
  assert.equal(sanitizeStepPath('web/v2/src/App.tsx'), 'web/v2/src/App.tsx');

  const thought = classifyProcessStep({
    job_key: 'jk1',
    step_seq: 1,
    kind: 'thought',
    status: 'done',
    payload: { title: '分析手机端折行边界', duration_sec: 6 },
  });
  assert.equal(thought.visualKind, 'thought');
  assert.equal(thought.verb, '思考了 6 秒');
  assert.equal(thought.added, null);

  const edit = classifyProcessStep({
    job_key: 'jk1',
    step_seq: 2,
    kind: 'tool',
    status: 'done',
    payload: {
      tool: 'edit_file',
      path: 'web/v2/src/features/cockpit/QuestionCard.tsx',
      added: 12,
      removed: 3,
    },
  });
  assert.equal(edit.visualKind, 'edit');
  assert.equal(edit.verb, '编辑');
  assert.equal(edit.primary, 'QuestionCard.tsx');
  assert.equal(edit.secondary, 'web/v2/src/features/cockpit/');
  assert.equal(edit.added, 12);
  assert.equal(edit.removed, 3);

  const cmd = classifyProcessStep({
    job_key: 'jk1',
    step_seq: 3,
    kind: 'tool',
    status: 'failed',
    payload: { tool: 'run_command', command: 'npm run test:v2', exit_code: 1, detail: '1 failed' },
  });
  assert.equal(cmd.visualKind, 'command');
  assert.equal(cmd.primary, 'npm run test:v2');
  assert.equal(cmd.exitCode, 1);

  const readAbs = classifyProcessStep({
    job_key: 'jk1',
    step_seq: 4,
    kind: 'tool',
    status: 'done',
    payload: { tool: 'read_file', path: '/mnt/private/covey/AGENTS.md' },
  });
  assert.equal(readAbs.visualKind, 'read');
  assert.equal(readAbs.primary, 'AGENTS.md');
  assert.equal(readAbs.primary.includes('/mnt/'), false);

  const readRel = classifyProcessStep({
    job_key: 'jk1',
    step_seq: 5,
    kind: 'tool',
    status: 'done',
    payload: { tool: 'read_file', path: 'web/v2/src/features/runtime/ProcessCard.tsx' },
  });
  assert.equal(readRel.visualKind, 'read');
  assert.equal(readRel.primary, 'ProcessCard.tsx');
  assert.equal(readRel.secondary, 'web/v2/src/features/runtime/');

  const sum = summarizeProcessStream(
    { started_at: 1000, finished_at: 1062, tool_step_count: 4, status: 'done' },
    [
      { job_key: 'jk1', step_seq: 1, kind: 'thought', status: 'done', payload: { title: 'x' } },
      {
        job_key: 'jk1',
        step_seq: 2,
        kind: 'tool',
        status: 'done',
        payload: { tool: 'edit_file', path: 'a.ts', added: 12, removed: 3 },
      },
      {
        job_key: 'jk1',
        step_seq: 3,
        kind: 'tool',
        status: 'done',
        payload: { tool: 'run_command', command: 'npm test', exit_code: 0 },
      },
      {
        job_key: 'jk1',
        step_seq: 4,
        kind: 'tool',
        status: 'done',
        payload: { tool: 'read_file', path: 'b.ts' },
      },
    ],
  );
  assert.equal(sum.durationText, '已工作 1 分 2 秒');
  assert.deepEqual(sum.breakdownParts, ['读取 1 个文件', '编辑 1 个文件', '运行 1 条命令']);
  assert.equal(sum.totalAdded, 12);
  assert.equal(sum.totalRemoved, 3);
  assert.equal(sum.hasFailed, false);

  // 无时间与无 diff 字段时诚实降级为 null，不伪造
  const bareSum = summarizeProcessStream(
    { started_at: 0, finished_at: null, tool_step_count: 3, status: 'done' },
    [],
  );
  assert.equal(bareSum.durationText, null);
  assert.equal(bareSum.totalAdded, null);
  assert.equal(bareSum.totalRemoved, null);
  assert.deepEqual(bareSum.breakdownParts, ['3 步']);
});

test('并行子话题委派卡与同批翻页条：按 T 号稳定排序、统计真实进度占比且诚实降级缺失字段', () => {
  const project = {
    id: 'p1',
    title: 'Covey 产品与体验',
    mode: 'project',
    status: 'active',
    tone: 'running',
    pending_count: 1,
    running_count: 1,
    updated_at: 500,
    rev: 1,
  };
  const topics = [
    { id: 't3', number: 85, title: '兄弟 C', tone: 'done', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: 300, rev: 1 },
    { id: 't1', number: 81, title: '兄弟 A', tone: 'waiting', project_id: 'p1', custody: 'owner', pinned_at: null, unread: false, dismissed: false, updated_at: 100, rev: 1 },
    { id: 't2', number: 82, title: '兄弟 B', tone: 'running', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: 999, rev: 1 },
    { id: 't_ret', number: 80, title: '已退役', tone: 'done', project_id: 'p1', custody: 'owner', retired: true, pinned_at: null, unread: false, dismissed: false, updated_at: 50, rev: 1 },
    { id: 't_other', number: 99, title: '别专项', tone: 'done', project_id: 'p2', custody: 'owner', pinned_at: null, unread: false, dismissed: false, updated_at: 900, rev: 1 },
  ];
  const tones = new Map([
    ['t1', 'waiting'],
    ['t2', 'running'],
    ['t3', 'done'],
  ]);
  const turns = new Map([
    [
      't2',
      [
        {
          id: '820',
          job_id: 820,
          job_key: 'jk_820',
          topic_id: 't2',
          track: 0,
          status: 'running',
          model: 'claude-opus-4-6',
          started_at: 100,
          rev: 1,
        },
      ],
    ],
  ]);

  const batch = buildSiblingBatch({
    currentTopicId: 't2',
    project,
    topics,
    tonesByTopicId: tones,
    turnsByTopicId: turns,
  });
  assert.ok(batch);
  assert.equal(batch.total, 3);
  assert.deepEqual(
    batch.ordered.map((x) => x.topic.number),
    [81, 82, 85],
  );
  assert.equal(batch.currentIndex, 1);
  assert.equal(batch.prevTopic?.id, 't1');
  assert.equal(batch.nextTopic?.id, 't3');
  assert.equal(batch.doneCount, 1);
  assert.equal(batch.runningCount, 1);
  assert.equal(batch.waitingCount, 1);

  const cur = batch.ordered[1];
  assert.equal(cur.modelLabel, 'Claude Opus 4.6');
  assert.equal(cur.runningJobId, '820');
  // 兄弟 A 无加载轮次：诚实返回 null，不伪造模型或可停编号
  assert.equal(batch.ordered[0].modelLabel, null);
  assert.equal(batch.ordered[0].runningJobId, '');

  // 不足 2 个关联话题时不展示翻页与委派卡
  assert.equal(
    buildSiblingBatch({
      currentTopicId: 't1',
      project,
      topics: [topics[1]],
      tonesByTopicId: tones,
      turnsByTopicId: turns,
    }),
    null,
  );
});

test('「运行」抽屉模型：支持按话题与按类型分组，严格区分可停轮次与只读长命令', () => {
  const topicsById = new Map([
    ['t1', { id: 't1', number: 82, title: '主任务', tone: 'running', project_id: null, custody: 'owner', pinned_at: null, unread: false, dismissed: false, updated_at: 100, rev: 1 }],
  ]);
  const checkpointsByJobKey = new Map([
    ['jk_820', { id: 'jk_820', job_key: 'jk_820', topic_id: 't1', phase: '采集截图', updated_at: 100, rev: 1 }],
  ]);
  const activeRuns = [
    { id: '820', job_id: 820, job_key: 'jk_820', topic_id: 't1', track: 0, status: 'running', model: 'gemini-4-neon', started_at: 50, rev: 1 },
    { id: '821', job_id: 821, job_key: 'jk_821', topic_id: 't1', track: 0, status: 'queued', started_at: 60, rev: 1 },
  ];
  const timers = [
    { id: 'bg1', kind: 'bg', topic_id: 't1', title: 'npm run build:v2', status: 'running', next_at: null, rev: 1 },
    { id: 'sc1', kind: 'schedule', topic_id: null, title: '每日巡检', status: 'armed', next_at: 999, rev: 1 },
  ];

  const byTopic = buildRuntimeDrawerModel({ activeRuns, timers, topicsById, checkpointsByJobKey, groupBy: 'topic' });
  assert.equal(byTopic.runningTurnCount, 1);
  assert.equal(byTopic.queuedTurnCount, 1);
  assert.equal(byTopic.bgCount, 1);
  assert.equal(byTopic.totalActiveCount, 3);
  assert.equal(byTopic.sections.length, 2);
  assert.equal(byTopic.sections[0].items.length, 3);
  const turnItem = byTopic.sections[0].items[0];
  assert.equal(turnItem.kind, 'turn');
  if (turnItem.kind === 'turn') {
    assert.equal(turnItem.canStop, true);
    assert.equal(turnItem.modelLabel, 'Gemini 4 Neon');
    assert.equal(turnItem.phaseText, '采集截图');
  }
  const queuedItem = byTopic.sections[0].items[1];
  assert.equal(queuedItem.kind, 'turn');
  if (queuedItem.kind === 'turn') {
    assert.equal(queuedItem.canWithdraw, true);
    assert.equal(queuedItem.canStop, false);
  }

  const byKind = buildRuntimeDrawerModel({ activeRuns, timers, topicsById, checkpointsByJobKey, groupBy: 'kind' });
  assert.deepEqual(
    byKind.sections.map((s) => s.title),
    ['在做任务', '后台长命令', '排队任务', '到点回来看与周期任务'],
  );
});

test('消息动作条引文截断、引用编号格式化与外观/密度状态切换', () => {
  const longText = '测'.repeat(QUOTE_PREVIEW_MAX_CHARS + 30);
  const quoted = buildQuoteFollowUpText({ replyText: longText, jobId: '819', topicNumber: 82 });
  assert.ok(quoted.startsWith('> 引用 T82 #819 回复：'));
  assert.ok(quoted.includes('…\n\n'));
  assert.equal(buildTopicNumberCopyText(82), 'T82');
  assert.equal(buildTopicNumberCopyText(null), null);
  assert.equal(
    buildTurnCitationText({ topicNumber: 82, topicTitle: '测试话题', jobId: '819' }),
    'T82 · 任务 #819 · 测试话题',
  );
  assert.equal(mergeQuotedTextIntoDraft('', quoted), quoted);
  assert.equal(mergeQuotedTextIntoDraft('继续查一下', quoted), `${quoted}继续查一下`);
  assert.equal(mergeQuotedTextIntoDraft(`${quoted}补充`, quoted), `${quoted}补充`);

  assert.equal(parseThemePreference('system'), 'system');
  assert.equal(parseThemePreference('bad'), 'light');
  assert.equal(resolveEffectiveTheme('system', true), 'dark');
  assert.equal(resolveEffectiveTheme('system', false), 'light');
  assert.equal(parseDensityMode('compact'), 'compact');
  assert.equal(parseDensityMode('anything'), 'comfortable');

  const store = new EntityStore('light');
  store.setThemePreference('system', 'dark');
  assert.equal(store.getShellUi().themePreference, 'system');
  assert.equal(store.getShellUi().theme, 'dark');
  store.setDensity('compact');
  assert.equal(store.getShellUi().density, 'compact');
});

test('P2 与今晨巡检修复静态回归门禁：强制换行、可读模型名、去重停钮、手机单返回、44px 热区与零假端口', () => {
  const read = (rel) => fs.readFileSync(path.join(V2_ROOT, rel), 'utf8');
  const qCard = read('src/features/cockpit/QuestionCard.tsx');
  assert.match(qCard, /min-w-0 max-w-full break-words \[overflow-wrap:anywhere\]/);

  const topicPage = read('src/features/topic/TopicPage.tsx');
  assert.match(topicPage, /formatObservedModelName\(turn\.model\)/);
  assert.doesNotMatch(topicPage, /<span>\{turn\.model\}<\/span>/);
  assert.match(topicPage, /hideStopButton=\{Boolean/);
  assert.match(topicPage, /className="hidden md:inline-flex"/);

  const mainTsx = read('src/main.tsx');
  assert.match(mainTsx, /features\/links\/features\.css/);

  const uiCss = read('src/ui/ui.css');
  assert.match(uiCss, /@media\s*\(pointer:\s*coarse\),\s*\(max-width:\s*767px\)/);

  const runtimeDrawer = read('src/shell/RuntimeDrawer.tsx');
  assert.doesNotMatch(runtimeDrawer, /:4317|:5173|vitest/);
});
