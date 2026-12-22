// Covey 2.0 聊天框高频提效套件单元测试：
// 1) 附件与引用预览仓（9 项/20MB 校验、单点移除、话题隔离、阻断静默丢弃、20k 字拼装）；
// 2) @ / # 三合一面板纯逻辑（键盘触发解析、/ 5 条指令回显、@ 真实运行/长命令/话题/专项、# 真实产物/提交/仓库/步骤文件）；
// 3) 上下文用量解析（真 5 段细账 / 零假百分比降级 / /compact 拼装）与真实 5 档托管权限盾牌；
// 4) EntityStore timerIds 窄索引与静态防错门禁。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { EntityStore } from '@v2/store';
import {
  composeMessageWithAttachments,
  formatFileSize,
  MAX_ATTACHMENT_BYTES,
  MAX_ATTACHMENTS,
  TopicAttachmentStore,
  validatePendingFile,
} from '../src/features/topic/composerAttachments.ts';
import {
  applyTriggerInsertion,
  AUTONOMY_MODES,
  buildAtCandidates,
  buildHashCandidates,
  buildSlashCommands,
  CONTEXT_BUCKETS,
  detectComposerTrigger,
  formatTokenCount,
  hashCandidateToAttachment,
  isDirectStopCommand,
  resolveContextUsage,
  resolveTopicAutonomyView,
} from '../src/features/topic/composerP1Logic.ts';

test('附件预览仓：校验 9 项与 20MB 上限、按话题隔离、单点移除、上传受阻绝不静默丢弃', () => {
  assert.equal(validatePendingFile({ name: 'ok.png', size: 1024 }, 0), null);
  assert.match(validatePendingFile({ name: 'empty.txt', size: 0 }, 0) ?? '', /内容为空/);
  assert.match(
    validatePendingFile({ name: 'huge.bin', size: MAX_ATTACHMENT_BYTES + 1 }, 0) ?? '',
    /超过 20 MB/,
  );
  assert.match(
    validatePendingFile({ name: 'tenth.png', size: 10 }, MAX_ATTACHMENTS) ?? '',
    /最多附带 9 项/,
  );
  assert.equal(formatFileSize(512), '512 B');
  assert.equal(formatFileSize(2048), '2 KB');
  assert.equal(formatFileSize(3 * 1024 * 1024), '3 MB');

  const attStore = new TopicAttachmentStore();
  const refItem = {
    id: 'ref:artifact:report.md',
    kind: 'ref',
    refKind: 'artifact',
    key: 'artifact:report.md',
    label: 'report.md',
    detail: '任务 #101',
    textToken: '[引用产物：report.md（任务 #101）]',
  };
  assert.equal(attStore.add('tA', refItem), true);
  // 同一 key 去重不重复添加
  assert.equal(attStore.add('tA', refItem), false);
  // 话题隔离
  assert.equal(attStore.get('tB').length, 0);
  assert.equal(attStore.get('tA').length, 1);

  // 未开放上传的本地文件：绝不悄悄丢弃，发送必须阻断并提示
  attStore.add('tA', {
    id: 'att_1',
    kind: 'file',
    name: 'shot.png',
    mime: 'image/png',
    size: 2048,
    isImage: true,
    status: 'unsupported',
    error: '直连服务暂未开放上传',
  });
  const blocked = composeMessageWithAttachments('请看截图', attStore.get('tA'));
  assert.equal(blocked.ok, false);
  assert.match(blocked.reason, /暂未开放文件上传/);

  // 单点移除不可发本地文件后，保留的引用标签可正常拼入正文发送
  attStore.remove('tA', 'att_1');
  const composed = composeMessageWithAttachments('请复核这份报告', attStore.get('tA'));
  assert.equal(composed.ok, true);
  assert.equal(composed.text, '请复核这份报告\n\n[引用产物：report.md（任务 #101）]');

  // 即使上传接口返回成功，在后端 say 支持附件字段之前仍须阻断，绝不拼 blob 编号假称送达
  attStore.add('tA', {
    id: 'att_2',
    kind: 'file',
    name: 'log.txt',
    mime: 'text/plain',
    size: 500,
    isImage: false,
    status: 'uploaded',
    blobId: 'blob_abc123',
  });
  const withBlob = composeMessageWithAttachments('请看日志', attStore.get('tA'));
  assert.equal(withBlob.ok, false);
  assert.match(withBlob.reason, /暂不支持携带本地文件附件/);

  // removeByIds 仅移除已发出的引用编号，保留发送途中新加项（防 R4 重复发送）
  attStore.remove('tA', 'att_2');
  attStore.add('tA', {
    id: 'ref:b',
    kind: 'ref',
    refKind: 'file',
    key: 'file:b.ts',
    label: 'b.ts',
    detail: '',
    textToken: '[引用文件：b.ts]',
  });
  assert.equal(attStore.removeByIds('tA', ['ref:artifact:report.md']), true);
  assert.deepEqual(
    attStore.get('tA').map((item) => item.id),
    ['ref:b'],
  );
});

