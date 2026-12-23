// Covey 2.0 TopicPage 真实挂载接线回归测试：
// 覆盖停止收件 done 但轮次仍 running 的空档（保持正在停止、按 Enter 走排队、提示条停止钮带 v2-hit），
// 普通停止在 accepted/done 期间保持正在停止，以及甲停并重改后切到乙、收件变 done 时原话只回填进甲。
import { after, beforeEach, test } from 'node:test';
import './dom-setup.mjs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React, { act } from 'react';
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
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
      name: 'v2-topic-wiring-test-css-stub',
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
] = await Promise.all([
  viteServer.ssrLoadModule('/v2/src/store/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/WorkspaceContext.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/TopicPage.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/composerDrafts.ts'),
]);

const NOW = 1_700_000_000;

function makeTopic(id, number, title, tone) {
  return {
    id,
    number,
    title,
    tone,
    project_id: 'p1',
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: NOW,
    rev: 1,
    links: { old_page: 'https://example.com/old', feishu: 'https://example.com/feishu' },
  };
}

function makeRunningTurn(topicId, jobId, userText) {
  return {
    id: String(jobId),
    job_id: jobId,
    job_key: `jk_${jobId}`,
    topic_id: topicId,
    track: 0,
    status: 'running',
    model: 'claude-opus-4-6',
    started_at: NOW - 30,
    created_at: NOW - 30,
    updated_at: NOW - 1,
    user_text: userText,
    live_state: {
      stage: 'tool_running',
      stage_since: NOW - 5,
      started_at: NOW - 30,
      label: '读取文件',
    },
    rev: 2,
  };
}

function createHarness(options = {}) {
  const store = new EntityStore('light');
  const turnA = makeRunningTurn('tA', 502, '甲正在跑的原话');
  const turnB = {
    id: '601',
    job_id: 601,
    job_key: 'jk_601',
    topic_id: 'tB',
    track: 0,
    status: 'done',
    model: 'claude-opus-4-6',
    started_at: NOW - 60,
    finished_at: NOW - 20,
    user_text: '乙早先的话',
    text: '乙已做完',
    rev: 2,
  };

  store.applyBootstrap({
    bot_id: 'bot_test',
    generation: 'gen-wire',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: NOW, copy_ok_at: NOW },
    desk_topics: [
      makeTopic('tA', 1, '话题甲', 'running'),
      makeTopic('tB', 2, '话题乙', 'idle'),
    ],
    projects_summary: [
      {
        id: 'p1',
        title: '测试专项',
        mode: 'project',
        status: 'active',
        tone: 'idle',
        pending_count: 0,
        running_count: 1,
        updated_at: NOW,
        rev: 1,
      },
    ],
    active_runs: [turnA],
    accounts: [],
    page_ops: options.initialPageOps ?? [],
  });
  store.flush();

  const sentOps = [];
  let seq = 20;
  let rev = 10;
  let nextSendError = null;

  const turnsByTopic = {
    tA: [turnA],
    tB: [turnB],
  };

  const hubClient = {
    async getTopic(topicId) {
      return store.getEntity('topic', topicId);
    },
    async getTopicTurns(topicId) {
      return {
        items: turnsByTopic[topicId] ?? [],
        checkpoints: [],
        questions: [],
        has_more: false,
      };
    },
    async getTurnSteps() {
      return { items: [], has_more: false };
    },
    async sendOp(req, opId) {
      if (nextSendError) {
        const err = nextSendError;
        nextSendError = null;
        throw err;
      }
      sentOps.push({ req, opId });
      seq += 1;
      const opEntity = {
        id: opId,
        op_id: opId,
        n: sentOps.length,
        kind: req.kind,
        topic_id: req.target.topic_id,
        payload: req.payload,
        state: 'accepted',
        message: null,
        created_at: Math.floor(Date.now() / 1000),
        updated_at: Math.floor(Date.now() / 1000),
        rev: 1,
      };
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-wire',
        seq,
        result: { op: opEntity },
      };
    },
  };

  function pushDelta(entity, id, patch) {
    seq += 1;
    rev += 1;
    act(() => {
      store.applyDelta({
        t: 'delta',
        generation: 'gen-wire',
        seq,
        entity,
        id,
        op: 'upsert',
        rev,
        patch,
      });
      store.flush();
    });
  }

  function NavBar() {
    const navigate = useNavigate();
    return React.createElement(
      'div',
      null,
      React.createElement(
        'button',
        { type: 'button', 'data-test-go': 'tA', onClick: () => navigate('/topics/tA') },
        '去甲',
      ),
      React.createElement(
        'button',
        { type: 'button', 'data-test-go': 'tB', onClick: () => navigate('/topics/tB') },
        '去乙',
      ),
    );
  }

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: [options.initialPath ?? '/topics/tA'] },
          React.createElement(NavBar),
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

  return {
    store,
    turnA,
    sentOps,
    pushDelta,
    failNextSend(err) {
      nextSendError = err;
    },
    view,
  };
}

