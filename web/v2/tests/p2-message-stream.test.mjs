// Covey 2.0 消息流 P2 与巡检修复纯逻辑 + 静态防错单元测试（使用后端 page_copy.py 真实字段形状）：
// 1) 无框 1px 竖线过程流：按 covey/core/protocol.py 真实标题归类、detail 主文字、全量路径剥离、去重计数与轮次红叉边界；
// 2) 并行子话题委派卡与同批翻页条（稳定 T 号排序、真实状态占比、无静默截尾）；
// 3) 「运行」抽屉按话题/按类型分组、真实可停/只读边界与长命令路径脱敏；
// 4) 消息底部动作条引文格式化、外观密度解析与 EntityStore timersSupported/外观状态；
// 5) 必改 2（CSP 外置首屏脚本）、1024px 容器查询与巡检缺陷静态门禁。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import {
  classifyProcessStep,
  sanitizeEmbeddedPaths,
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

function makeRealStep(seq, kind, status, title, detail, startedAt = 1000 + seq, endedAt = 1002 + seq) {
  return {
    job_key: 'jk_real',
    step_seq: seq,
    kind,
    status,
    payload: {
      title,
      detail,
      started_at: startedAt,
      ended_at: endedAt,
      stopped: false,
      parent_step_seq: null,
      slot: ['', `s${seq}`],
    },
  };
}

test('无框竖线过程流：对齐 page_copy 真实字段与 protocol 词表，路径脱敏覆盖行内与命令，文件去重计数且红叉仅看轮次状态', () => {
  const ABS = '/mnt/demo-disk/someone.home/repo';

  assert.equal(sanitizeStepPath(`${ABS}/web/src/ListPage.tsx`), 'ListPage.tsx');
  assert.equal(sanitizeStepPath('C:\\Users\\demo\\a.ts'), 'a.ts');
  assert.equal(sanitizeStepPath('web/v2/src/App.tsx'), 'web/v2/src/App.tsx');
  assert.equal(
    sanitizeEmbeddedPaths(`cd ${ABS} && grep -c nothing README.md`),
    'cd repo && grep -c nothing README.md',
  );
  assert.equal(
    sanitizeEmbeddedPaths(`查看 file://${ABS}/web/src/ListPage.tsx 与 https://example.com/a/b/c 及 GET /api/v1/bootstrap`),
    '查看 ListPage.tsx 与 https://example.com/a/b/c 及 GET /api/v1/bootstrap',
  );

  // T3352 复测同款 9 步真实 page_copy.py 形状
  const realSteps = [
    makeRealStep(1, 'note', 'done', '进展说明', '先看列表页的折行问题，再改样式。'),
    makeRealStep(2, 'tool', 'done', '读取文件', `${ABS}/web/src/ListPage.tsx`),
    makeRealStep(3, 'tool', 'done', '读取文件', `${ABS}/web/src/ListPage.tsx`),
    makeRealStep(4, 'tool', 'done', '搜索网页', 'css overflow-wrap anywhere'),
    makeRealStep(5, 'tool', 'done', '修改文件', `${ABS}/web/src/ListPage.tsx`),
    makeRealStep(6, 'tool', 'done', '修改文件', `${ABS}/web/src/ListPage.tsx`),
    makeRealStep(7, 'tool', 'failed', '执行命令', `cd ${ABS} && grep -c nothing README.md\nexit 1 at ${ABS}/README.md`),
    makeRealStep(8, 'tool', 'done', '执行命令', `cd ${ABS} && npm test`),
    makeRealStep(9, 'note', 'done', '进展说明', '测试通过，收尾。'),
  ];

  const classified = realSteps.map((s) => classifyProcessStep(s));

  // 行内主文字来自 detail，不再出现“读取 读取文件”“步骤 进展说明”
  assert.equal(classified[0].visualKind, 'note');
  assert.equal(classified[0].verb, '进展说明');
  assert.equal(classified[0].primary, '先看列表页的折行问题，再改样式。');

  assert.equal(classified[1].visualKind, 'read');
  assert.equal(classified[1].verb, '读取');
  assert.equal(classified[1].primary, 'ListPage.tsx');
  assert.equal(classified[1].durationSec, 2);

  assert.equal(classified[3].visualKind, 'web');
  assert.equal(classified[3].verb, '搜索网页');
  assert.equal(classified[3].primary, 'css overflow-wrap anywhere');

  assert.equal(classified[4].visualKind, 'edit');
  assert.equal(classified[4].verb, '修改');
  assert.equal(classified[4].primary, 'ListPage.tsx');

  assert.equal(classified[6].visualKind, 'command');
  assert.equal(classified[6].status, 'failed');
  assert.equal(classified[6].primary, 'cd repo && grep -c nothing README.md…');
  assert.ok(classified[6].detail.includes('exit 1 at README.md'));

  // 行内与展开全文均零绝对路径泄漏
  for (const item of classified) {
    assert.equal(item.primary.includes('/mnt/demo-disk'), false);
    assert.equal(item.secondary.includes('/mnt/demo-disk'), false);
    assert.equal(item.detail.includes('/mnt/demo-disk'), false);
  }

  // 搜索文件 / 查找文件 独立归类为 search，不混入“读取文件”
  const searchStep = classifyProcessStep(makeRealStep(10, 'tool', 'done', '搜索文件', 'overflow-wrap'));
  assert.equal(searchStep.visualKind, 'search');
  assert.equal(searchStep.verb, '搜索文件');
  assert.equal(searchStep.primary, 'overflow-wrap');

  // 相对路径读取拆分目录与文件名
  const readRel = classifyProcessStep(
    makeRealStep(11, 'tool', 'done', '读取文件', 'web/v2/src/features/runtime/ProcessCard.tsx'),
  );
  assert.equal(readRel.visualKind, 'read');
  assert.equal(readRel.primary, 'ProcessCard.tsx');
  assert.equal(readRel.secondary, 'web/v2/src/features/runtime/');

  // 摘要去重计数 + 网页/说明独立分计 + 含失败步骤的做完轮绝不标红叉
  const sum = summarizeProcessStream(
    { started_at: 1000, finished_at: 1062, tool_step_count: realSteps.length, status: 'done' },
    realSteps,
  );
  assert.equal(sum.durationText, '已工作 1 分 2 秒');
  assert.deepEqual(sum.breakdownParts, [
    '读取 1 个文件',
    '编辑 1 个文件',
    '运行 2 条命令',
    '网页 1 次',
    '说明 2 条',
  ]);
  assert.equal(sum.totalAdded, null);
  assert.equal(sum.totalRemoved, null);
  assert.equal(sum.hasFailed, false);

  // 仅当轮次自身 status 为 failed/interrupted 时才标红叉
  const failedTurnSum = summarizeProcessStream(
    { started_at: 1000, finished_at: 1062, tool_step_count: 1, status: 'failed' },
    [realSteps[0]],
  );
  assert.equal(failedTurnSum.hasFailed, true);

  // 无时间与未加载步骤时诚实降级
  const bareSum = summarizeProcessStream(
    { started_at: 0, finished_at: null, tool_step_count: 3, status: 'done' },
    [],
  );
  assert.equal(bareSum.durationText, null);
  assert.deepEqual(bareSum.breakdownParts, ['3 步']);
});

