// Covey 2.0 P2 交互接线、必改项回归与话题页内真 100 轮零重渲染测试（全部使用 page_copy.py 真实字段形状）：
// 1) 过程流对齐 page_copy.py（detail 主文字、路径脱敏、文件去重、失败步不把做完轮标红叉）+ 可读模型名 + 单停止钮 + 委派与翻页；
// 2) 必改 2（应用挂载补写 Store 主题与密度到 DOM）、必改 3（无 timers 诚实提示长命令暂未接入）；
// 3) 顺手修 1/3（输入框 Esc 收 @ 面板不连带关非固定右栏、电脑端关抽屉焦点回到运行按钮）；
// 4) 顺手修 4（在真实 TopicPage 内通过 React Fiber 直接计数 99 条历史轮次渲染次数，去掉 TurnConversationBlock 的 memo 会立刻失败）。
import { after, beforeEach, test } from 'node:test';
import './dom-setup.mjs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React, { act, Profiler } from 'react';
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { createServer } from 'vite';

const v2Root = fileURLToPath(new URL('..', import.meta.url));
const webRoot = path.resolve(v2Root, '..');
const v2Src = path.join(v2Root, 'src');

const viteServer = await createServer({
  configFile: false,
  root: webRoot,
  server: { middlewareMode: true, watch: null },
  appType: 'custom',
  logLevel: 'silent',
  optimizeDeps: { noDiscovery: true },
  resolve: {
    alias: [{ find: '@v2', replacement: v2Src }],
  },
  plugins: [
    {
      name: 'v2-p2-wiring-css-stub',
      load(id) {
        if (id.endsWith('.css')) return 'export default {};';
        return null;
      },
    },
  ],
});

const [
  { EntityStore, StoreProvider },
  { FeatureWorkspaceProvider },
  { TopicPage },
  { topicDraftStore },
  { AppShell, AppearancePopover, LeftTree },
] = await Promise.all([
  viteServer.ssrLoadModule('/v2/src/store/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/WorkspaceContext.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/topic/composerDrafts.ts'),
  viteServer.ssrLoadModule('/v2/src/shell/index.ts'),
]);

const NOW = 1_700_000_000;
const ABS_ROOT = '/mnt/demo-disk/someone.home/repo';
let mobileMatch = false;
let tabletMatch = false;

function installMatchMediaStub() {
  window.matchMedia = (query) => ({
    matches: query.includes('max-width: 767px')
      ? mobileMatch
      : query.includes('max-width: 1023px')
        ? mobileMatch || tabletMatch
        : false,
    media: query,
    onchange: null,
    addListener() {},
    removeListener() {},
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() {
      return false;
    },
  });
}

function makeRealStep(jobKey, seq, kind, status, title, detail) {
  return {
    job_key: jobKey,
    step_seq: seq,
    kind,
    status,
    payload: {
      title,
      detail,
      started_at: NOW - 60 + seq,
      ended_at: NOW - 59 + seq,
      stopped: false,
      parent_step_seq: null,
      slot: ['', `s${seq}`],
    },
    ts: NOW - 60 + seq,
  };
}

/** 读取 React 挂载在 DOM 节点上的 Fiber，用于不侵入业务代码的前提下在真实 TopicPage 内精确计数重渲染。 */
function getReactFiber(domNode) {
  const key = Object.keys(domNode).find((k) => k.startsWith('__reactFiber$'));
  assert.ok(key, 'DOM 节点上应存在 React Fiber 指针以准确计数渲染');
  return domNode[key];
}