beforeEach(() => {
  cleanup();
  topicDraftStore.set('tA', '');
  topicDraftStore.set('tB', '');
});

after(async () => {
  cleanup();
  await viteServer.close();
  window.close();
});

test('test_topic_page_stop_recall_done_gap_keeps_stopping_and_queues_enter：停并重改收件变 done 但轮次仍在跑时，保持正在停止、停止钮带 v2-hit 且按 Enter 走 queue', async () => {
  const { turnA, sentOps, pushDelta, view } = createHarness();
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-composer-recall]'));
  });

  // 1) 点“停并重改”：后端返回 202 accepted，输入框暂不回填，提示条进入“正在停止”
  fireEvent.click(container.querySelector('[data-composer-recall]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'stop');
  const stopOpId = sentOps[0].opId;

  await waitFor(() => {
    const strip = container.querySelector('[data-composer-run-strip]');
    assert.ok(strip && strip.textContent.includes('正在停止任务 #502'));
  });
  assert.equal(container.querySelector('[data-topic-input="tA"]').value, '');

  // 2) 收件先变 done、轮次仍 running（真实空档）：原话回填，但提示条不得闪回“正在执行”，停止钮带 v2-hit 且禁用
  pushDelta('page_op', stopOpId, {
    id: stopOpId,
    op_id: stopOpId,
    n: 1,
    kind: 'stop',
    topic_id: 'tA',
    payload: { target_job_id: '502' },
    state: 'done',
    message: '已请 #502 停下',
    created_at: NOW,
    updated_at: NOW + 1,
  });

  await waitFor(() => {
    assert.equal(container.querySelector('[data-topic-input="tA"]').value, '甲正在跑的原话');
  });

  const stripInGap = container.querySelector('[data-composer-run-strip]');
  assert.ok(stripInGap, '空档期应保持运行提示条');
  assert.match(stripInGap.textContent, /正在停止任务 #502/, '收件变 done 但轮次仍 running 时不得闪回正在执行');

  const subtrayInGap = container.querySelector('.v2-comp-subtray');
  assert.ok(subtrayInGap && subtrayInGap.textContent.includes('Enter 排队'), '空档期下托盘提示应为 Enter 排队');

  const stripStopBtn = container.querySelector('[data-composer-strip-stop]');
  assert.ok(stripStopBtn, '有草稿时提示条应有唯一停止钮');
  assert.equal(stripStopBtn.classList.contains('v2-hit'), true, '提示条停止钮必须带 v2-hit 保证手机 44px 点击热区');
  assert.equal(stripStopBtn.disabled, true, '空档期停止钮应保持禁用');

  // 3) 空档期改字按 Enter：必须走 queue，不得发成 steer
  const textarea = container.querySelector('[data-topic-input="tA"]');
  fireEvent.change(textarea, { target: { value: '改过的话' } });
  fireEvent.keyDown(textarea, { key: 'Enter' });

  await waitFor(() => assert.equal(sentOps.length, 2));
  assert.equal(sentOps[1].req.kind, 'say');
  assert.equal(sentOps[1].req.payload.text, '改过的话');
  assert.equal(sentOps[1].req.payload.delivery, 'queue');

  // 4) 轮次真正变 cancelled 后：停止态自然解除，回到空闲
  pushDelta('turn', turnA.id, {
    ...turnA,
    status: 'cancelled',
    live_state: null,
    finished_at: NOW + 2,
  });

  await waitFor(() => {
    assert.equal(container.querySelector('[data-composer-run-strip]'), null);
  });
});

test('test_topic_page_plain_stop_keeps_stopping_through_accepted_and_done：点普通停止后在 accepted 与 done 空档全程看在途收件保持正在停止', async () => {
  const { sentOps, pushDelta, view } = createHarness();
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-composer-stop]'));
  });

  // 1) 点普通停止：202 accepted 返回后 primaryStoppingBusy 已解除，必须靠 hasInflightStopOp 维持正在停止
  fireEvent.click(container.querySelector('[data-composer-stop]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  const stopOpId = sentOps[0].opId;

  await waitFor(() => {
    const strip = container.querySelector('[data-composer-run-strip]');
    assert.ok(strip && strip.textContent.includes('正在停止任务 #502'));
  });
  assert.equal(container.querySelector('[data-composer-stop]').disabled, true);

  // 2) 收件变 done 但轮次仍 running：仍保持正在停止，输入草稿按 Enter 走 queue
  pushDelta('page_op', stopOpId, {
    id: stopOpId,
    op_id: stopOpId,
    n: 1,
    kind: 'stop',
    topic_id: 'tA',
    payload: { target_job_id: '502' },
    state: 'done',
    message: '已请 #502 停下',
    created_at: NOW,
    updated_at: NOW + 1,
  });

  await waitFor(() => {
    const strip = container.querySelector('[data-composer-run-strip]');
    assert.ok(strip && strip.textContent.includes('正在停止任务 #502'));
  });

  const textarea = container.querySelector('[data-topic-input="tA"]');
  fireEvent.change(textarea, { target: { value: '普通停止空档补一句' } });
  fireEvent.keyDown(textarea, { key: 'Enter' });

  await waitFor(() => assert.equal(sentOps.length, 2));
  assert.equal(sentOps[1].req.kind, 'say');
  assert.equal(sentOps[1].req.payload.delivery, 'queue');
});

