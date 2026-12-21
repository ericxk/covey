// 新版专项「简报」与单事脉络单测（briefLines.ts + briefOne.ts + 视图与分层 CSS 守卫）。跑：npm run test:briefone
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import * as L from '../client/src/cv/briefLines.ts';
import * as O from '../client/src/cv/briefOne.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

const NOW = 1_765_800_000;
const HOUR = 3600;
const DAY = 86400;

const mkItem = (id, extra = {}) => ({
  id,
  criterion: `完成标准 ${id}`,
  topic: '',
  needs: [],
  evidence: '',
  gap: '',
  state: 'open',
  at: NOW - 1000,
  ...extra,
});

const mkTopic = (n, tone = 'done', extra = {}) => ({
  key: `k${n}`,
  number: n,
  title: `话题 ${n}`,
  kind: 'topic',
  project_key: 'p1',
  state: '',
  unseen: false,
  started_at: NOW - 7200 + n * 10,
  updated_at: NOW - 600 + n,
  tone,
  latest: '',
  latest_role: 'agent',
  latest_status: 'done',
  ...extra,
});

const mkAction = (id, extra = {}) => ({
  id,
  title: `动作 ${id}`,
  note: '',
  items: [],
  topics: [],
  state: 'open',
  at: NOW - 300,
  ...extra,
});

test('1. T2681 done_at 口径：dropped 且 done_at>0 历史交付归入做完了；无 done_at 的真放弃不入在推也不入做完了', () => {
  const actions = [
    // 89 个历史上做完后标 dropped 的真实交付（有 done_at）
    ...Array.from({ length: 15 }, (_, i) =>
      mkAction(`a${i + 1}`, {
        title: `24h 内历史交付 ${i + 1}`,
        state: 'dropped',
        at: NOW - (i + 1) * 1800,
        done_at: NOW - (i + 1) * 1800,
      }),
    ),
    ...Array.from({ length: 8 }, (_, i) =>
      mkAction(`a${i + 20}`, {
        title: `3 天内历史交付 ${i + 1}`,
        state: 'dropped',
        at: NOW - (26 + i * 3) * HOUR,
        done_at: NOW - (26 + i * 3) * HOUR,
      }),
    ),
    // 真放弃：标了 dropped 且无 done_at
    mkAction('a50', { title: '真放弃不做了', state: 'dropped', at: NOW - 600 }),
    // open 且条目全 dropped 且无 done_at：同样不认交付
    mkAction('a51', { title: '全放弃条目', state: 'open', items: ['c51'], at: NOW - 600 }),
    // 归档掉所有 done 条目后仍带 done_at：按 done_at 认真实交付
    mkAction('a60', { title: '条目已归档的交付', state: 'open', items: ['c1'], at: NOW - 5 * DAY, done_at: NOW - 5 * DAY }),
    // 正在推的动作
    mkAction('a99', { title: '手机端改版', state: 'open', items: ['c296'], topics: ['k2677'], at: NOW - 120 }),
  ];

  const m = L.linesOf(
    {
      key: 'p1',
      status: 'active',
      lead_topic_key: 'lead1',
      goal: '持续打磨体验',
      checklist: [
        mkItem('c51', { state: 'dropped' }),
        mkItem('c296', { title: '架构改版', state: 'open', topic: 'k2677' }),
      ],
      actions,
    },
    { topics: [mkTopic(2677, 'running', { started_at: NOW - 1200, updated_at: NOW - 60 })], questions: [] },
    NOW,
  );

  assert.equal(m.doing.length, 1);
  assert.equal(m.doing[0].id, 'a99');
  assert.equal(m.allDone.length, 24); // 15 + 8 + 1(a60)，a50/a51 被排除
  assert.equal(m.allDone.some((d) => d.id === 'a50' || d.id === 'a51'), false);
  assert.equal(m.allDone.some((d) => d.id === 'a60'), true);
  assert.deepEqual(m.windowCounts, { '24h': 15, '3d': 23, '7d': 24 });
  assert.equal(m.windowUsed, '24h');
  assert.equal(m.done.length, 15);
  assert.equal(m.stripText, '在推 1 件 · 24 小时做完 15 件');
  assert.equal(m.headSummary, '在推 1 件 · 24 小时做完 15 件');
});