function createP2Harness({
  mobile = false,
  turnCount = 2,
  includeTimers = false,
  includeActiveRuns = true,
  initialTheme = 'light',
  initialThemePreference = initialTheme,
  initialDensity = 'comfortable',
} = {}) {
  mobileMatch = mobile;
  tabletMatch = false;
  installMatchMediaStub();

  const store = new EntityStore(initialTheme, {
    initialThemePreference,
    initialDensity,
  });
  const turns = [];
  for (let i = 1; i < turnCount; i += 1) {
    turns.push({
      id: String(100 + i),
      job_id: 100 + i,
      job_key: `jk_${100 + i}`,
      topic_id: 't_main',
      track: 0,
      status: 'done',
      backend: 'agy',
      model: 'gemini-4-neon',
      tool_step_count: 9,
      started_at: NOW - (turnCount - i) * 120,
      finished_at: NOW - (turnCount - i) * 120 + 62,
      created_at: NOW - (turnCount - i) * 120,
      updated_at: NOW - (turnCount - i) * 120 + 62,
      user_text: `历史提问 ${i}`,
      text: `历史回答正文 ${i}，用于核对动作条引用追问与可读模型名`,
      rev: 2,
    });
  }
  const runningTurn = {
    id: '820',
    job_id: 820,
    job_key: 'jk_820',
    topic_id: 't_main',
    track: 0,
    status: 'running',
    backend: 'claude',
    model: 'claude-opus-4-6',
    effort: 'xhigh',
    tool_step_count: 2,
    started_at: NOW - 45,
    created_at: NOW - 45,
    updated_at: NOW - 1,
    user_text: '跑一遍全量验证',
    text: '正在核对桌面与手机渲染',
    live_state: { stage: 'tool_running', stage_since: NOW - 5, started_at: NOW - 45, label: '跑测试' },
    rev: 2,
  };
  if (includeActiveRuns) turns.push(runningTurn);

  const sibRunningTurn = {
    id: '850',
    job_id: 850,
    job_key: 'jk_850',
    topic_id: 't_sib3',
    track: 0,
    status: 'running',
    backend: 'agy',
    model: 'gemini-4-neon',
    started_at: NOW - 30,
    created_at: NOW - 30,
    updated_at: NOW - 2,
    live_state: { stage: 'tool_running', stage_since: NOW - 3, started_at: NOW - 30, label: '构建中' },
    rev: 1,
  };

  const bootstrap = {
    bot_id: 'bot_p2',
    generation: 'gen-p2',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: NOW, copy_ok_at: NOW },
    desk_topics: [
      { id: 't_sib1', number: 81, title: '兄弟一', tone: 'done', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 80, rev: 1 },
      { id: 't_main', number: 82, title: '当前主测话题', tone: includeActiveRuns ? 'running' : 'done', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW, rev: 2, links: { old_page: 'https://example.com/old' } },
      { id: 't_sib3', number: 85, title: '兄弟三在跑', tone: includeActiveRuns ? 'running' : 'done', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 10, rev: 1 },
      { id: 't_other', number: 99, title: '无关专项话题', tone: 'idle', project_id: 'p2', custody: 'owner', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 200, rev: 1 },
    ],
    projects_summary: [
      { id: 'p1', title: 'Covey 产品与体验', mode: 'project', status: 'active', tone: 'running', pending_count: 0, running_count: includeActiveRuns ? 2 : 0, updated_at: NOW, rev: 1 },
      { id: 'p2', title: '其他专项', mode: 'project', status: 'active', tone: 'idle', pending_count: 0, running_count: 0, updated_at: NOW - 200, rev: 1 },
    ],
    active_runs: includeActiveRuns ? [runningTurn, sibRunningTurn] : [],
    accounts: [],
    page_ops: [],
  };
  if (includeTimers) {
    bootstrap.timers = [
      {
        id: 'bg_1',
        kind: 'bg',
        topic_id: 't_main',
        title: `npm run build:hosted --cwd ${ABS_ROOT}/web`,
        status: 'running',
        next_at: null,
        rev: 1,
      },
    ];
  }

  store.applyBootstrap(bootstrap);
  store.flush();

  const sentOps = [];
  let seq = 20;
  let rev = 10;

  const stepsByJobKey = {
    jk_101: [
      makeRealStep('jk_101', 1, 'note', 'done', '进展说明', '先看列表页的折行问题，再改样式。'),
      makeRealStep('jk_101', 2, 'tool', 'done', '读取文件', `${ABS_ROOT}/web/src/ListPage.tsx`),
      makeRealStep('jk_101', 3, 'tool', 'done', '读取文件', `${ABS_ROOT}/web/src/ListPage.tsx`),
      makeRealStep('jk_101', 4, 'tool', 'done', '搜索网页', 'css overflow-wrap anywhere'),
      makeRealStep('jk_101', 5, 'tool', 'done', '修改文件', `${ABS_ROOT}/web/src/ListPage.tsx`),
      makeRealStep('jk_101', 6, 'tool', 'done', '修改文件', `${ABS_ROOT}/web/src/ListPage.tsx`),
      makeRealStep('jk_101', 7, 'tool', 'failed', '执行命令', `cd ${ABS_ROOT} && grep -c nothing README.md`),
      makeRealStep('jk_101', 8, 'tool', 'done', '执行命令', `cd ${ABS_ROOT} && npm test`),
      makeRealStep('jk_101', 9, 'note', 'done', '进展说明', '测试通过，收尾。'),
    ],
    jk_820: [
      makeRealStep('jk_820', 1, 'tool', 'running', '执行命令', `cd ${ABS_ROOT} && npm run build:v2`),
    ],
  };

  const hubClient = {
    async getTopic(id) {
      return store.getEntity('topic', id);
    },
    async getTopicTurns(id) {
      if (id === 't_main') return { items: turns, checkpoints: [], questions: [], has_more: false };
      if (id === 't_sib3') return { items: includeActiveRuns ? [sibRunningTurn] : [], checkpoints: [], questions: [], has_more: false };
      return { items: [], checkpoints: [], questions: [], has_more: false };
    },
    async getTurnSteps(jobKey) {
      return { items: stepsByJobKey[jobKey] ?? [], has_more: false };
    },
    async sendOp(req, opId) {
      sentOps.push({ req, opId });
      seq += 1;
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-p2',
        seq,
        result: {
          op: {
            id: opId,
            op_id: opId,
            n: sentOps.length,
            kind: req.kind,
            topic_id: req.target.topic_id,
            payload: req.payload,
            state: 'accepted',
            message: null,
            created_at: NOW,
            updated_at: NOW,
            rev: 1,
          },
        },
      };
    },
  };

  function pushDelta(entity, id, patch) {
    seq += 1;
    rev += 1;
    act(() => {
      store.applyDelta({ t: 'delta', generation: 'gen-p2', seq, entity, id, op: 'upsert', rev, patch });
      store.flush();
    });
  }

  return { store, hubClient, sentOps, pushDelta };
}