test('test_topic_page_stop_recall_switch_topic_restores_only_origin：甲点停并重改后切到乙，收件变 done 时监听生效且原话只进甲不串填乙', async () => {
  const { sentOps, pushDelta, view } = createHarness();
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-composer-recall]'));
  });

  // 1) 在甲点“停并重改”
  fireEvent.click(container.querySelector('[data-composer-recall]'));
  await waitFor(() => assert.equal(sentOps.length, 1));
  const stopOpId = sentOps[0].opId;

  // 2) 切到乙并键入乙的草稿（此时当前页面订阅的是乙的 topicPageOps 与 turns，只有 subscribeEntity('page_op', stopOpId) 能监听甲的收件变化）
  fireEvent.click(container.querySelector('[data-test-go="tB"]'));
  await waitFor(() => {
    assert.ok(container.querySelector('[data-topic-input="tB"]'));
  });
  const inputB = container.querySelector('[data-topic-input="tB"]');
  fireEvent.change(inputB, { target: { value: '正在给乙写的草稿' } });
  assert.equal(inputB.value, '正在给乙写的草稿');

  // 3) 推送甲的停止收件变为 done：原话必须只写进甲草稿，绝不灌进乙
  pushDelta('page_op', stopOpId, {
    id: stopOpId,
    op_id: stopOpId,
    n: 1,
    kind: 'stop',
    topic_id: 'tA',
    payload: { target_job_id: '502' },
    state: 'done',
    message: '已请 #502 停下',
    created_at: NOW,
    updated_at: NOW + 1,
  });

  await waitFor(() => {
    assert.equal(topicDraftStore.get('tA'), '甲正在跑的原话');
  });
  assert.equal(container.querySelector('[data-topic-input="tB"]').value, '正在给乙写的草稿');

  // 4) 切回甲：输入框显示甲的原话，且因轮次仍 running 保持“正在停止”
  fireEvent.click(container.querySelector('[data-test-go="tA"]'));
  await waitFor(() => {
    assert.equal(container.querySelector('[data-topic-input="tA"]').value, '甲正在跑的原话');
  });
  const stripA = container.querySelector('[data-composer-run-strip]');
  assert.ok(stripA && stripA.textContent.includes('正在停止任务 #502'));
});