test('2. 做完了时间窗口自动降档（24h → 3d → 7d → 历史兜底）与手动切档', () => {
  const mkProj = (doneAt) => ({
    key: 'p1',
    status: 'active',
    lead_topic_key: null,
    goal: '目标',
    actions: [mkAction('a1', { title: '交付 A', done_at: doneAt, at: doneAt })],
  });

  const m3d = L.linesOf(mkProj(NOW - 2 * DAY), { topics: [], questions: [] }, NOW);
  assert.equal(m3d.windowUsed, '3d');
  assert.equal(m3d.done.length, 1);
  assert.equal(m3d.doneFallbackAll, false);

  const m7d = L.linesOf(mkProj(NOW - 5 * DAY), { topics: [], questions: [] }, NOW);
  assert.equal(m7d.windowUsed, '7d');
  assert.equal(m7d.done.length, 1);
  assert.equal(m7d.doneFallbackAll, false);

  // 7 天内无数据但有更早真实交付：默认自动兜底展示历史交付，手动切 24h 时严格按 24h 过滤为 0
  const mOld = L.linesOf(mkProj(NOW - 14 * DAY), { topics: [], questions: [] }, NOW);
  assert.equal(mOld.windowUsed, '7d');
  assert.equal(mOld.doneFallbackAll, true);
  assert.equal(mOld.done.length, 1);

  const mManual = L.linesOf(mkProj(NOW - 14 * DAY), { topics: [], questions: [] }, NOW, { window: '24h' });
  assert.equal(mManual.windowUsed, '24h');
  assert.equal(mManual.doneFallbackAll, false);
  assert.equal(mManual.done.length, 0);
});