test('@ / # 键盘触发器解析与 /stop 识别：避开邮箱、URL 与多段路径，精准替换光标段', () => {
  assert.deepEqual(detectComposerTrigger('@', 1), {
    tab: 'at',
    triggerChar: '@',
    query: '',
    start: 0,
    end: 1,
  });
  assert.deepEqual(detectComposerTrigger('帮我看 /comp', 9), {
    tab: 'slash',
    triggerChar: '/',
    query: 'comp',
    start: 4,
    end: 9,
  });
  assert.deepEqual(detectComposerTrigger('参考 #report', 10), {
    tab: 'hash',
    triggerChar: '#',
    query: 'report',
    start: 3,
    end: 10,
  });

  // 邮箱、网址、多段路径绝不误触发
  assert.equal(detectComposerTrigger('user@example.com', 16), null);
  assert.equal(detectComposerTrigger('https://example.com/a', 21), null);
  assert.equal(detectComposerTrigger('/web/v2/src', 11), null);

  const trigger = detectComposerTrigger('请对齐 @T33 进展', 8);
  assert.ok(trigger);
  const replaced = applyTriggerInsertion('请对齐 @T33 进展', trigger, '@T3301 ');
  assert.equal(replaced.nextText, '请对齐 @T3301  进展');
  assert.equal(replaced.nextCursor, 11);

  assert.equal(isDirectStopCommand('/stop'), true);
  assert.equal(isDirectStopCommand(' /STOP '), true);
  assert.equal(isDirectStopCommand('/停止'), true);
  assert.equal(isDirectStopCommand('/stop now'), false);
  assert.equal(isDirectStopCommand('/compact'), false);
});

test('/ 4 条真实快捷指令实时回显生效值（不含假 /compact），空闲时 /stop 自动禁用', () => {
  const idle = buildSlashCommands({
    effortValue: '高',
    effortIsPreview: false,
    modelValue: 'Claude Opus 4.6',
    modelIsPreview: false,
    harnessValue: 'Antigravity',
    harnessIsPreview: true,
    hasRunning: false,
    isStopping: false,
    canStop: false,
    runningJobId: '',
  });
  assert.deepEqual(
    idle.map((c) => c.command),
    ['/effort', '/model', '/harness', '/stop'],
  );
  assert.equal(idle.find((c) => c.id === 'effort')?.currentValue, '高');
  assert.equal(idle.find((c) => c.id === 'model')?.currentValue, 'Claude Opus 4.6');
  assert.equal(idle.find((c) => c.id === 'harness')?.currentValue, '预览 · Antigravity');
  assert.equal(idle.find((c) => c.id === 'stop')?.disabled, true);
  assert.equal(idle.find((c) => c.id === 'stop')?.currentValue, '空闲');

  const running = buildSlashCommands(
    {
      effortValue: '沿用当前',
      effortIsPreview: false,
      modelValue: '沿用当前配置',
      modelIsPreview: false,
      harnessValue: '默认 Harness',
      harnessIsPreview: false,
      hasRunning: true,
      isStopping: false,
      canStop: true,
      runningJobId: '502',
    },
    'st',
  );
  assert.equal(running.length, 1);
  assert.equal(running[0].id, 'stop');
  assert.equal(running[0].disabled, false);
  assert.equal(running[0].currentValue, '在做 #502');

  const noJobId = buildSlashCommands(
    {
      effortValue: '沿用当前',
      effortIsPreview: false,
      modelValue: '沿用当前配置',
      modelIsPreview: false,
      harnessValue: '默认 Harness',
      harnessIsPreview: false,
      hasRunning: true,
      isStopping: false,
      canStop: false,
      runningJobId: '',
    },
    'stop',
  );
  assert.equal(noJobId[0].disabled, true);
  assert.match(noJobId[0].description, /尚无有效任务号/);
});