test('test_topic_page_failed_send_retry_clears_matching_draft_and_uses_chinese_error：断网失败显中文提示，点重试成功后按内容一致清空草稿、改稿则保留', async () => {
  const { sentOps, failNextSend, view } = createHarness({ initialPath: '/topics/tB' });
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-topic-input="tB"]'));
  });

  // 1) 发送遇浏览器原生 TypeError('Failed to fetch')：失败回执条显示直白中文提示，绝不露英文原文，草稿保持原样
  const inputB = container.querySelector('[data-topic-input="tB"]');
  failNextSend(new TypeError('Failed to fetch'));
  fireEvent.change(inputB, { target: { value: 'Hub 切换空档发送的话' } });
  fireEvent.keyDown(inputB, { key: 'Enter' });

  await waitFor(() => {
    assert.ok(container.querySelector('[data-failed-op-bar="true"]'));
  });
  const barText = container.querySelector('[data-failed-op-bar="true"]').textContent;
  assert.doesNotMatch(barText, /Failed to fetch/i, '失败回执条不得露出 Failed to fetch 原文');
  assert.match(barText, /连接中断或服务正在重启/, '失败回执条须给出直白中文网络提示');
  assert.equal(inputB.value, 'Hub 切换空档发送的话', '发送失败时须保留输入框草稿');

  // 2) 点击回执条“按原编号重试”成功且草稿未改 -> 输入框自动清空
  fireEvent.click(container.querySelector('[data-retry-same-op]'));
  await waitFor(() => {
    assert.equal(Boolean(container.querySelector('[data-failed-op-bar="true"]')), false);
  });
  assert.equal(sentOps.length, 1);
  assert.equal(sentOps[0].req.payload.text, 'Hub 切换空档发送的话');
  assert.equal(container.querySelector('[data-topic-input="tB"]').value, '', '重试成功后一致草稿须自动清空');

  // 3) 再次发送失败后用户改写新草稿 -> 点重试成功后保留新草稿绝不误清
  failNextSend(new TypeError('Failed to fetch'));
  fireEvent.change(inputB, { target: { value: '旧草稿内容' } });
  fireEvent.keyDown(inputB, { key: 'Enter' });
  await waitFor(() => {
    assert.ok(container.querySelector('[data-failed-op-bar="true"]'));
  });
  fireEvent.change(inputB, { target: { value: '用户刚改的新内容' } });
  fireEvent.click(container.querySelector('[data-retry-same-op]'));
  await waitFor(() => {
    assert.equal(Boolean(container.querySelector('[data-failed-op-bar="true"]')), false);
  });
  assert.equal(sentOps.length, 2);
  assert.equal(sentOps[1].req.payload.text, '旧草稿内容');
  assert.equal(
    container.querySelector('[data-topic-input="tB"]').value,
    '用户刚改的新内容',
    '用户已改写的新草稿不得被旧操作重试误清',
  );
});

