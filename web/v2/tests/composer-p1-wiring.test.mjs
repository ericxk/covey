// Covey 2.0 聊天框高频提效套件真实挂载集成测试（桌面与手机 390px）：
// 覆盖 + 附件菜单（+ ↔ ×）、真实上传成功/404 诚实降级与单点移除、
// @ / # 三合一键盘/菜单唤出与 /stop 走真实 stop、上下文环与 /compact 真实发送、
// 5 档托管权限盾牌与「先等我」hold_auto、以及 390px 手机贴底抽屉交互。
import { after, beforeEach, test } from 'node:test';
import './dom-setup.mjs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React from 'react';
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
      name: 'v2-p1-wiring-css-stub',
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
  { topicAttachmentStore },
  { HubRequestError },
] = await Promise.all([
  viteServer.ssrLoadModule('/v2/src/store/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/WorkspaceContext.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/TopicPage.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/topic/composerDrafts.ts'),
  viteServer.ssrLoadModule('/v2/src/features/topic/composerAttachments.ts'),
  viteServer.ssrLoadModule('/v2/src/net/index.ts'),
]);

const NOW = 1_700_000_000;
let mobileMatch = false;

function installMatchMediaStub() {
  window.matchMedia = (query) => ({
    matches: query.includes('max-width: 767px') ? mobileMatch : false,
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

function createP1Harness({
  mobile = false,
  running = false,
  withContextData = false,
  withHoldableQuestion = false,
  uploadMode = 'unsupported',
} = {}) {
  mobileMatch = mobile;
  installMatchMediaStub();

  const store = new EntityStore('light');
  const mainTurn = {
    id: '502',
    job_id: 502,
    job_key: 'jk_502',
    topic_id: 't1',
    track: 0,
    status: running ? 'running' : 'done',
    backend: 'claude',
    effort: 'high',
    model: 'claude-opus-4-6',
    started_at: NOW - 40,
    created_at: NOW - 40,
    updated_at: NOW - 1,
    ...(running
      ? {
          live_state: {
            stage: 'tool_running',
            stage_since: NOW - 5,
            started_at: NOW - 40,
            label: '跑单测',
          },
        }
      : { finished_at: NOW - 5, text: '上一轮已完成' }),
    user_text: '整理聊天框交互方案',
    artifacts: [{ key: 'art_1', name: 'delivery-report.md', size: 3072 }],
    delivery: { commit: '4a49f6e91234', verified: '71/71 通过' },
    rev: 2,
  };

  const topic1 = {
    id: 't1',
    number: 3322,
    title: '聊天框效率套件',
    tone: running ? 'running' : 'idle',
    project_id: 'p1',
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: NOW,
    repos: [{ name: 'covey', branch: 'topic/T3322', mode: '写' }],
    ...(withContextData
      ? {
          session: {
            tokens: 128000,
            window: 200000,
            compactions: 1,
            breakdown: {
              estimated: true,
              items: [
                { key: 'tools', tokens: 64000, pct: 50 },
                { key: 'chat', tokens: 38000, pct: 30 },
                { key: 'system', tokens: 10000, pct: 8 },
                { key: 'rules', tokens: 9000, pct: 7 },
                { key: 'thinking', tokens: 7000, pct: 5 },
              ],
            },
          },
        }
      : {}),
    rev: 2,
    links: { old_page: 'https://example.com/old', feishu: 'https://example.com/feishu' },
  };

  const topic2 = {
    id: 't2',
    number: 3296,
    title: '聊天框核心改造',
    tone: 'idle',
    project_id: 'p1',
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: NOW - 60,
    rev: 1,
  };

  const openQuestions = withHoldableQuestion
    ? [
        {
          id: 'q1',
          token: 'tok_auto_1',
          topic_id: 't1',
          status: 'open',
          kind: 'decision',
          questions: [{ id: 'q1_0', prompt: '选择路线', options: [{ label: '方案 A' }] }],
          auto_advance_level: 'standard',
          auto_advance_label: '标准托管倒计时 8 分钟',
          auto_advance_holdable: true,
          created_at: NOW - 10,
          rev: 1,
        },
      ]
    : [];

  store.applyBootstrap({
    bot_id: 'bot_test',
    generation: 'gen-p1',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: NOW, copy_ok_at: NOW },
    desk_topics: [topic1, topic2],
    projects_summary: [
      {
        id: 'p1',
        title: 'Covey 产品与体验',
        mode: 'project',
        status: 'active',
        tone: running ? 'running' : 'idle',
        pending_count: openQuestions.length,
        running_count: running ? 1 : 0,
        updated_at: NOW,
        rev: 1,
      },
    ],
    active_runs: running ? [mainTurn] : [],
    timers: [{ id: 'bg_1', kind: 'bg', title: 'npm run build:v2', status: 'running', rev: 1 }],
    accounts: [
      { id: 'acc_1', harness: 'claude', provider: 'anthropic', label: '直连就绪', status: 'ok', rev: 1 },
    ],
    page_ops: [],
  });
  store.flush();

  const sentOps = [];
  const uploadCalls = [];
  let seq = 20;

  const hubClient = {
    async getTopic(topicId) {
      return store.getEntity('topic', topicId);
    },
    async getTopicTurns() {
      return {
        items: [mainTurn],
        checkpoints: [
          { job_key: 'jk_502', phase: '实现中', artifacts: ['capture-1440.png'], rev: 1 },
        ],
        questions: openQuestions,
        has_more: false,
      };
    },
    async getTurnSteps() {
      return { items: [], has_more: false };
    },
    async uploadBlob(data, contentType) {
      uploadCalls.push({ size: data?.size ?? 0, contentType });
      if (uploadMode === 'unsupported') {
        throw new HubRequestError(404, { code: 'not_found', message: 'not found' });
      }
      return { blob_id: 'blob_99', size: data?.size ?? 12 };
    },
    async sendOp(req, opId) {
      sentOps.push({ req, opId });
      seq += 1;
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-p1',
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

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient },
        React.createElement(
          MemoryRouter,
          { initialEntries: ['/topics/t1'] },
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

  return { store, sentOps, uploadCalls, view };
}

beforeEach(() => {
  cleanup();
  topicDraftStore.set('t1', '');
  topicAttachmentStore.clear('t1');
});

after(async () => {
  cleanup();
  await viteServer.close();
  window.close();
});

test('test_p1_plus_menu_and_attachment_upload_and_remove：+ 菜单旋转开关、404 诚实阻断/单点移除与 200 真实上传发送', async () => {
  // 1) 直连服务未开放上传（404）：诚实降级、阻断静默丢失、单点移除恢复
  const { sentOps, uploadCalls, view } = createP1Harness({ uploadMode: 'unsupported' });
  const { container } = view;

  await waitFor(() => assert.ok(container.querySelector('[data-composer-plus-btn]')));
  const plusBtn = container.querySelector('[data-composer-plus-btn]');
  assert.equal(plusBtn.getAttribute('data-open'), 'false');

  fireEvent.click(plusBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="plus"]')));
  assert.equal(plusBtn.getAttribute('data-open'), 'true');

  // 再次点 +（此时已旋转为 ×）关闭菜单
  fireEvent.click(plusBtn);
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="plus"]'), null));
  assert.equal(plusBtn.getAttribute('data-open'), 'false');

  // 通过文件选择器挑本地文件 -> 触发真实 uploadBlob -> 404 诚实标 unsupported
  const fileInput = container.querySelector('[data-composer-file-input]');
  const fakeFile = new File(['hello world'], 'report.log', { type: 'text/plain' });
  fireEvent.change(fileInput, { target: { files: [fakeFile] } });

  await waitFor(() => {
    const chip = container.querySelector('[data-attachment-kind="file"]');
    assert.ok(chip && chip.getAttribute('data-status') === 'unsupported');
  });
  assert.equal(uploadCalls.length, 1);
  assert.ok(container.querySelector('[data-composer-upload-hint]'));

  // 带不可发附件直接发送：必须阻断，不发出 say
  const textarea = container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(textarea, { target: { value: '请帮我查这份日志' } });
  fireEvent.keyDown(textarea, { key: 'Enter' });
  assert.equal(sentOps.length, 0);

  // 单点移除附件标签
  const removeBtn = container.querySelector('[data-attachment-remove]');
  fireEvent.click(removeBtn);
  await waitFor(() => assert.equal(container.querySelector('[data-attachment-chip]'), null));

  // 2) 上传接口就绪（200）：上传成功后发送带 blob 引用
  cleanup();
  topicDraftStore.set('t1', '');
  topicAttachmentStore.clear('t1');
  const okHarness = createP1Harness({ uploadMode: 'ok' });
  await waitFor(() => assert.ok(okHarness.view.container.querySelector('[data-composer-file-input]')));
  const okFile = new File(['content-ok'], 'note.txt', { type: 'text/plain' });
  fireEvent.change(okHarness.view.container.querySelector('[data-composer-file-input]'), {
    target: { files: [okFile] },
  });
  await waitFor(() => {
    const chip = okHarness.view.container.querySelector('[data-attachment-kind="file"]');
    assert.ok(chip && chip.getAttribute('data-status') === 'uploaded');
  });
  const okInput = okHarness.view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(okInput, { target: { value: '附件已传' } });
  fireEvent.keyDown(okInput, { key: 'Enter' });
  await waitFor(() => assert.equal(okHarness.sentOps.length, 1));
  assert.equal(okHarness.sentOps[0].req.kind, 'say');
  assert.match(okHarness.sentOps[0].req.payload.text, /\[附件：note\.txt（blob:blob_99）\]/);
});

test('test_p1_tri_panel_keyboard_triggers_and_real_stop：@/#// 键盘唤出、# 生成可移除标签并随 say 发送、/stop 走真实 stop', async () => {
  const { sentOps, view } = createP1Harness({ running: true, withContextData: true });
  const { container } = view;

  await waitFor(() => assert.ok(container.querySelector('[data-topic-input="t1"]')));
  const textarea = container.querySelector('[data-topic-input="t1"]');

  // 1) 输入 @ 唤出三合一面板（at 页签）并用 Enter 插入真实运行任务/话题引用
  fireEvent.change(textarea, { target: { value: '@', selectionStart: 1 } });
  await waitFor(() => {
    const tri = document.querySelector('[data-composer-panel="tri"]');
    assert.ok(tri && tri.getAttribute('data-tri-tab') === 'at');
  });
  fireEvent.keyDown(textarea, { key: 'ArrowDown' });
  fireEvent.keyDown(textarea, { key: 'Enter' });
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));
  assert.match(textarea.value, /@/);

  // 2) 输入 # 唤出产物与变更页签，选择真实产物生成顶部可移除标签，随 say 送出
  fireEvent.change(textarea, { target: { value: '请看 #', selectionStart: 4 } });
  await waitFor(() => {
    const tri = document.querySelector('[data-composer-panel="tri"]');
    assert.ok(tri && tri.getAttribute('data-tri-tab') === 'hash');
  });
  const artBtn = document.querySelector('[data-tri-item="artifact:art_1"]');
  assert.ok(artBtn, '应展示本话题真实产物 delivery-report.md');
  fireEvent.click(artBtn);

  await waitFor(() => {
    const chip = container.querySelector('[data-attachment-kind="ref"]');
    assert.ok(chip && chip.textContent.includes('delivery-report.md'));
  });
  fireEvent.keyDown(textarea, { key: 'Enter' });
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'say');
  assert.match(sentOps[0].req.payload.text, /\[引用产物：delivery-report\.md（任务 #502）\]/);

  // 3) 输入 / 唤出指令页签并回显实时值，点 /stop 发真实 stop 写操作（非 say）
  fireEvent.change(textarea, { target: { value: '/', selectionStart: 1 } });
  await waitFor(() => {
    const tri = document.querySelector('[data-composer-panel="tri"]');
    assert.ok(tri && tri.getAttribute('data-tri-tab') === 'slash');
  });
  assert.match(document.querySelector('[data-tri-item="slash:effort"]').textContent, /高/);
  assert.match(document.querySelector('[data-tri-item="slash:model"]').textContent, /Claude Opus 4\.6/);
  assert.match(document.querySelector('[data-tri-item="slash:compact"]').textContent, /64%/);

  fireEvent.click(document.querySelector('[data-tri-item="slash:stop"]'));
  await waitFor(() => assert.equal(sentOps.length, 2));
  assert.equal(sentOps[1].req.kind, 'stop');
  assert.equal(sentOps[1].req.payload.target_job_id, '502');
});

test('test_p1_context_ring_and_inline_compact：零假百分比降级、真实 5 段细账与填保留要点真实发送 /compact', async () => {
  // 1) 无上报数据态：展示「上下文」且不编假百分比
  const emptyHarness = createP1Harness({ withContextData: false });
  await waitFor(() => assert.ok(emptyHarness.view.container.querySelector('[data-composer-context-btn]')));
  const emptyBtn = emptyHarness.view.container.querySelector('[data-composer-context-btn]');
  assert.equal(emptyBtn.getAttribute('data-ctx-state'), 'unavailable');
  assert.equal(emptyBtn.textContent.trim(), '上下文');
  fireEvent.click(emptyBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-context-breakdown="unavailable"]')));

  // 2) 有真实 5 段细账态 + 填保留要点真实发送 /compact
  cleanup();
  topicDraftStore.set('t1', '');
  const fullHarness = createP1Harness({ running: true, withContextData: true });
  await waitFor(() => assert.ok(fullHarness.view.container.querySelector('[data-composer-context-btn]')));
  const fullBtn = fullHarness.view.container.querySelector('[data-composer-context-btn]');
  assert.equal(fullBtn.getAttribute('data-ctx-state'), 'full');
  assert.equal(fullBtn.textContent.trim(), '64%');

  fireEvent.click(fullBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-context-breakdown="real"]')));
  assert.match(document.querySelector('[data-context-header-value]').textContent, /128k \/ 200k \(64%\)/);

  const focusInput = document.querySelector('[data-compact-focus-input]');
  fireEvent.change(focusInput, { target: { value: '保留架构取舍结论与回归清单' } });
  fireEvent.click(document.querySelector('[data-compact-submit]'));

  await waitFor(() => assert.equal(fullHarness.sentOps.length, 1));
  assert.equal(fullHarness.sentOps[0].req.kind, 'say');
  assert.equal(fullHarness.sentOps[0].req.payload.text, '/compact 保留架构取舍结论与回归清单');
  assert.equal(fullHarness.sentOps[0].req.payload.delivery, 'queue');
});

test('test_p1_autonomy_shield_modes_and_real_hold_auto：5 档盾牌切图标/写清拦截边界，并真实调用先等我 hold_auto', async () => {
  const { sentOps, view } = createP1Harness({ withHoldableQuestion: true });
  const { container } = view;

  await waitFor(() => {
    const btn = container.querySelector('[data-composer-autonomy-btn]');
    assert.ok(btn && btn.getAttribute('data-autonomy-mode') === 'standard');
  });

  const shieldBtn = container.querySelector('[data-composer-autonomy-btn]');
  fireEvent.click(shieldBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="autonomy"]')));

  // 切换预览到信任档：图标模式属性与警告色即时变化并写清拦截边界
  fireEvent.click(document.querySelector('[data-autonomy-option="trust"]'));
  assert.equal(shieldBtn.getAttribute('data-autonomy-mode'), 'trust');
  assert.equal(shieldBtn.getAttribute('data-autonomy-tone'), 'warn');
  assert.equal(shieldBtn.getAttribute('data-preview-active'), 'true');
  assert.match(document.querySelector('[data-composer-panel="autonomy"]').textContent, /拦截边界/);

  // 恢复真实显示回到 standard
  fireEvent.click(document.querySelector('[data-composer-reset-autonomy]'));
  assert.equal(shieldBtn.getAttribute('data-autonomy-mode'), 'standard');
  assert.equal(shieldBtn.getAttribute('data-preview-active'), 'false');

  // 点击真实「先等我」按钮 -> 发 answer { token, hold_auto: true }
  const holdBtn = document.querySelector('[data-autonomy-hold-now]');
  assert.ok(holdBtn, '存在可暂停问题卡时应出现「先等我」按钮');
  fireEvent.click(holdBtn);
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'answer');
  assert.equal(sentOps[0].req.payload.token, 'tok_auto_1');
  assert.equal(sentOps[0].req.payload.hold_auto, true);
});

test('test_p1_mobile_390_bottom_drawers_and_touch_hit：手机 390px 收起胶囊展开贴底抽屉且按钮全带 v2-hit', async () => {
  const { view } = createP1Harness({ mobile: true, withContextData: true });
  const { container } = view;

  await waitFor(() => assert.ok(container.querySelector('[data-topic-composer="t1"]')));
  const box = container.querySelector('[data-topic-composer="t1"]');
  assert.equal(box.getAttribute('data-mobile-collapsed'), 'true');

  // 所有底栏按钮均携带 v2-hit 保证 >= 44px 点击热区
  const barButtons = box.querySelectorAll('.v2-comp-bar button');
  assert.ok(barButtons.length >= 4);
  for (const btn of barButtons) {
    assert.equal(btn.classList.contains('v2-hit'), true, `按钮缺少 v2-hit: ${btn.getAttribute('aria-label')}`);
  }

  // 点击 + 打开手机贴底抽屉（Drawer side="bottom"）
  fireEvent.click(container.querySelector('[data-composer-plus-btn]'));
  await waitFor(() => {
    const sheet = document.querySelector('[data-composer-overlay="plus"]');
    assert.ok(sheet && sheet.getAttribute('data-side') === 'bottom');
  });

  // 从 + 抽屉一键切换上下文抽屉
  fireEvent.click(document.querySelector('[data-plus-action="context"]'));
  await waitFor(() => {
    const sheet = document.querySelector('[data-composer-overlay="context"]');
    assert.ok(sheet && sheet.getAttribute('data-side') === 'bottom');
  });
});