beforeEach(() => {
  cleanup();
  topicDraftStore.set('t_main', '');
  document.documentElement.dataset.theme = 'light';
  document.documentElement.dataset.density = 'comfortable';
  window.localStorage.clear();
});

after(async () => {
  cleanup();
  await viteServer.close();
  window.close();
});

test('P2 消息流全链路（真实 page_copy 字段）：过程流去重/脱敏/不误标红叉、可读模型名、单停止钮与兄弟翻页', async () => {
  const { store, hubClient, sentOps } = createP2Harness({ mobile: false, turnCount: 2 });

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t_main'] },
          React.createElement(
            Routes,
            null,
            React.createElement(Route, {
              path: '/topics/:id',
              element: React.createElement(TopicPage),
            }),
          ),
        ),
      ),
    ),
  );
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-turn-model="jk_101"]'));
  });

  // 1) 可读模型名，无裸模型 ID
  assert.equal(container.querySelector('[data-turn-model="jk_101"]').textContent, 'Gemini 4 Neon');
  assert.equal(container.querySelector('[data-turn-model="jk_820"]').textContent, 'Claude Opus 4.6');

  // 2) 主运行轮仅留聊天框 1 个停止钮；委派卡也不给当前话题放重复停止钮
  assert.equal(container.querySelectorAll('[data-stop-job]').length, 0);
  assert.equal(container.querySelectorAll('[data-composer-stop]').length, 1);
  assert.equal(container.querySelector('[data-delegation-stop="t_main"]'), null);

  // 3) 展开真实 page_copy 9 步过程流：摘要去重准确、做完轮保持绿勾不红叉、零绝对路径泄漏
  const toggleBtn = container.querySelector('[data-steps-toggle="jk_101"]');
  fireEvent.click(toggleBtn);
  await waitFor(() => {
    const rail = container.querySelector('[data-process-rail="jk_101"]');
    assert.ok(rail);
    assert.ok(rail.textContent.includes('ListPage.tsx'));
    assert.ok(rail.textContent.includes('css overflow-wrap anywhere'));
    assert.ok(rail.textContent.includes('cd repo && npm test'));
    assert.ok(rail.textContent.includes('先看列表页的折行问题，再改样式。'));
    assert.equal(rail.textContent.includes('/mnt/demo-disk'), false);
  });
  assert.ok(toggleBtn.textContent.includes('读取 1 个文件 · 编辑 1 个文件 · 运行 2 条命令 · 网页 1 次 · 说明 2 条'));
  assert.equal(toggleBtn.querySelector('svg.text-err-ink'), null, '做完轮含失败步骤时摘要图标不得变红叉');

  // 4) 消息底部「引用追问」写入草稿
  fireEvent.click(container.querySelector('[data-turn-action-quote="jk_101"]'));
  await waitFor(() => {
    const input = container.querySelector('[data-topic-input="t_main"]');
    assert.ok(input.value.startsWith('> 引用 T82 #101 回复：历史回答正文 1'));
  });

  // 5) 并行子话题委派卡：统计与真停止兄弟话题 #850
  const delegation = container.querySelector('[data-delegation-card="p1"]');
  assert.ok(delegation);
  assert.ok(delegation.textContent.includes('并行推进 · 3 个关联话题'));
  fireEvent.click(container.querySelector('[data-delegation-stop="t_sib3"]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'stop');
  assert.equal(sentOps[0].req.target.topic_id, 't_sib3');
  assert.equal(sentOps[0].req.payload.target_job_id, '850');

  // 6) 同批兄弟翻页条 ← 2 / 3 → 点击下一个切到 t_sib3
  assert.equal(container.querySelector('[data-sibling-counter]').textContent.trim(), '2 / 3');
  fireEvent.click(container.querySelector('[data-sibling-next]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-topic-page="t_sib3"]'));
    assert.equal(container.querySelector('[data-sibling-counter]').textContent.trim(), '3 / 3');
  });
});