test('test_topic_page_ops_bar_caps_done_keeps_failed_and_positions_close_buttons：已办完回执限流并自动收起、保留失败条且关闭按钮带 relative', async () => {
  const realNow = Math.floor(Date.now() / 1000);
  const initialPageOps = [];
  for (let i = 1; i <= 6; i += 1) {
    initialPageOps.push({
      id: `op_done_${i}`,
      op_id: `op_done_${i}`,
      n: i,
      kind: 'say',
      topic_id: 'tB',
      payload: { text: `第 ${i} 句` },
      state: 'done',
      message: '已开下一轮',
      created_at: realNow - 1,
      updated_at: realNow - 1,
      finished_at: realNow - 1,
      rev: 2,
    });
  }
  initialPageOps.push({
    id: 'op_failed_keep',
    op_id: 'op_failed_keep',
    n: 7,
    kind: 'say',
    topic_id: 'tB',
    payload: { text: '待重发消息' },
    state: 'failed',
    message: '执行失败，请重发',
    created_at: realNow - 30,
    updated_at: realNow - 30,
    rev: 2,
  });

  const { sentOps, view } = createHarness({ initialPath: '/topics/tB', initialPageOps });
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-page-ops-bar="tB"]'));
  });

  // 6 条带 message 的已办完回执仅展示最新 2 条 + 1 条失败回执，并显式标出收起 4 条
  const doneRows = container.querySelectorAll('[data-page-op-state="done"]');
  const failedRows = container.querySelectorAll('[data-page-op-state="failed"]');
  assert.equal(doneRows.length, 2, '同屏最多展示 2 条已办完回执');
  assert.equal(failedRows.length, 1, '失败回执必须完整保留给用户重试或处理');
  assert.equal(container.querySelector('[data-page-ops-collapsed]')?.getAttribute('data-page-ops-collapsed'), '4');

  // 所有带 .sr-only 的关闭按钮均携带 relative 定位锚点，杜绝撑高整页
  const closeBtns = [...container.querySelectorAll('[data-page-op-id] button')].filter((b) =>
    b.querySelector('.sr-only'),
  );
  assert.equal(closeBtns.length, 3);
  for (const btn of closeBtns) {
    assert.equal(btn.classList.contains('relative'), true, '回执条关闭按钮必须带 relative 定位锚点');
  }

  // 在输入框填入与 failed page_op 一致的草稿，点 PageOpsBar 的「重新发送」成功后同样自动清空
  const inputB = container.querySelector('[data-topic-input="tB"]');
  fireEvent.change(inputB, { target: { value: '待重发消息' } });
  fireEvent.click(container.querySelector('[data-retry-new-op="op_failed_keep"]'));
  await waitFor(() => {
    assert.equal(sentOps.length, 1);
  });
  assert.equal(container.querySelector('[data-topic-input="tB"]').value, '', '服务端失败回执重发成功后一致草稿须清空');
});

test('test_topic_page_ops_bar_auto_dismisses_fractional_timestamp_done_op：后端浮点秒 finished_at（小数<0.95）到点准时自动收起且保留失败条', async () => {
  // 构造带 .42 小数秒且约 0.8~1.8 秒后到期的已办完回执，覆盖向下取整整数秒曾导致的永久卡死回归
  const nowSecFloat = Date.now() / 1000;
  const fractionalRefAt = Math.floor(nowSecFloat) - 7 + 0.42;
  const expiryInSec = fractionalRefAt + 8 - nowSecFloat;
  const safeRefAt = expiryInSec > 0.25 ? fractionalRefAt : Math.floor(nowSecFloat) - 6 + 0.42;

  const initialPageOps = [
    {
      id: 'op_done_frac',
      op_id: 'op_done_frac',
      n: 1,
      kind: 'say',
      topic_id: 'tB',
      payload: { text: '小数秒自动消失测试' },
      state: 'done',
      message: '已开下一轮',
      created_at: safeRefAt - 1,
      updated_at: safeRefAt,
      finished_at: safeRefAt,
      rev: 2,
    },
    {
      id: 'op_fail_stay',
      op_id: 'op_fail_stay',
      n: 2,
      kind: 'say',
      topic_id: 'tB',
      payload: { text: '保留失败条' },
      state: 'failed',
      message: '请手动重发',
      created_at: safeRefAt - 10,
      updated_at: safeRefAt - 10,
      rev: 2,
    },
  ];

  const { view } = createHarness({ initialPath: '/topics/tB', initialPageOps });
  const { container } = view;

  await waitFor(() => {
    assert.ok(container.querySelector('[data-page-op-id="op_done_frac"]'));
  });
  assert.ok(container.querySelector('[data-page-op-id="op_fail_stay"]'));

  // 不做任何交互，等待定时器到点自动把浮点时间戳 done 条目收起，失败条不受影响
  await waitFor(
    () => {
      assert.equal(Boolean(container.querySelector('[data-page-op-id="op_done_frac"]')), false);
    },
    { timeout: 3500 },
  );
  assert.ok(
    container.querySelector('[data-page-op-id="op_fail_stay"]'),
    '已办完回执自动消失后，失败回执条必须保持保留',
  );
});