test('safe_text 转义还原回归：带下划线文件名不被反斜杠截残，命令实体还原且紧贴路径剥离完整', () => {
  const ABS = '/mnt/demo-disk/someone.home/repo';

  // 样本 1：covey/core/text.py safe_text 转义后的带下划线读取/修改路径
  const readEscaped = classifyProcessStep(
    makeRealStep(1, 'tool', 'done', '读取文件', `${ABS}/covey/hub/read\\_views.py`),
  );
  assert.equal(readEscaped.visualKind, 'read');
  assert.equal(readEscaped.primary, 'read_views.py');
  assert.equal(readEscaped.primary.includes('\\'), false);

  const editEscaped = classifyProcessStep(
    makeRealStep(2, 'tool', 'done', '修改文件', `${ABS}/tests/test\\_hub\\_page\\_api.py`),
  );
  assert.equal(editEscaped.visualKind, 'edit');
  assert.equal(editEscaped.primary, 'test_hub_page_api.py');

  // 样本 2：safe_text 转义后的命令（&amp;&amp;、&quot;、&#x27;、\[、\]、\`）与紧贴路径（${VAR:-/mnt/...}、-I/mnt/...）
  const cmdEscaped = classifyProcessStep(
    makeRealStep(
      3,
      'tool',
      'done',
      '执行命令',
      `cd ${ABS} &amp;&amp; echo &quot;ok&quot; &amp;&amp; npm test`,
    ),
  );
  assert.equal(cmdEscaped.visualKind, 'command');
  assert.equal(cmdEscaped.primary, 'cd repo && echo "ok" && npm test');
  assert.equal(cmdEscaped.primary.includes('&amp;'), false);
  assert.equal(cmdEscaped.primary.includes('/mnt/demo-disk'), false);

  const cmdTightPaths = classifyProcessStep(
    makeRealStep(
      4,
      'tool',
      'done',
      '执行命令',
      `REPO=&quot;\${REPO:-${ABS}}&quot; gcc -I${ABS}/include -L/opt/demo/lib main\\_app.c &amp;&amp; ./a.out`,
    ),
  );
  assert.equal(cmdTightPaths.primary, 'REPO="${REPO:-repo}" gcc -Iinclude -Llib main_app.c && ./a.out');
  assert.equal(cmdTightPaths.primary.includes('/mnt/demo-disk'), false);
  assert.equal(cmdTightPaths.primary.includes('/opt/demo'), false);

  // 转义与未转义的同一文件去重一致
  const sum = summarizeProcessStream(
    { started_at: 1000, finished_at: 1010, tool_step_count: 2, status: 'done' },
    [
      makeRealStep(1, 'tool', 'done', '读取文件', `${ABS}/covey/hub/read\\_views.py`),
      makeRealStep(2, 'tool', 'done', '读取文件', `${ABS}/covey/hub/read_views.py`),
    ],
  );
  assert.deepEqual(sum.breakdownParts, ['读取 1 个文件']);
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
  assert.equal(batch.ordered[0].modelLabel, null);
  assert.equal(batch.ordered[0].runningJobId, '');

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

test('「运行」抽屉模型：按话题/按类型分组、区分可停轮次与只读长命令并剥离长命令路径', () => {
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
    { id: 'bg1', kind: 'bg', topic_id: 't1', title: 'python3 /mnt/demo-disk/someone.home/repo/scripts/run.py', status: 'running', next_at: null, rev: 1 },
    { id: 'sc1', kind: 'schedule', topic_id: null, title: '每日巡检', status: 'armed', next_at: 999, rev: 1 },
  ];

  const byTopic = buildRuntimeDrawerModel({ activeRuns, timers, topicsById, checkpointsByJobKey, groupBy: 'topic' });
  assert.equal(byTopic.runningTurnCount, 1);
  assert.equal(byTopic.queuedTurnCount, 1);
  assert.equal(byTopic.bgCount, 1);
  assert.equal(byTopic.totalActiveCount, 3);
  const timerRow = byTopic.sections[0].items.find((x) => x.kind === 'timer');
  assert.ok(timerRow && timerRow.kind === 'timer');
  assert.equal(timerRow.title, 'python3 run.py');
  assert.equal(timerRow.title.includes('/mnt/demo-disk'), false);

  const byKind = buildRuntimeDrawerModel({ activeRuns, timers, topicsById, checkpointsByJobKey, groupBy: 'kind' });
  assert.deepEqual(
    byKind.sections.map((s) => s.title),
    ['在做任务', '后台长命令', '排队任务', '到点回来看与周期任务'],
  );
});

test('消息动作条引文截断、外观/密度状态切换与 EntityStore timersSupported 探测', () => {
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
  assert.equal(store.isTimersSupported(), false);
  // 真实 Hub 首屏不返回 timers 字段 -> timersSupported 保持 false
  store.applyBootstrap({ generation: 'g1', head_seq: 1, desk_topics: [], active_runs: [] });
  assert.equal(store.isTimersSupported(), false);
  // 未来后端补发 timers 数组 -> timersSupported 自动切为 true
  store.applyBootstrap({ generation: 'g1', head_seq: 2, desk_topics: [], active_runs: [], timers: [] });
  assert.equal(store.isTimersSupported(), true);

  store.setThemePreference('system', 'dark');
  assert.equal(store.getShellUi().themePreference, 'system');
  assert.equal(store.getShellUi().theme, 'dark');
  store.setDensity('compact');
  assert.equal(store.getShellUi().density, 'compact');
});

test('P2 与 CSP/布局静态回归门禁：无内联首屏脚本、1024px 容器查询防重叠、强制换行、可读模型名与零假端口', () => {
  const read = (rel) => fs.readFileSync(path.join(V2_ROOT, rel), 'utf8');

  // 必改 2：index.html 禁用内联 script（兼容 Hub default-src 'self'），改同步外链 /theme-init.js
  const indexHtml = read('index.html');
  assert.doesNotMatch(indexHtml, /<script(?![^>]*\bsrc=)[^>]*>/i);
  assert.match(indexHtml, /<script\s+src="\/theme-init\.js"\s*><\/script>/);
  const themeInitJs = read('public/theme-init.js');
  assert.match(themeInitJs, /covey\.v2\.theme/);
  assert.match(themeInitJs, /covey\.v2\.density/);

  // 顺手修 2：composer.css 容器查询与溢出保护防 1024px 重叠
  const composerCss = read('src/features/topic/composer.css');
  assert.match(composerCss, /container-type:\s*inline-size/);
  assert.match(composerCss, /@container\s*\(max-width:\s*500px\)/);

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
  assert.match(runtimeDrawer, /长命令暂未接入，请到旧页面看/);
});