test('3. 等你板块：与看板同源、不含待负责人核对、每事只列一次、同类暂缓自动聚成 1 行', () => {
  const m = L.linesOf(
    {
      key: 'p1',
      status: 'active',
      lead_topic_key: 'lead1',
      goal: 'Bench 评测',
      checklist: [
        // 4 条同类暂缓待命项 → 聚成 1 行
        mkItem('c1', { title: '评测集 A', gap: '用户说先暂缓待命', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
        mkItem('c2', { title: '评测集 B', gap: '用户说先暂缓待命', waiting_on: 'owner', waiting_since: NOW - 4 * DAY }),
        mkItem('c3', { title: '评测集 C', gap: '先暂缓待命等通知', waiting_on: 'owner', waiting_since: NOW - 3 * DAY }),
        mkItem('c4', { title: '评测集 D', gap: '暂缓待命', waiting_on: 'owner', waiting_since: NOW - 2 * DAY }),
        // 绑定到已有问题卡的 k10 → 每事只列一次，不再另出条目行
        mkItem('c5', { title: '选方案', topic: 'k10', gap: '等你选', waiting_on: 'owner' }),
        // 待负责人核对的条目 → 绝不进等你板块
        mkItem('c6', { title: '待核对项', topic: 'k11', state: 'open' }),
      ],
      actions: [
        mkAction('a1', { title: '批评测', items: ['c1', 'c2', 'c3', 'c4'] }),
        mkAction('a2', { title: '选方案动作', items: ['c5'], topics: ['k10'] }),
        mkAction('a3', { title: '等核对动作', items: ['c6'], topics: ['k11'] }),
      ],
    },
    {
      topics: [
        mkTopic(10, 'waiting', { updated_at: NOW - 600 }),
        mkTopic(11, 'done', { updated_at: NOW - 300 }),
        mkTopic(12, 'stopped', { board: 'stopped', updated_at: NOW - 900 }),
        // 看板已划掉的旧停住（board: ''）：不算等你
        mkTopic(13, 'stopped', { board: '', updated_at: NOW - 10 * DAY }),
      ],
      questions: [
        { token: 'q10', topic_key: 'k10', state: 'open', asked_at: NOW - 600, questions: [{ question: '选方案 A 还是 B？' }] },
      ],
    },
    NOW,
  );

  // 4 条暂缓（聚合为 1 组）+ k10 问题卡（不重复 c5）+ k12 停住 = 6 个原子项，聚成 3 行（1 组 + 2 单行）
  assert.equal(m.waitingCount, 6);
  assert.equal(m.waiting.length, 3);
  const grouped = m.waiting.find((g) => g.grouped);
  assert.ok(grouped);
  assert.equal(grouped.entries.length, 4);
  assert.match(grouped.title, /暂缓待命 4 项/u);
  // 待负责人核对（a3）留在「在推」的 check 态，不出现在「等你」
  assert.equal(m.waiting.some((g) => g.title.includes('核对')), false);
  assert.equal(m.doing.find((d) => d.id === 'a3')?.status, 'check');

  // 跨不同动作的同类暂缓待命也应聚成 1 行
  const crossDefer = L.linesOf(
    {
      key: 'p2',
      status: '在做',
      lead_topic_key: null,
      goal: '评测',
      checklist: [
        mkItem('c1', { title: '细修题库', gap: '已按决定暂缓待命，需启动时告知', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
        mkItem('c2', { title: '刷新私有题集', gap: '已按决定暂缓待命，待确认后刷新', waiting_on: 'owner', waiting_since: NOW - 4 * DAY }),
        mkItem('c3', { title: '扩充新模型', gap: '按决定暂缓待命', waiting_on: 'owner', waiting_since: NOW - 3 * DAY }),
      ],
      actions: [
        mkAction('a1', { title: '推进题库细修', items: ['c1'] }),
        mkAction('a2', { title: '同步刷新私有题集', items: ['c2'] }),
        mkAction('a3', { title: '开展新模型横评', items: ['c3'] }),
      ],
    },
    { topics: [], questions: [] },
    NOW,
  );
  assert.equal(crossDefer.waitingCount, 3);
  assert.equal(crossDefer.waiting.length, 1, '跨 3 个动作的 3 条暂缓待命聚合成 1 行');
  assert.equal(crossDefer.waiting[0].grouped, true);
  assert.equal(crossDefer.waiting[0].title, '暂缓待命 3 项');
});

test('4. 在推板块：5 态排序、15 分钟并行聚步、未完成里程碑跨事前置、超 5 步折叠与多分支展开小轨', () => {
  const m = L.linesOf(
    {
      key: 'p1',
      status: 'active',
      lead_topic_key: null,
      goal: '多线推进',
      checklist: [
        mkItem('c1', { title: '手机端改版审查', state: 'open', topic: 'k1' }),
        mkItem('c2', { title: '简报定案', state: 'open', topic: 'k2', topics: ['k3'] }),
        mkItem('c3', { title: '简报重构上线', state: 'open', needs: ['c2', 'c1'] }),
        mkItem('c4', { title: '阻塞项', state: 'blocked' }),
        mkItem('c5', { title: '将要做项', state: 'open' }),
        mkItem('c6', { title: '等你项', state: 'open', waiting_on: 'owner', gap: '等确认' }),
        // 多分支汇流动作（c93 -> c94/c95/c96 -> c97）
        mkItem('c93', { title: '排查差距', state: 'done', topic: 'k93', done_at: NOW - 5000 }),
        mkItem('c94', { title: '后端契约', state: 'done', needs: ['c93'], topic: 'k94', done_at: NOW - 4000 }),
        mkItem('c95', { title: '前端卡片', state: 'done', needs: ['c93'], topic: 'k95', done_at: NOW - 3800 }),
        mkItem('c96', { title: '插件解码', state: 'done', needs: ['c93'], topic: 'k96', done_at: NOW - 3600 }),
        mkItem('c97', { title: '独立验收', state: 'done', needs: ['c94', 'c95', 'c96'], topic: 'k97', done_at: NOW - 1000 }),
      ],
      actions: [
        mkAction('a1', { title: '手机端重构', items: ['c1'], topics: ['k1'], at: NOW - 200 }),
        mkAction('a2', {
          title: '简报重构',
          items: ['c2', 'c3'],
          topics: ['k2', 'k3', 'k4', 'k5', 'k6', 'k7', 'k8', 'k999'],
          at: NOW - 100,
        }),
        mkAction('a3', { title: '卡住动作', items: ['c4'], at: NOW - 300 }),
        mkAction('a4', { title: '将要做动作', items: ['c5'], at: NOW - 400 }),
        mkAction('a5', { title: '等你动作', items: ['c6'], at: NOW - 500 }),
        mkAction('a6', {
          title: '飞书卡片 1:1 对齐',
          items: ['c93', 'c94', 'c95', 'c96', 'c97'],
          topics: ['k93', 'k94', 'k95', 'k96', 'k97'],
          done_at: NOW - 1000,
        }),
      ],
    },
    {
      topics: [
        mkTopic(1, 'running', { started_at: NOW - 3000 }),
        // k2 和 k3 相差 10 分钟（<= 15 分钟）→ 并排为同一步
        mkTopic(2, 'running', { started_at: NOW - 9000 }),
        mkTopic(3, 'running', { started_at: NOW - 8400 }),
        // k4..k8 各自相隔 30 分钟 → 构成超 5 步长链
        mkTopic(4, 'done', { started_at: NOW - 7000 }),
        mkTopic(5, 'done', { started_at: NOW - 5000 }),
        mkTopic(6, 'done', { started_at: NOW - 3000 }),
        mkTopic(7, 'done', { started_at: NOW - 1500 }),
        mkTopic(8, 'done', { started_at: NOW - 300 }),
        mkTopic(93, 'done', { started_at: NOW - 6000 }),
        mkTopic(94, 'done', { started_at: NOW - 4500 }),
        mkTopic(95, 'done', { started_at: NOW - 4400 }),
        mkTopic(96, 'done', { started_at: NOW - 4300 }),
        mkTopic(97, 'done', { started_at: NOW - 1200 }),
      ],
      questions: [],
    },
    NOW,
    {
      // k999 通过 catalog 补全，不出 T?
      catalog: [{ key: 'k999', number: 999, title: '30 天前老话题', project_key: 'p1', at: NOW - 40 * DAY, essence: '老结论' }],
    },
  );

  // 排序严格按 owner → stuck → doing → check → next
  assert.deepEqual(
    m.doing.map((d) => d.status),
    ['owner', 'stuck', 'doing', 'doing', 'next'],
  );

  const briefLine = m.doing.find((d) => d.id === 'a2');
  assert.ok(briefLine);
  // k999 从 catalog 补全为 archived 节点，无悬空计数
  assert.equal(briefLine.olderTopicCount, 0);
  assert.equal(briefLine.topics.some((t) => t.number === 999 && t.archived), true);
  // k2 与 k3 并行并排在同一步
  const parStep = briefLine.steps.find((s) => s.kind === 'topics' && s.nodes.length === 2);
  assert.ok(parStep);
  assert.deepEqual(parStep.nodes.map((n) => n.number), [2, 3]);
  // 跨事前置：c3 等 a1 的 c1「手机端改版审查」
  assert.equal(briefLine.crossDeps.length, 1);
  assert.deepEqual(briefLine.crossDeps[0], {
    itemId: 'c1',
    itemName: '手机端改版审查',
    actionId: 'a1',
    actionTitle: '手机端重构',
  });
  // 超 5 步折叠：首 1 + hidden + 末 3
  assert.equal(briefLine.chain.collapsed, true);
  assert.equal(briefLine.chain.head.length, 1);
  assert.equal(briefLine.chain.tail.length, 3);
  assert.equal(briefLine.chain.head.length + briefLine.chain.hiddenCount + briefLine.chain.tail.length, briefLine.steps.length);

  // 多分支单事展开小轨：c93(0) -> c94/c95/c96(1) -> c97(2)
  const branchDone = m.allDone.find((d) => d.id === 'a6');
  assert.ok(branchDone);
  assert.equal(branchDone.detailGraph.hasBranches, true);
  assert.deepEqual(
    branchDone.detailGraph.layers.map((l) => l.nodes.map((n) => n.id)),
    [['c93'], ['c94', 'c95', 'c96'], ['c97']],
  );
});

test('5. 5 类专项自适应：纯空、零检查表已完成、过滤聊天截图的正式报告前 5 与近期决定前 5', () => {
  // 纯空专项
  const empty = L.linesOf({ key: 'p0', status: 'active', lead_topic_key: null, goal: '' }, { topics: [], questions: [] }, NOW);
  assert.equal(empty.emptyProject, true);
  assert.equal(empty.headSummary, '还没开始');

  // 零检查表但已收尾（11 个话题）→ 绝不误报“还没开始”
  const zeroClTopics = Array.from({ length: 11 }, (_, i) => mkTopic(i + 1, 'done', { updated_at: NOW - (i + 1) * DAY }));
  const zeroCl = L.linesOf(
    { key: 'p1', status: '做完', lead_topic_key: null, goal: '评审改动上线' },
    { topics: zeroClTopics, questions: [] },
    NOW,
  );
  assert.equal(zeroCl.emptyProject, false);
  assert.equal(zeroCl.ended, true);
  assert.equal(zeroCl.unstructured, true);
  assert.equal(zeroCl.allDone.length, 11);
  assert.equal(zeroCl.headSummary, '已收尾 · 共做完 11 件');

  // 正式报告过滤聊天截图 + 近期决定倒序取前 5
  const lib = [
    { name: 'web-fe3949a5e5f9b8a5-截图-154313.png', kind: 'image', at: NOW - 10 },
    { name: 'screenshot-01.png', kind: 'image', at: NOW - 20 },
    { name: '简报重构架构方案.md', kind: 'file', at: NOW - 30, topic_number: 1 },
    { name: '线上压测复盘报告.pdf', kind: 'file', at: NOW - 40 },
    { name: '交付', kind: 'link', link: 'https://example.com/doc', at: NOW - 50, topic_number: 2 },
    { name: '设计评审纪要.md', kind: 'file', at: NOW - 60 },
    { name: '接口契约清单.md', kind: 'file', at: NOW - 70 },
    { name: '较早的第 6 份报告.md', kind: 'file', at: NOW - 80 },
  ];
  const decisions = Array.from({ length: 8 }, (_, i) => ({ id: `d${i + 1}`, at: NOW - (10 - i) * 100, kind: 'note', text: `决定 ${i + 1}` }));
  const del = L.linesOf(
    { key: 'p1', status: 'active', lead_topic_key: null, goal: '目标', library: lib, decisions },
    { topics: [], questions: [] },
    NOW,
  );
  assert.equal(del.deliverables.screenshots.length, 2);
  assert.equal(del.deliverables.topReports.length, 5);
  assert.equal(del.deliverables.topReports.some((f) => f.name.includes('截图')), false);
  assert.deepEqual(del.decisions.map((d) => d.id), ['d8', 'd7', 'd6', 'd5', 'd4']);
});

test('6. briefOne 共享辅助：目标单行全文展开、耗时格式与纯文本预览', () => {
  assert.deepEqual(O.briefGoalToggle({ hasBg: true, goalOverflow: false, open: false }), { show: true, label: '全文与背景' });
  assert.deepEqual(O.briefGoalToggle({ hasBg: true, goalOverflow: false, open: true }), { show: true, label: '收起' });
  assert.deepEqual(O.briefGoalToggle({ hasBg: false, goalOverflow: true, open: false }), { show: true, label: '全文' });
  assert.deepEqual(O.briefGoalToggle({ hasBg: false, goalOverflow: false, open: false }), { show: false, label: '' });
  assert.equal(O.cleanGoalText('目标：把简报重做'), '把简报重做');
  assert.equal(O.waited(3600 * 3 + 120), '3 小时 2 分');
  assert.equal(O.plainPreview('## 标题\n**加粗** `code` [链接](https://a.b)'), '标题 加粗 code 链接');
});

test('7. 重构结构与分层样式红线：已删旧脉络与右栏、单主轴 <= 960px、零裸 hex/rgb、零彩色左竖条、全进 @layer', () => {
  // 3 个旧文件必须彻底删除
  assert.equal(existsSync(join(CV, 'BriefFlow.tsx')), false, 'BriefFlow.tsx 须删除');
  assert.equal(existsSync(join(CV, 'briefLinks.ts')), false, 'briefLinks.ts 须删除');
  assert.equal(existsSync(join(CV, 'm', 'project-brief.css')), false, 'm/project-brief.css 须删除');

  const brief = readCv('ProjectBriefOne.tsx');
  const lines = readCv('BriefLines.tsx');
  for (const gone of ['LeadPanel', 'useSay', '<textarea', '负责人 · 空闲', 'className="bo-foot"', 'brief-resources-rail', 'brief-jump-resources', '检查项 ', 'brief-assign-btn']) {
    assert.equal(brief.includes(gone), false, `ProjectBriefOne 不得残留 ${gone}`);
  }
  assert.match(brief, /\{desktop \? \(\s*<div className="bo-head-acts">/u, '头部操作钮仅桌面展示，手机端不与三段页签重复');
  for (const token of [
    'data-testid="brief-header"',
    'data-testid="brief-status-line"',
    'data-testid="brief-loading-skeleton"',
    'data-testid="brief-all-topics-btn"',
    'data-testid="brief-bg-toggle"',
    'data-testid="brief-footer"',
    'data-testid="brief-footer-topics"',
    'data-testid="brief-footer-files"',
    'data-testid="brief-footer-history"',
  ]) {
    assert.ok(brief.includes(token), `ProjectBriefOne 须包含 ${token}`);
  }
  for (const token of [
    'data-testid="brief-waiting-section"',
    'data-testid="brief-doing-section"',
    'data-testid="brief-doing-waiting-fold"',
    'data-testid="brief-done-section"',
    'data-testid="brief-desktop-chain"',
    'data-testid="brief-mobile-metro"',
    'data-testid="brief-detail-minirail"',
    'data-testid="brief-cross-dep"',
    '个话题未加载',
    '另有 ${r.count} 步',
    'className="bl-dtno is-static mono short"',
  ]) {
    assert.ok(lines.includes(token), `BriefLines 须包含 ${token}`);
  }

  for (const cssFile of ['briefone.css', 'project-page.css']) {
    const css = readCv(cssFile);
    const body = css.replace(/\/\*[\s\S]*?\*\//gu, '');
    assert.doesNotMatch(body, /#[0-9a-fA-F]{3,8}\b/u, `${cssFile} 禁写裸 hex`);
    assert.doesNotMatch(body, /\brgba?\(/iu, `${cssFile} 禁写 rgb()/rgba()`);
    assert.doesNotMatch(body, /border-left:\s*[2-9]px/u, `${cssFile} 禁写 >=2px 彩色左竖条`);
    assert.doesNotMatch(body, /@media\s*\(max-width:\s*767px\)/u, `${cssFile} 禁写 767px 媒体查询（统一 .cv.m 与容器查询）`);
    assert.doesNotMatch(body, /(?<![a-z-])color\s*:\s*var\(--ui-brand\)/u, `${cssFile} 文字色须改用 --ui-brand-ink，不得误用按钮底色 --ui-brand`);
    const root = postcss.parse(css);
    let unlayered = 0;
    root.nodes.forEach((node) => {
      if (node.type === 'rule') unlayered += 1;
      if (node.type === 'atrule' && node.name !== 'layer' && node.name !== 'keyframes' && node.name !== 'media') unlayered += 1;
    });
    assert.equal(unlayered, 0, `${cssFile} 顶层规则必须全部进 @layer`);
  }

  const briefCss = readCv('briefone.css');
  assert.match(briefCss, /max-width:\s*960px/u, '桌面单主轴 <= 960px');
  assert.match(briefCss, /\.cv\.m \.bl-mnode\s*\{[^}]*min-height:\s*48px/u, '手机地铁纵轨热区 >= 48px');
  assert.match(briefCss, /\.cv\.m \.bl-empty-card \.btn\s*\{[^}]*min-height:\s*var\(--hit\)/u, '空专项手机引导钮 >= 44px');
});

test('8. 缺开工时刻排序防错（P1-1 + P2-11）：不退回 updated_at/row.at、不误并排、同一步按编号升序、Sheet 与串同序', () => {
  // 场景 A：两个缺 started_at 的话题，编号小但最后活动更晚（如实现 T2677 最后活动晚于审查 T2680），必须仍按 T2677 -> T2680 串行排，且绝不因 updated_at 相近误并排
  const noStart = L.linesOf(
    {
      key: 'p1',
      status: '在做',
      lead_topic_key: null,
      goal: '重构',
      actions: [
        mkAction('a1', { title: '实现与审查', topics: ['k2680', 'k2677'], done_at: NOW - 100 }),
      ],
    },
    {
      topics: [
        mkTopic(2677, 'done', { started_at: 0, updated_at: NOW - 100 }),
        mkTopic(2680, 'done', { started_at: 0, updated_at: NOW - 130 }),
      ],
      questions: [],
    },
    NOW,
  );
  assert.equal(noStart.allDone.length, 1);
  assert.equal(noStart.allDone[0].steps.length, 2, '缺 started_at 且 updated_at 仅差 30 秒绝不误并排');
  assert.deepEqual(
    noStart.allDone[0].steps.map((s) => s.nodes.map((n) => (n.kind === 'topic' ? n.number : null))),
    [[2677], [2680]],
    '缺 started_at 按话题编号升序排（实现在前、审查在后）',
  );

  // 场景 B：老索引行（row.at 相近）+ 近 30 天带 started_at 话题混排（含 3 路并行乱序开工），校验同一步按编号升序且 line.topics 与脉络串完全同序
  const mixed = L.linesOf(
    {
      key: 'p1',
      status: '在做',
      lead_topic_key: null,
      goal: '混排',
      checklist: [mkItem('c1', { state: 'open' })],
      actions: [
        mkAction('a1', {
          title: '跨月长动作',
          items: ['c1'],
          topics: ['k_old_2', 'k_old_1', 'k2573', 'k2563', 'k2561', 'k2687'],
        }),
      ],
    },
    {
      topics: [
        mkTopic(2573, 'done', { started_at: NOW - 3600, updated_at: NOW - 3000 }),
        mkTopic(2563, 'done', { started_at: NOW - 3590, updated_at: NOW - 3100 }),
        mkTopic(2561, 'done', { started_at: NOW - 3580, updated_at: NOW - 3200 }),
        mkTopic(2687, 'running', { started_at: NOW - 100, updated_at: NOW - 10 }),
      ],
      questions: [],
    },
    NOW,
    {
      catalog: [
        { key: 'k_old_1', number: 1805, title: '更早启动', project_key: 'p1', at: NOW - 500, essence: '' },
        { key: 'k_old_2', number: 1806, title: '更早二步', project_key: 'p1', at: NOW - 490, essence: '' },
      ],
    },
  );
  const line = mixed.doing[0];
  const topicSteps = line.steps.filter((s) => s.kind === 'topics');
  assert.deepEqual(
    topicSteps.map((s) => s.nodes.map((n) => (n.kind === 'topic' ? n.number : null))),
    [[1805], [1806], [2561, 2563, 2573], [2687]],
    '索引行不因 row.at 晚于近 30 天话题或彼此差 10 秒而排后或误并排；同一步 3 路并行按编号升序',
  );
  assert.deepEqual(
    line.topics.map((t) => t.number),
    [1805, 1806, 2561, 2563, 2573, 2687],
    'Sheet 关联话题顺序与脉络串完全一致',
  );
});

test('9. 精简快照加载防闪错数（P1-2）+ 头部时间窗对齐（P2-1）+ 等你/在推去重折叠（P2-3）', () => {
  // P1-2：精简快照缺 actions/checklist 且 detailPending=true 时绝不走零动作退路把 30 个话题误报成“做完了 30 件”
  const compactTopics = Array.from({ length: 12 }, (_, i) =>
    mkTopic(2600 + i, 'done', { started_at: NOW - 2000 + i * 10, updated_at: NOW - 100 }),
  );
  const pending = L.linesOf(
    { key: 'p1', status: '在做', lead_topic_key: null, goal: '长专项' },
    { topics: compactTopics, questions: [] },
    NOW,
    { detailPending: true },
  );
  assert.equal(pending.loading, true);
  assert.equal(pending.unstructured, false);
  assert.equal(pending.allDone.length, 0);
  assert.equal(pending.doing.length, 0);
  assert.equal(pending.waitingCount, 0);
  assert.equal(pending.headSummary, '');
  assert.equal(pending.stripText, '');

  // P2-1 + P2-3：个人 Bench 场景（4 条暂缓跨 3 个动作 + 5 件近 7 天交付，24h 为 0）
  const bench = L.linesOf(
    {
      key: 'bench',
      status: '在做',
      lead_topic_key: null,
      goal: '个人评测',
      checklist: [
        mkItem('c1', { title: '题库细修', gap: '已按决定暂缓待命', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
        mkItem('c2', { title: '刷新题集', gap: '已按决定暂缓待命', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
        mkItem('c3', { title: '扩充模型', gap: '暂缓待命', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
        mkItem('c4', { title: '扩充题库', gap: '暂缓待命', waiting_on: 'owner', waiting_since: NOW - 5 * DAY }),
      ],
      actions: [
        mkAction('a1', { title: '推进题库细修', items: ['c1'] }),
        mkAction('a2', { title: '刷新私有题集', items: ['c2'] }),
        mkAction('a3', { title: '开展新模型横评', items: ['c3', 'c4'] }),
        mkAction('a4', { title: '近期交付 1', done_at: NOW - 4 * DAY }),
        mkAction('a5', { title: '近期交付 2', done_at: NOW - 5 * DAY }),
      ],
    },
    { topics: [], questions: [] },
    NOW,
  );
  assert.equal(bench.waitingCount, 4);
  assert.equal(bench.waiting.length, 1, '4 条暂缓聚合为 1 行');
  assert.equal(bench.doing.length, 3);
  assert.equal(bench.doing.every((d) => d.surfacedInWaiting), true, '3 个纯等待动作标记 surfacedInWaiting，在推区折叠不重复画卡');
  assert.equal(bench.activeDoingCount, 0);
  assert.equal(bench.windowUsed, '7d');
  assert.equal(bench.headSummary, '等你 4 · 近 7 天做完 2 件', '头部跟随 7 天自动降档且省去 0 分段');
  assert.equal(bench.stripText, '等你 4 · 近 7 天做完 2 件');
});

test('10. 脉络图定位、右缘缓冲与深浅色合并角标高对比度守卫', () => {
  const briefSrc = readCv('ProjectBriefOne.tsx');
  assert.match(briefSrc, /jumpToElement\(TIMELINE_ID,\s*false,\s*'start'\)/u, '#bo-timeline 锚点跳转须顶对齐');
  assert.match(briefSrc, /jumpToElement\(TIMELINE_ID,\s*true,\s*'start'\)/u, '点击展开历史与用量须顶对齐');

  const declsOf = (cssText, sel) => {
    const out = new Map();
    postcss.parse(cssText).walkRules((r) => {
      if (r.selectors.some((s) => s.trim() === sel)) r.walkDecls((d) => out.set(d.prop, d.value));
    });
    return out;
  };
  const briefCss = readCv('briefone.css');
  assert.ok(declsOf(briefCss, '.cv .bo-tl').get('scroll-margin-top'), '桌面端 .bo-tl 须声明 scroll-margin-top');
  assert.match(declsOf(briefCss, '.cv.m .bo-tl').get('scroll-margin-top') ?? '', /--hit/u, '手机端 .bo-tl 须按页签高度预留 scroll-margin-top');
  const mobileBody = declsOf(briefCss, '.cv.m .rtl-body');
  assert.equal(mobileBody.get('--smw'), 'var(--sp-3)', '手机端时间轴右缘须保留 12px 缓冲避免圆点与现在竖线裁切');

  const compatCss = readCv('secondary-compat.css');
  const okDark = declsOf(compatCss, '.cv .rtl-ok');
  const okLight = declsOf(compatCss, '.cv.light .rtl-ok');
  assert.equal(okDark.get('background'), 'var(--ui-ok)');
  assert.equal(okDark.get('color'), 'var(--ui-pri-fg)', '深色模式绿标配深墨色文字，确保对比度 >= 4.5');
  assert.equal(okLight.get('background'), 'var(--ui-ok-ink)', '浅色模式绿标改用更深绿底配白字，确保对比度 >= 4.5');
  assert.equal(okLight.get('color'), 'var(--ui-brand-fg)');
});

test('11. 核心主线置顶区：断档的最先、断得久的在前；在跑、暂停、等你不算断档；遗留话题认出 T 号；头部先说主线断档；收尾了不画', () => {
  const facts = (extra = {}) => ({ running: 0, last_at: NOW - 3 * HOUR, stall_at: NOW - HOUR, leftovers: [], ...extra });
  const main = (id, extra = {}, m = {}) => mkAction(id, { title: `主线 ${id}`, track: 'mainline', next_step: `下一步 ${id}`, mainline: facts(m), ...extra });
  const p = {
    key: 'p1',
    status: '在做',
    lead_topic_key: null,
    goal: '长期专项',
    checklist: [],
    actions: [
      main('a1', {}, { running: 2, last_at: NOW, stall_at: 0 }),
      main('a2', { paused_reason: '等月底对账' }, { stall_at: 0 }),
      main('a3', {}, { last_at: NOW - 5 * HOUR, stall_at: NOW - 3 * HOUR, leftovers: [{ topic: 'k41', kind: 'undeployed', at: NOW - 4 * HOUR }, { topic: 'k99', kind: 'ended', at: NOW - 5 * HOUR }] }),
      main('a4', { next_step: '' }),
      main('a5', {}, { stall_at: 0 }),
      main('a6', {}, { last_at: NOW - HOUR, stall_at: NOW + HOUR }),
      mkAction('a7', { title: '普通动作' }),
      main('a8', { state: 'dropped' }),
      mkAction('a9', { title: '做完的主线', track: 'mainline', done_at: NOW - DAY }),
    ],
  };
  const model = L.linesOf(p, { topics: [mkTopic(41, 'done')], questions: [] }, NOW);
  assert.deepEqual(model.mainline.map((r) => [r.id, r.tone]), [
    ['a3', 'stalled'], ['a4', 'stalled'], ['a5', 'owner'], ['a1', 'running'], ['a6', 'quiet'], ['a2', 'paused'],
  ]);
  assert.equal(model.mainlineStalled, 2);
  const [a3, a4] = model.mainline;
  assert.equal(a3.stalledFor, 5 * HOUR, '断档从上次推进算起');
  assert.equal(a4.nextStep, '');
  assert.deepEqual(a3.leftovers.map((l) => [l.key, l.kind, l.node?.number ?? null]), [['k41', 'undeployed', 41], ['k99', 'ended', null]]);
  assert.equal(model.mainline.find((r) => r.id === 'a2').paused, '等月底对账');
  assert.match(model.headSummary, /^主线断档 2 · /u);
  assert.equal(model.stripText.startsWith('主线断档 2'), true);
  assert.deepEqual(L.MAINLINE_LEFT_WORD, { undeployed: '有提交没部署', ended: '结束后没人接' });

  // 推送之后到点：stall_at 一过就算断档，不等下一次推送
  const later = L.mainlineRows([main('a6', {}, { last_at: NOW - HOUR, stall_at: NOW + HOUR })], NOW + HOUR);
  assert.equal(later[0].tone, 'stalled');
  assert.equal(later[0].stalledFor, 2 * HOUR);

  // 没有主线、收尾了、详情没到：置顶区一行不画，头部照旧
  const none = L.linesOf({ ...p, actions: [mkAction('a1')] }, { topics: [], questions: [] }, NOW);
  assert.deepEqual(none.mainline, []);
  assert.equal(none.headSummary.includes('主线'), false);
  assert.deepEqual(L.linesOf({ ...p, status: '做完' }, { topics: [], questions: [] }, NOW).mainline, []);
  assert.deepEqual(L.linesOf({ key: 'p1', status: '在做', lead_topic_key: null, goal: '' }, { topics: [], questions: [] }, NOW, { detailPending: true }).mainline, []);

  const lines = readCv('BriefLines.tsx');
  for (const token of ['data-testid="brief-mainline-section"', 'data-testid="brief-mainline-row"', 'data-testid="brief-mainline-nudge"', '让负责人补派']) {
    assert.ok(lines.includes(token), `BriefLines 须包含 ${token}`);
  }
  const brief = readCv('ProjectBriefOne.tsx');
  assert.ok(brief.indexOf('<MainlineSection') < brief.indexOf('<WaitingSection'), '核心主线置顶，在「等你」之前');
  assert.match(readCv('briefone.css'), /\.cv\.m \.bl-ml-title\s*\{[^}]*min-height:\s*var\(--hit\)/u, '手机上主线名字的点击区 >= 44px');
});

test('12. 核心主线复审：等你态的主线点名字要先展开「在推」里的等你折叠；只有主线断档时头部圆点是红的', () => {
  const HOUR = 3600;
  const facts = (extra = {}) => ({ running: 0, last_at: NOW - 3 * HOUR, stall_at: NOW - HOUR, leftovers: [], ...extra });
  const p = {
    key: 'p1',
    status: '在做',
    lead_topic_key: null,
    goal: '长期专项',
    checklist: [mkItem('c1', { title: '登录页上线', gap: '定登录后跳到哪', waiting_on: 'owner' })],
    actions: [
      mkAction('a1', { title: '登录页上线', items: ['c1'], track: 'mainline', next_step: '等你定跳转', mainline: facts({ stall_at: 0 }) }),
      mkAction('a2', { title: '注册重构', track: 'mainline', next_step: '补派合入', mainline: facts() }),
    ],
  };
  const model = L.linesOf(p, { topics: [], questions: [] }, NOW);
  assert.deepEqual(model.mainline.map((r) => [r.id, r.tone]), [['a2', 'stalled'], ['a1', 'owner']]);
  assert.equal(model.doing.find((d) => d.id === 'a1').surfacedInWaiting, true, 'a1 只在「等你」露面，在推里收进折叠');
  assert.equal(L.inWaitingFold(model.doing, 'a1'), true, '跳到 a1 要先展开折叠');
  assert.equal(L.inWaitingFold(model.doing, 'a2'), false);
  assert.equal(L.inWaitingFold(model.doing, 'a9'), false);
  const lines = readCv('BriefLines.tsx');
  assert.match(lines, /inWaitingFold\(doing, highlightedId\)/u, '在推区按跳转目标展开等你折叠');

  // 只有主线断档（没有等你、没有卡住）：头部和直达条的圆点照「卡住」标红
  const stalledOnly = L.linesOf({ ...p, checklist: [], actions: [p.actions[1], mkAction('a3', { title: '小修' })] }, { topics: [], questions: [] }, NOW);
  assert.equal(stalledOnly.mainlineStalled, 1);
  assert.equal(stalledOnly.waitingCount, 0);
  assert.equal(stalledOnly.hold, 'stop');
});