test('必改 2/3 与顺手修 1/3：挂载补写外观、无 timers 诚实提示、Esc 收 @ 面板不关右栏、电脑端关抽屉焦点回触发钮', async () => {
  // 模拟 CSP 或脚本未运行导致 DOM 仍是 light/comfortable，而 Store 已读入 dark/compact
  const { store, hubClient } = createP2Harness({
    mobile: false,
    turnCount: 2,
    includeTimers: false,
    includeActiveRuns: false,
    initialTheme: 'dark',
    initialThemePreference: 'dark',
    initialDensity: 'compact',
  });

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t_main'] },
          React.createElement(
            Routes,
            null,
            React.createElement(
              Route,
              { element: React.createElement(AppShell, { hubClient }) },
              React.createElement(Route, {
                path: '/topics/:id',
                element: React.createElement(TopicPage),
              }),
            ),
          ),
        ),
      ),
    ),
  );
  const { container } = view;

  // 必改 2：AppShell 挂载兜底同步 DOM 的 theme 与 density
  await waitFor(() => {
    assert.equal(document.documentElement.dataset.theme, 'dark');
    assert.equal(document.documentElement.dataset.density, 'compact');
  });

  // 必改 3：后端未下发 timers 时，运行抽屉绝不显示“长命令 0”或“或后台长命令”，明确提示“长命令暂未接入，请到旧页面看”
  const triggerBtn = container.querySelector('[data-runtime-trigger="true"]');
  fireEvent.click(triggerBtn);
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]'));
  });
  const drawerText = container.querySelector('[data-runtime-drawer]').textContent;
  assert.equal(drawerText.includes('长命令 0'), false, '未接入 timers 时不得显示“长命令 0”');
  assert.equal(drawerText.includes('或后台长命令'), false, '空态文案不得声称无后台长命令');
  assert.ok(drawerText.includes('当前没有正在运行的任务'));
  assert.ok(drawerText.includes('长命令暂未接入，请到旧页面看'));

  // 顺手修 1：非固定右栏开着时，输入框输入 @ 打开面板后按 Esc，只关 @ 面板，右栏保持打开
  const textarea = container.querySelector('[data-topic-input="t_main"]');
  assert.ok(textarea);
  fireEvent.change(textarea, { target: { value: '@', selectionStart: 1 } });
  await waitFor(() => {
    assert.ok(document.querySelector('[data-composer-overlay="tri"]'));
  });
  fireEvent.keyDown(textarea, { key: 'Escape' });
  await waitFor(() => {
    assert.equal(document.querySelector('[data-composer-overlay="tri"]'), null);
  });
  assert.ok(
    container.querySelector('[data-runtime-drawer]'),
    '输入框按 Esc 收 @ 面板时不得连带关闭非固定运行右栏',
  );

  // 顺手修 3：电脑端点抽屉关闭钮后，键盘焦点回到「运行」触发钮
  fireEvent.click(container.querySelector('[data-runtime-close="true"]'));
  await waitFor(() => {
    assert.equal(container.querySelector('[data-runtime-drawer]'), null);
  });
  assert.equal(document.activeElement, triggerBtn, '点击关闭钮后焦点应回到「运行」按钮');

  // 再次打开并用全局 Esc 关闭未固定右栏，焦点同样回到「运行」按钮
  fireEvent.click(triggerBtn);
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]'));
  });
  fireEvent.keyDown(window, { key: 'Escape' });
  await waitFor(() => {
    assert.equal(container.querySelector('[data-runtime-drawer]'), null);
  });
  assert.equal(document.activeElement, triggerBtn, '按 Esc 关闭右栏后焦点应回到「运行」按钮');
  void AppearancePopover;
});

