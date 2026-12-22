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
  buildCompactCommandText,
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

  // 已真实上传成功的 blob 正常拼入正文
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
  const withBlob = composeMessageWithAttachments('', attStore.get('tA'));
  assert.equal(withBlob.ok, true);
  assert.match(withBlob.text, /\[附件：log\.txt（blob:blob_abc123）\]/);

  // clearIfIdsMatch 只在清单一致时清空，防止发送途中新加附件被误清
  assert.equal(attStore.clearIfIdsMatch('tA', ['ref:artifact:report.md']), false);
  assert.equal(attStore.clearIfIdsMatch('tA', ['ref:artifact:report.md', 'att_2']), true);
  assert.equal(attStore.get('tA').length, 0);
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

test('/ 5 条快捷指令实时回显生效值，空闲时 /stop 自动禁用', () => {
  const idle = buildSlashCommands({
    effortValue: '高',
    effortIsPreview: false,
    modelValue: 'Claude Opus 4.6',
    modelIsPreview: false,
    harnessValue: 'Antigravity',
    harnessIsPreview: true,
    contextValue: '暂未上报',
    hasRunning: false,
    isStopping: false,
    canStop: false,
    runningJobId: '',
  });
  assert.deepEqual(
    idle.map((c) => c.command),
    ['/effort', '/model', '/harness', '/compact', '/stop'],
  );
  assert.equal(idle.find((c) => c.id === 'effort')?.currentValue, '高');
  assert.equal(idle.find((c) => c.id === 'model')?.currentValue, 'Claude Opus 4.6');
  assert.equal(idle.find((c) => c.id === 'harness')?.currentValue, '预览 · Antigravity');
  assert.equal(idle.find((c) => c.id === 'compact')?.currentValue, '暂未上报');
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
      contextValue: '62%',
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

  // /compact 文本拼装
  assert.equal(buildCompactCommandText(''), '/compact');
  assert.equal(buildCompactCommandText('  保留架构结论\n和报错栈  '), '/compact 保留架构结论 和报错栈');

  // 真实 5 档托管权限盾牌：topic > question > unreported
  assert.deepEqual(
    AUTONOMY_MODES.map((m) => m.id),
    ['inherit', 'manual', 'light', 'standard', 'trust'],
  );
  const unreported = resolveTopicAutonomyView(null, [], null);
  assert.equal(unreported.source, 'unreported');
  assert.equal(unreported.realMode, 'inherit');
  assert.equal(unreported.isPreview, false);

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
        auto_advance_level: 'standard',
        auto_advance_label: '标准托管自动推进中',
        auto_advance_holdable: true,
        created_at: 1,
        rev: 1,
      },
    ],
    'trust',
  );
  assert.equal(fromQuestion.source, 'question');
  assert.equal(fromQuestion.realMode, 'standard');
  assert.equal(fromQuestion.displayMode, 'trust');
  assert.equal(fromQuestion.isPreview, true);
  assert.equal(fromQuestion.holdableQuestion?.token, 'tok_auto_1');
  assert.match(fromQuestion.custodyNote ?? '', /专项负责人/);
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

test('P1 静态防错门禁：禁写死假上下文/假 diff 数字、禁 localStorage、手机端 44px 触控热区齐备', () => {
  const topicDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src/features/topic');
  const files = ['composerAttachments.ts', 'composerP1Logic.ts', 'ComposerP1Panels.tsx', 'TopicComposer.tsx'];
  const stripComments = (text) => text.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
  for (const name of files) {
    const codeOnly = stripComments(fs.readFileSync(path.join(topicDir, name), 'utf8'));
    assert.doesNotMatch(codeOnly, /\blocalStorage\b/, `${name} 禁止读写 localStorage`);
    assert.doesNotMatch(codeOnly, /48\.2k|\+48\s*[−-]12/, `${name} 禁止硬编码样张假数据`);
  }
  const cssSrc = fs.readFileSync(path.join(topicDir, 'composer.css'), 'utf8');
  assert.match(cssSrc, /\.v2-comp-icon-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(cssSrc, /\.v2-comp-ctx-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
  assert.match(cssSrc, /\.v2-comp-att-btn\s*\{[^}]*width:\s*44px;\s*height:\s*44px;/);
});