test('@ 与 # 候选组装：严格绑定真实话题/运行中任务/长命令/产物/提交/步骤文件并剔除本机绝对路径', () => {
  const topics = [
    { id: 't1', number: 3322, title: '聊天框提效套件', tone: 'running', updated_at: 100, rev: 1 },
    { id: 't2', number: 3296, title: '聊天框核心框架', tone: 'idle', updated_at: 200, rev: 1 },
  ];
  const activeRuns = [
    {
      id: '502',
      job_id: 502,
      job_key: 'jk_502',
      topic_id: 't1',
      track: 0,
      status: 'running',
      started_at: 100,
      live_state: { stage: 'tool_running', stage_since: 95, started_at: 100, label: '跑测试' },
      rev: 1,
    },
  ];
  const timers = [
    { id: 'bg_1', kind: 'bg', title: 'npm run build:v2', status: 'running', rev: 1 },
  ];
  const projects = [
    { id: 'p1', title: 'Covey 产品与体验', mode: 'project', status: 'active', tone: 'running', pending_count: 1, running_count: 2, updated_at: 100, rev: 1 },
  ];

  const atItems = buildAtCandidates({
    currentTopicId: 't1',
    topics,
    activeRuns,
    checkpoints: [],
    timers,
    projects,
  });
  assert.equal(atItems[0].kind, 'run');
  assert.equal(atItems[0].insertText, '@T3322（任务 #502） ');
  assert.ok(atItems.some((it) => it.kind === 'timer' && it.title === 'npm run build:v2'));
  const topicItems = atItems.filter((it) => it.kind === 'topic');
  assert.equal(topicItems[0].badge, 'T3322');
  assert.equal(topicItems[0].tag, '当前');
  assert.equal(topicItems[1].badge, 'T3296');

  // # 候选：无数据时诚实返回空列表，绝不伪造文件或 diff 行数
  assert.deepEqual(
    buildHashCandidates({ topic: null, turns: [], checkpoints: [], turnSteps: [] }),
    [],
  );

  const hashItems = buildHashCandidates({
    topic: {
      ...topics[0],
      repos: [{ name: 'covey', branch: 'topic/T3322', mode: '写' }],
    },
    turns: [
      {
        id: '502',
        job_id: 502,
        job_key: 'jk_502',
        topic_id: 't1',
        track: 0,
        status: 'done',
        started_at: 100,
        artifacts: [{ key: 'a1', name: '/mnt/secret/dir/delivery-report.md', size: 4096 }],
        delivery: { commit: '4a49f6e9abcdef', verified: '71/71 通过' },
        rev: 1,
      },
    ],
    checkpoints: [
      { job_key: 'jk_502', phase: '验收完成', artifacts: ['/tmp/abs/screenshot.png'], rev: 1 },
    ],
    turnSteps: [
      {
        id: 's1',
        job_key: 'jk_502',
        step_seq: 1,
        kind: 'tool',
        status: 'ok',
        ts: 100,
        payload: { path: 'web/v2/src/features/topic/TopicComposer.tsx', title: '编辑 TopicComposer' },
        rev: 1,
      },
    ],
  });

  // 确认本机绝对路径全部降为短文件名，不泄漏绝对目录
  for (const item of hashItems) {
    assert.equal(item.title.startsWith('/'), false);
    assert.equal(item.textToken.includes('/mnt/'), false);
    assert.equal(item.textToken.includes('/tmp/'), false);
  }
  assert.ok(hashItems.some((it) => it.kind === 'artifact' && it.title === 'delivery-report.md'));
  assert.ok(hashItems.some((it) => it.kind === 'artifact' && it.title === 'screenshot.png'));
  assert.ok(hashItems.some((it) => it.kind === 'commit' && it.title === '4a49f6e9'));
  assert.ok(hashItems.some((it) => it.kind === 'repo' && it.title === 'covey'));
  assert.ok(hashItems.some((it) => it.kind === 'file' && it.title === 'web/v2/src/features/topic/TopicComposer.tsx'));

  const chip = hashCandidateToAttachment(hashItems[0]);
  assert.equal(chip.kind, 'ref');
  assert.equal(chip.label, hashItems[0].title);
});