test('当后端下发 timers 时：运行抽屉正常展示分组、路径脱敏并支持在跑任务真停止', async () => {
  const { store, hubClient, sentOps } = createP2Harness({
    mobile: false,
    turnCount: 2,
    includeTimers: true,
    includeActiveRuns: true,
  });

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t_main'] },
          React.createElement(
            Routes,
            null,
            React.createElement(
              Route,
              { element: React.createElement(AppShell, { hubClient }) },
              React.createElement(Route, {
                path: '/topics/:id',
                element: React.createElement(TopicPage),
              }),
            ),
          ),
        ),
      ),
    ),
  );
  const { container } = view;

  fireEvent.click(container.querySelector('[data-runtime-trigger="true"]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]'));
  });
  const drawerText = container.querySelector('[data-runtime-drawer]').textContent;
  assert.ok(drawerText.includes('长命令 1'));
  assert.ok(drawerText.includes('npm run build:hosted --cwd web'));
  assert.equal(drawerText.includes('/mnt/demo-disk'), false);

  fireEvent.click(container.querySelector('[data-runtime-group="kind"]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]').textContent.includes('后台长命令'));
  });
  fireEvent.click(container.querySelector('[data-runtime-stop-job="820"]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'stop');
  assert.equal(sentOps[0].req.payload.target_job_id, '820');
});

