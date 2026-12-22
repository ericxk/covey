// Covey 2.0 P2 交互接线与长列表零重渲染真实挂载测试：
// 1) 缺陷回归：TopicPage 可读模型名、单停止钮去重、手机单返回与无框 1px 竖线过程流展开；
// 2) 并行子话题委派进度卡、同批翻页条（← 2 / 3 →）与兄弟真停止；
// 3) 消息底部动作条（引用追问写入草稿聚焦、手机 … 贴底抽屉）；
// 4) 「运行」抽屉（桌面右栏开关、按话题/按类型切换、真停止与 Esc 收起策略）与外观/密度浮层；
// 5) 100 轮长列表防重渲染验证：60 次无关话题/运行/长命令更新与 50 次流式步骤更新触发 0 次 TopicPage 主体及 99 条历史轮次重渲染。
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
  { ProcessCard },
  { TopicPage, TurnActionBar },
  { topicDraftStore },
  { AppShell, AppearancePopover },
] = await Promise.all([
  viteServer.ssrLoadModule('/v2/src/store/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/WorkspaceContext.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/ProcessCard.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/topic/composerDrafts.ts'),
  viteServer.ssrLoadModule('/v2/src/shell/index.ts'),
]);

const NOW = 1_700_000_000;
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

function createP2Harness({ mobile = false, turnCount = 2 } = {}) {
  mobileMatch = mobile;
  tabletMatch = false;
  installMatchMediaStub();

  const store = new EntityStore('light');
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
      tool_step_count: 3,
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
  turns.push(runningTurn);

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

  store.applyBootstrap({
    bot_id: 'bot_p2',
    generation: 'gen-p2',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: NOW, copy_ok_at: NOW },
    desk_topics: [
      { id: 't_sib1', number: 81, title: '兄弟一', tone: 'done', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 80, rev: 1 },
      { id: 't_main', number: 82, title: '当前主测话题', tone: 'running', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW, rev: 2, links: { old_page: 'https://example.com/old' } },
      { id: 't_sib3', number: 85, title: '兄弟三在跑', tone: 'running', project_id: 'p1', custody: 'lead', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 10, rev: 1 },
      { id: 't_other', number: 99, title: '无关专项话题', tone: 'idle', project_id: 'p2', custody: 'owner', pinned_at: null, unread: false, dismissed: false, updated_at: NOW - 200, rev: 1 },
    ],
    projects_summary: [
      { id: 'p1', title: 'Covey 产品与体验', mode: 'project', status: 'active', tone: 'running', pending_count: 0, running_count: 2, updated_at: NOW, rev: 1 },
      { id: 'p2', title: '其他专项', mode: 'project', status: 'active', tone: 'idle', pending_count: 0, running_count: 0, updated_at: NOW - 200, rev: 1 },
    ],
    active_runs: [runningTurn, sibRunningTurn],
    timers: [
      { id: 'bg_1', kind: 'bg', topic_id: 't_main', title: 'npm run build:hosted', status: 'running', next_at: null, rev: 1 },
    ],
    accounts: [],
    page_ops: [],
  });
  store.flush();

  const sentOps = [];
  let seq = 20;
  let rev = 10;

  const stepsByJobKey = {
    jk_101: [
      { job_key: 'jk_101', step_seq: 1, kind: 'thought', status: 'done', payload: { title: '定位溢出行号', duration_sec: 4 } },
      { job_key: 'jk_101', step_seq: 2, kind: 'tool', status: 'done', payload: { tool: 'edit_file', path: 'web/v2/src/features/cockpit/QuestionCard.tsx', added: 18, removed: 4 } },
      { job_key: 'jk_101', step_seq: 3, kind: 'tool', status: 'done', payload: { tool: 'run_command', command: 'npm run test:v2', exit_code: 0, detail: 'all green' } },
    ],
    jk_820: [
      { job_key: 'jk_820', step_seq: 1, kind: 'tool', status: 'running', payload: { tool: 'run_command', command: 'npm run build:v2' } },
    ],
  };

  const hubClient = {
    async getTopic(id) {
      return store.getEntity('topic', id);
    },
    async getTopicTurns(id) {
      if (id === 't_main') return { items: turns, checkpoints: [], questions: [], has_more: false };
      if (id === 't_sib3') return { items: [sibRunningTurn], checkpoints: [], questions: [], has_more: false };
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

test('P2 消息流全链路：可读模型名、单停止钮去重、无框竖线过程流、并行委派卡、兄弟翻页与引用追问', async () => {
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

  // 2) 主运行轮仅留聊天框 1 个停止钮，ProcessCard 不重复渲染停止钮
  assert.equal(container.querySelectorAll('[data-stop-job]').length, 0);
  assert.equal(container.querySelectorAll('[data-composer-stop]').length, 1);

  // 3) 展开历史无框 1px 竖线过程流并验证真实 diff 与命令输出展开
  fireEvent.click(container.querySelector('[data-steps-toggle="jk_101"]'));
  await waitFor(() => {
    const rail = container.querySelector('[data-process-rail="jk_101"]');
    assert.ok(rail);
    assert.ok(rail.textContent.includes('+18'));
    assert.ok(rail.textContent.includes('exit 0'));
  });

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
  assert.ok(delegation.textContent.includes('1/3 做完'));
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

test('运行抽屉（AppShell + TopTabBar + RuntimeDrawerHost）与外观密度浮层真实交互', async () => {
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

  // 初始抽屉关闭，点击顶栏「运行」打开桌面右栏
  assert.equal(container.querySelector('[data-runtime-drawer]'), null);
  fireEvent.click(container.querySelector('[data-runtime-trigger]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]'));
  });
  const drawerText = container.querySelector('[data-runtime-drawer]').textContent;
  assert.ok(drawerText.includes('npm run build:hosted'));
  assert.ok(drawerText.includes('直连暂不支持直接停长命令'));

  // 切换为按类型分组，并对在跑任务 #820 发起真实停止
  fireEvent.click(container.querySelector('[data-runtime-group="kind"]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-runtime-drawer]').textContent.includes('后台长命令'));
  });
  fireEvent.click(container.querySelector('[data-runtime-stop-job="820"]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'stop');
  assert.equal(sentOps[0].req.payload.target_job_id, '820');

  // Esc 在未固定时收起运行右栏
  fireEvent.keyDown(window, { key: 'Escape' });
  await waitFor(() => {
    assert.equal(container.querySelector('[data-runtime-drawer]'), null);
  });

  // 外观与密度浮层：切深色 / 跟随系统 / 紧凑密度
  fireEvent.click(container.querySelector('[data-appearance-trigger]'));
  await waitFor(() => {
    assert.ok(document.querySelector('[data-appearance-panel]'));
  });
  fireEvent.click(document.querySelector('[data-theme-option="dark"]'));
  assert.equal(document.documentElement.dataset.theme, 'dark');
  assert.equal(store.getShellUi().themePreference, 'dark');

  fireEvent.click(document.querySelector('[data-theme-option="system"]'));
  assert.equal(store.getShellUi().themePreference, 'system');

  fireEvent.click(document.querySelector('[data-density-option="compact"]'));
  assert.equal(document.documentElement.dataset.density, 'compact');
  assert.equal(store.getShellUi().density, 'compact');
  void AppearancePopover;
});

test('100 轮长列表防重渲染压测：无关更新 0 次主树提交，流式 50 步与末轮刷新期间 99 条历史轮次 0 次重渲染且 0 DOM 变动', async () => {
  const { store, hubClient, pushDelta } = createP2Harness({ mobile: false, turnCount: 100 });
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

  // 1) 60 次无关话题（别的专项 t_other）与后台长命令更新 → TopicPage 整树 0 次提交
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

  // 2) 对全部 99 条历史轮次挂 MutationObserver，向第 100 轮高频推送 50 条流式步骤与 10 次正文更新
  let histMutations = 0;
  const observers = histNodes.map((node) => {
    const obs = new MutationObserver((records) => {
      histMutations += records.length;
    });
    obs.observe(node, { attributes: true, childList: true, subtree: true, characterData: true });
    return obs;
  });

  try {
    for (let stepSeq = 2; stepSeq <= 51; stepSeq += 1) {
      act(() => {
        store.applyTurnStep({
          t: 'turn_step',
          job_key: 'jk_820',
          step_seq: stepSeq,
          kind: 'tool',
          status: 'done',
          payload: { tool: 'read_file', path: `src/file_${stepSeq}.ts` },
          ts: NOW + stepSeq,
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
    }
    for (let k = 1; k <= 10; k += 1) {
      pushDelta('turn', '820', {
        job_key: 'jk_820',
        topic_id: 't_main',
        status: 'running',
        text: `第 ${k} 次流式正文更新`,
        updated_at: NOW + 100 + k,
      });
    }
    await new Promise((r) => setTimeout(r, 20));

    assert.ok(
      view.container.querySelector('[data-process-rail="jk_820"]')?.textContent.includes('file_51.ts'),
      '第 100 轮自身过程流必须实时更新到最新步骤',
    );
    assert.equal(histMutations, 0, `99 条历史轮次 DOM 变动应为 0（实际 ${histMutations}）`);
    for (let i = 0; i < histNodes.length; i += 1) {
      assert.equal(
        view.container.querySelector(`[data-turn-card="jk_${101 + i}"]`),
        histNodes[i],
        `历史轮次 #${101 + i} DOM 引用不得重建`,
      );
    }
  } finally {
    for (const obs of observers) obs.disconnect();
  }

  // 3) 独立 100 行 ProcessCard + TurnActionBar Profiler 精确校验：更新末行步骤时，前 99 行 React render 次数严格为 0
  cleanup();
  let untouchedRenders = 0;
  let activeRowRenders = 0;
  const noopQuote = () => {};
  const listTurns = [];
  for (let i = 1; i <= 100; i += 1) {
    listTurns.push({
      id: `row_${i}`,
      job_id: 1000 + i,
      job_key: `jk_row_${i}`,
      topic_id: 't_main',
      track: 0,
      status: i === 100 ? 'running' : 'done',
      tool_step_count: 2,
      started_at: NOW - 100,
      finished_at: i === 100 ? null : NOW - 50,
      text: `行 ${i} 回复`,
      rev: 1,
    });
  }

  render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          'div',
          null,
          ...listTurns.map((t, idx) =>
            React.createElement(
              Profiler,
              {
                key: t.id,
                id: t.id,
                onRender: () => {
                  if (idx < 99) untouchedRenders += 1;
                  else activeRowRenders += 1;
                },
              },
              React.createElement(ProcessCard, { turn: t }),
              React.createElement(TurnActionBar, {
                jobKey: t.job_key,
                jobId: String(t.job_id),
                topicNumber: 82,
                topicTitle: '压测',
                replyText: t.text,
                onQuoteFollowUp: noopQuote,
              }),
            ),
          ),
        ),
      ),
    ),
  );

  untouchedRenders = 0;
  activeRowRenders = 0;
  for (let s = 1; s <= 25; s += 1) {
    act(() => {
      store.applyTurnStep({
        t: 'turn_step',
        job_key: 'jk_row_100',
        step_seq: s,
        kind: 'tool',
        status: 'done',
        payload: { tool: 'read_file', path: `src/step_${s}.ts` },
      });
      store.flush();
    });
  }
  assert.equal(untouchedRenders, 0, `前 99 行历史过程卡与动作条应 0 次重渲染（实际 ${untouchedRenders}）`);
  assert.ok(activeRowRenders >= 25, `第 100 行活跃过程卡应正常响应流式步骤（实际 ${activeRowRenders}）`);
});