test('上下文用量解析与 5 档托管权限盾牌：零假百分比降级、真实 5 段细账与自动推进优先级', () => {
  assert.equal(CONTEXT_BUCKETS.length, 5);
  assert.equal(formatTokenCount(850), '850');
  assert.equal(formatTokenCount(48200), '48.2k');
  assert.equal(formatTokenCount(1_250_000), '1.25M');

  // 1) 无上报数据：诚实 unavailable，pct 为 null，绝不编假百分比
  const emptyCtx = resolveContextUsage(null, []);
  assert.equal(emptyCtx.state, 'unavailable');
  assert.equal(emptyCtx.pct, null);
  assert.equal(emptyCtx.barLabel, '上下文');
  assert.equal(emptyCtx.headerText, '暂未上报');
  assert.deepEqual(emptyCtx.segments, []);

  // 2) 仅上报已用 token，无 window：诚实 used_only，不编百分比
  const usedOnly = resolveContextUsage(
    { id: 't1', title: '测试', tone: 'idle', updated_at: 1, rev: 1, session: { tokens: 32000 } },
    [],
  );
  assert.equal(usedOnly.state, 'used_only');
  assert.equal(usedOnly.pct, null);
  assert.equal(usedOnly.barLabel, '32k');

  // 3) 完整真实 token / window / 5 段细账（按 80% / 95% 真实变色）
  const fullCtx = resolveContextUsage(
    {
      id: 't1',
      title: '测试',
      tone: 'idle',
      updated_at: 1,
      rev: 1,
      session: {
        tokens: 168000,
        window: 200000,
        compactions: 2,
        breakdown: {
          estimated: true,
          items: [
            { key: 'tools', tokens: 90000, pct: 54 },
            { key: 'chat', tokens: 48000, pct: 29 },
            { key: 'system', tokens: 12000, pct: 7 },
            { key: 'rules', tokens: 10000, pct: 6 },
            { key: 'thinking', tokens: 8000, pct: 4 },
          ],
        },
      },
    },
    [],
  );
  assert.equal(fullCtx.state, 'full');
  assert.equal(fullCtx.pct, 84);
  assert.equal(fullCtx.tone, 'warn');
  assert.equal(fullCtx.barLabel, '84%');
  assert.equal(fullCtx.compactions, 2);
  assert.equal(fullCtx.segments.length, 5);
  assert.equal(fullCtx.segments[0].label, '工具与命令输出');

  // 4) 跨轮禁止混拼 used/limit（换模型后绝不拿旧轮 limit 算新轮百分比）与 limit=0 保护
  const crossTurn = resolveContextUsage(
    { id: 't1', title: '测试', tone: 'idle', updated_at: 1, rev: 1 },
    [
      { id: '1', job_key: 'j1', topic_id: 't1', track: 0, status: 'done', started_at: 1, context: { used: 150000, limit: 1000000 }, rev: 1 },
      { id: '2', job_key: 'j2', topic_id: 't1', track: 0, status: 'done', started_at: 2, context_tokens: 90000, rev: 1 },
    ],
  );
  assert.equal(crossTurn.state, 'used_only');
  assert.equal(crossTurn.pct, null);
  assert.equal(crossTurn.headerText, '90k（上限未上报）');

  const zeroLimit = resolveContextUsage(
    { id: 't1', title: '测试', tone: 'idle', updated_at: 1, rev: 1 },
    [{ id: '1', job_key: 'j1', topic_id: 't1', track: 0, status: 'done', started_at: 1, context: { used: 5000, limit: 0 }, rev: 1 }],
  );
  assert.equal(zeroLimit.state, 'used_only');
  assert.equal(zeroLimit.pct, null);

  // 真实 5 档托管权限盾牌：未下发绝不假显「跟随」，兼容旧同步协议形状，问题卡标「本卡按XX推进」
  assert.deepEqual(
    AUTONOMY_MODES.map((m) => m.id),
    ['inherit', 'manual', 'light', 'standard', 'trust'],
  );
  const unreported = resolveTopicAutonomyView(null, [], null);
  assert.equal(unreported.source, 'unreported');
  assert.equal(unreported.realMode, null);
  assert.equal(unreported.displayMode, null);
  assert.equal(unreported.shortLabel, '暂未上报');
  assert.equal(unreported.subtrayLabel, '暂未上报');
  assert.match(unreported.ariaLabel, /暂未上报/);
  assert.equal(unreported.isPreview, false);

  // 兼容旧同步协议形状：autonomy 为字符串 + effective_autonomy 含 from / words / why
  const legacyManual = resolveTopicAutonomyView(
    {
      id: 't1',
      title: '旧协议停托话题',
      tone: 'idle',
      updated_at: 1,
      rev: 1,
      autonomy: 'manual',
      effective_autonomy: {
        level: '',
        from: 'topic',
        explicit: true,
        why: '本话题已停托，等你定',
        words: '停托',
      },
    },
    [],
    null,
  );
  assert.equal(legacyManual.source, 'topic');
  assert.equal(legacyManual.realMode, 'manual');
  assert.equal(legacyManual.shortLabel, '停托');
  assert.equal(legacyManual.statusSummary, '本话题已停托，等你定');

  // 话题本身为跟随、所在专项明确停托（autonomy_scope.view 返回 level='' + explicit=true + from='project'）
  const projectManual = resolveTopicAutonomyView(
    {
      id: 't1',
      title: '跟随停托专项的话题',
      tone: 'idle',
      updated_at: 1,
      rev: 1,
      autonomy: 'inherit',
      effective_autonomy: {
        level: '',
        from: 'project',
        explicit: true,
        why: '所在专项已停托，等你定',
        words: '所在专项已停托，等你定',
      },
    },
    [],
    null,
  );
  assert.equal(projectManual.source, 'topic');
  assert.equal(projectManual.realMode, 'manual');
  assert.equal(projectManual.shortLabel, '停托');
  assert.equal(projectManual.statusSummary, '所在专项已停托，等你定');

  // 话题未下发但有带档位问题卡：只标「本卡按XX推进」，绝不冒充话题 realMode 生效中
  const fromQuestion = resolveTopicAutonomyView(
    { id: 't1', title: '测试', tone: 'waiting', custody: 'lead', updated_at: 1, rev: 1 },
    [
      {
        id: 'q1',
        token: 'tok_auto_1',
        topic_id: 't1',
        status: 'open',
        kind: 'decision',
        questions: [],
        auto_advance_level: 'light',
        auto_advance_label: '轻度托管',
        auto_advance_holdable: true,
        created_at: 1,
        rev: 1,
      },
    ],
    null,
  );
  assert.equal(fromQuestion.source, 'question');
  assert.equal(fromQuestion.realMode, null);
  assert.equal(fromQuestion.questionMode, 'light');
  assert.equal(fromQuestion.shortLabel, '本卡按轻度推进');
  assert.equal(fromQuestion.subtrayLabel, '本卡按轻度推进');
  assert.equal(fromQuestion.holdableQuestion?.token, 'tok_auto_1');
  assert.match(fromQuestion.custodyNote ?? '', /专项负责人/);

  const previewOverQuestion = resolveTopicAutonomyView(
    { id: 't1', title: '测试', tone: 'waiting', updated_at: 1, rev: 1 },
    [
      {
        id: 'q1',
        token: 'tok_auto_1',
        topic_id: 't1',
        status: 'open',
        kind: 'decision',
        questions: [],
        auto_advance_level: 'standard',
        auto_advance_label: '标准托管自动推进中',
        auto_advance_holdable: true,
        created_at: 1,
        rev: 1,
      },
    ],
    'trust',
  );
  assert.equal(previewOverQuestion.displayMode, 'trust');
  assert.equal(previewOverQuestion.isPreview, true);
  assert.equal(previewOverQuestion.subtrayLabel, '信任（预览）');
});