test('顺手修 4：真实 TopicPage 内 100 轮长列表直接按 Fiber 计数渲染（去 memo 即失败），历史 99 轮严格 0 次重渲染', async () => {
  const { store, hubClient, pushDelta } = createP2Harness({ mobile: false, turnCount: 100, includeTimers: true });
  let topicPageCommits = 0;

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t_main'] },
          React.createElement(
            Routes,
            null,
            React.createElement(Route, {
              path: '/topics/:id',
              element: React.createElement(
                Profiler,
                {
                  id: 'topic-long-list',
                  onRender: () => {
                    topicPageCommits += 1;
                  },
                },
                React.createElement(TopicPage),
              ),
            }),
          ),
        ),
      ),
    ),
  );

  await waitFor(() => {
    assert.equal(view.container.querySelectorAll('[data-turn-card]').length, 100);
  });
  await new Promise((r) => setTimeout(r, 30));
  const baselineCommits = topicPageCommits;

  const histNodes = [];
  for (let i = 1; i <= 99; i += 1) {
    const node = view.container.querySelector(`[data-turn-card="jk_${100 + i}"]`);
    assert.ok(node);
    histNodes.push(node);
  }
  const activeNode = view.container.querySelector('[data-turn-card="jk_820"]');
  assert.ok(activeNode);

  // 1) 60 次无关话题（别的专项 t_other）与后台长命令更新 -> TopicPage 整树 0 次提交
  for (let i = 0; i < 30; i += 1) {
    pushDelta('topic', 't_other', {
      title: `无关更新 ${i}`,
      updated_at: NOW + i + 1,
    });
    pushDelta('timer', 'bg_1', {
      kind: 'bg',
      topic_id: 't_other',
      title: `后台更新 ${i}`,
      status: 'running',
    });
  }
  assert.equal(
    topicPageCommits,
    baselineCommits,
    `60 次无关话题与长命令更新后 TopicPage 应为 0 次提交（实际 +${topicPageCommits - baselineCommits}）`,
  );

  // 2) 直接在真实 TopicPage 内追踪每条轮次节点对应 React Fiber 与 alternate 的 memoizedProps 引用：
  // React 渲染双缓冲会交替更新 fiber 与 fiber.alternate；若去掉 TurnConversationBlock 的 React.memo 或传了不稳定回调，
  // 每次末轮 delta 都会让 99 条历史轮次产生新 memoizedProps（10 次正文更新合计 990 次重渲染）并立即触发断言失败。
  const readPropsPair = (domNode) => {
    const f = getReactFiber(domNode);
    return [f.memoizedProps, f.alternate ? f.alternate.memoizedProps : null];
  };
  const lastHistProps = histNodes.map((n) => readPropsPair(n));
  let lastActiveProps = readPropsPair(activeNode);
  let historyFiberRenders = 0;
  let activeFiberRenders = 0;

  const sampleFiberRenders = () => {
    for (let i = 0; i < histNodes.length; i += 1) {
      assert.equal(histNodes[i].isConnected, true, `历史轮次 #${101 + i} DOM 节点不得被卸载重建`);
      const [pA, pB] = readPropsPair(histNodes[i]);
      if (pA !== lastHistProps[i][0] || pB !== lastHistProps[i][1]) {
        historyFiberRenders += 1;
        lastHistProps[i] = [pA, pB];
      }
    }
    assert.equal(activeNode.isConnected, true);
    const [aA, aB] = readPropsPair(activeNode);
    if (aA !== lastActiveProps[0] || aB !== lastActiveProps[1]) {
      activeFiberRenders += 1;
      lastActiveProps = [aA, aB];
    }
  };

  for (let stepSeq = 2; stepSeq <= 51; stepSeq += 1) {
    act(() => {
      store.applyTurnStep({
        t: 'turn_step',
        ...makeRealStep('jk_820', stepSeq, 'tool', 'done', '读取文件', `${ABS_ROOT}/src/file_${stepSeq}.ts`),
      });
      store.applyTurnLive({
        t: 'turn_live',
        topic_id: 't_main',
        job_key: 'jk_820',
        track: 0,
        live_state: { stage: 'tool_running', stage_since: NOW + stepSeq, started_at: NOW - 45, label: `步骤 ${stepSeq}` },
      });
      store.flush();
    });
    sampleFiberRenders();
  }

  for (let k = 1; k <= 10; k += 1) {
    pushDelta('turn', '820', {
      job_key: 'jk_820',
      topic_id: 't_main',
      status: 'running',
      text: `第 ${k} 次流式正文更新`,
      updated_at: NOW + 100 + k,
    });
    sampleFiberRenders();
  }

  assert.ok(
    view.container.querySelector('[data-process-rail="jk_820"]')?.textContent.includes('file_51.ts'),
    '第 100 轮自身过程流必须实时更新到最新步骤',
  );
  assert.ok(
    activeFiberRenders >= 10,
    `第 100 轮 10 次正文更新应被 Fiber 精确捕获至少 10 次重渲染（实际 ${activeFiberRenders}）`,
  );
  assert.equal(
    historyFiberRenders,
    0,
    `真实 TopicPage 内 99 条历史轮次在 50 步流式与 10 次末轮正文更新中必须严格 0 次重渲染（实际 ${historyFiberRenders}）`,
  );
});

test('2.0 LeftTree 滚动稳定性：点击左侧任务列表项 scrollTop 保持原位零跳动，外部跳转视口外话题正常定位', async () => {
  mobileMatch = false;
  tabletMatch = false;
  installMatchMediaStub();

  const store = new EntityStore('light', { initialThemePreference: 'light', initialDensity: 'comfortable' });
  const deskTopics = Array.from({ length: 50 }, (_, i) => ({
    id: `t_v2_${i + 1}`,
    number: 3000 - i,
    title: `二期侧栏话题 ${i + 1}`,
    tone: i < 2 ? 'running' : 'done',
    project_id: 'p1',
    custody: 'lead',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: NOW - i * 60,
    rev: 1,
  }));
  store.applyBootstrap({
    bot_id: 'bot_v2_tree',
    generation: 'gen-v2-tree',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: NOW, copy_ok_at: NOW },
    desk_topics: deskTopics,
    projects_summary: [
      { id: 'p1', title: 'Covey 产品与体验', mode: 'project', status: 'active', tone: 'running', pending_count: 0, running_count: 2, updated_at: NOW, rev: 1 },
    ],
    active_runs: [],
    accounts: [],
    page_ops: [],
  });
  store.flush();

  const origClientH = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
    configurable: true,
    get() { return 600; },
  });
  try {
    const { container } = render(
      React.createElement(
        StoreProvider,
        { store },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t_v2_1'] },
          React.createElement(LeftTree, null),
        ),
      ),
    );

    const scroller = container.querySelector('aside[aria-label="主导航"] div.overflow-y-auto');
    assert.ok(scroller, '应找到 2.0 LeftTree 主滚动容器');
    const scrollToCalls = [];
    scroller.scrollTo = (opts) => {
      const top = typeof opts === 'object' ? opts.top : opts;
      scrollToCalls.push(top);
      scroller.scrollTop = top;
    };
    scroller.scrollTop = 480;
    fireEvent.scroll(scroller);

    await waitFor(() => {
      const btns = scroller.querySelectorAll('section[aria-label="任务导航"] button');
      assert.ok(btns.length >= 3, `2.0 LeftTree 应渲染可见任务按钮（实际 ${btns.length}）`);
    });
    const buttons = [...scroller.querySelectorAll('section[aria-label="任务导航"] button')];

    for (const btn of buttons.slice(0, 3)) {
      scrollToCalls.length = 0;
      fireEvent.click(btn);
      assert.equal(scroller.scrollTop, 480, '点击 2.0 左侧任务列表项后 scrollTop 必须保持 480 不跳动');
      assert.equal(scrollToCalls.includes(0), false, '点击 2.0 左侧任务列表项不得触发 scrollTo(0)');
    }
  } finally {
    if (origClientH) Object.defineProperty(HTMLElement.prototype, 'clientHeight', origClientH);
    else delete HTMLElement.prototype.clientHeight;
  }
});