test('EntityStore timerIds 窄索引在 bootstrap 与增量 delta 下准确更新且零唤醒无关订阅', () => {
  const store = new EntityStore('light');
  let timerHits = 0;
  let deskHits = 0;
  store.subscribeKey('index:timers', () => {
    timerHits += 1;
  });
  store.subscribeKey('index:desk', () => {
    deskHits += 1;
  });

  store.applyBootstrap({
    generation: 'gen-tm-1',
    head_seq: 1,
    timers: [
      { id: 'tm_2', kind: 'revisit', title: '回看部署', status: 'armed', next_at: 200, rev: 1 },
      { id: 'tm_1', kind: 'bg', title: '编译脚本', status: 'running', next_at: 100, rev: 1 },
    ],
  });
  store.flush();
  assert.deepEqual(store.getTimerIds(), ['tm_1', 'tm_2']);
  assert.equal(timerHits, 1);
  const deskBefore = deskHits;

  store.applyDelta({
    t: 'delta',
    generation: 'gen-tm-1',
    seq: 2,
    entity: 'timer',
    id: 'tm_3',
    op: 'upsert',
    rev: 1,
    patch: { kind: 'bg', title: '跑单测', status: 'running', next_at: 50 },
  });
  store.flush();
  assert.deepEqual(store.getTimerIds(), ['tm_3', 'tm_1', 'tm_2']);
  assert.equal(timerHits, 2);
  assert.equal(deskHits, deskBefore);
});

test('test_p1_static_regression_guards：禁写死假数字/假 /compact/假附件拼接、禁 localStorage、TopicPage 禁订阅全局列表、手机 44px 热区齐备', () => {
  const topicDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src/features/topic');
  const files = ['composerAttachments.ts', 'composerP1Logic.ts', 'ComposerP1Panels.tsx', 'TopicComposer.tsx'];
  const stripComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
  for (const name of files) {
    const raw = fs.readFileSync(path.join(topicDir, name), 'utf8');
    const codeOnly = stripComments(raw);
    assert.doesNotMatch(codeOnly, /\blocalStorage\b/, `${name} 禁止读写 localStorage`);
    assert.doesNotMatch(codeOnly, /48\.2k|\+48\s*[−-]12/, `${name} 禁止硬编码样张假数据`);
    assert.doesNotMatch(codeOnly, /buildCompactCommandText|发送 \/compact 指令|data-compact-submit/, `${name} 禁止伪造 /compact 发送入口`);
    assert.doesNotMatch(codeOnly, /前往旧页面或飞书/, `${name} 禁止引导去不存在的手动压缩入口`);
    assert.doesNotMatch(codeOnly, /\bclearIfIdsMatch\b/, `${name} 禁止残留未使用的 clearIfIdsMatch`);
    assert.doesNotMatch(codeOnly, /\[附件：/, `${name} 禁止把 blob 编号拼进 say 正文冒充附件送达`);
    assert.doesNotMatch(raw, /真实发送 \/compact|内联 \/compact|与 \/compact 拼装/, `${name} 禁止残留旧 /compact 注释`);
  }
  const pageCode = stripComments(fs.readFileSync(path.join(topicDir, 'TopicPage.tsx'), 'utf8'));
  assert.doesNotMatch(
    pageCode,
    /\b(?:useAllTopicIds|useProjectIds|useActiveRunIds|useTimerIds)\b/,
    'TopicPage 禁止在顶层订阅全局列表（须收口到懒挂载 @ 面板）',
  );
  const cssSrc = fs.readFileSync(path.join(topicDir, 'composer.css'), 'utf8');
  assert.match(cssSrc, /\.v2-comp-icon-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(cssSrc, /\.v2-comp-ctx-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(cssSrc, /\.v2-comp-att-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
});
