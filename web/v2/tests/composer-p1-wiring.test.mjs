// Covey 2.0 聊天框高频提效套件真实挂载集成测试（桌面与手机 390px）：
// 覆盖 + 附件菜单（+ ↔ ×）、真实上传成功/404 诚实降级与单点移除、
// @ / # 三合一键盘/菜单唤出与 /stop 走真实 stop、上下文环与 /compact 真实发送、
// 5 档托管权限盾牌与「先等我」hold_auto、以及 390px 手机贴底抽屉交互。
import { after, beforeEach, test } from 'node:test';
import './dom-setup.mjs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React, { act } from 'react';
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
  withTopicAutonomy = null,
  uploadMode = 'unsupported',
  otherRun = false,
  gate = null,
  onTopicRender = null,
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
    ...(withTopicAutonomy ? withTopicAutonomy : {}),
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
    active_runs: [
      ...(running ? [mainTurn] : []),
      ...(otherRun
        ? [
            {
              id: '900',
              job_id: 900,
              job_key: 'jk_900',
              topic_id: 't2',
              track: 0,
              status: 'running',
              started_at: NOW - 9,
              created_at: NOW - 9,
              updated_at: NOW - 1,
              rev: 1,
            },
          ]
        : []),
    ],
    checkpoints: otherRun
      ? [
          {
            id: 'jk_900',
            job_key: 'jk_900',
            topic_id: 't2',
            phase: '别的话题在做',
            artifacts: ['other-topic-secret-report.md'],
            updated_at: NOW,
            rev: 1,
          },
        ]
      : [],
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
      if (gate) await gate.promise;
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

  const topicElement = onTopicRender
    ? React.createElement(
        React.Profiler,
        { id: 'topic-page-probe', onRender: onTopicRender },
        React.createElement(TopicPage),
      )
    : React.createElement(TopicPage);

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
              element: topicElement,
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

  // 2) 上传接口返回 200 时，因后端 say 仍不支持附件字段，必须照样阻断发送且保留芯片不悄悄清空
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
  assert.ok(okHarness.view.container.querySelector('[data-composer-upload-hint]'));
  const okInput = okHarness.view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(okInput, { target: { value: '请看这个文件' } });
  fireEvent.keyDown(okInput, { key: 'Enter' });
  assert.equal(okHarness.sentOps.length, 0, 'say 未支持附件字段前，即使 200 也绝不能发出并丢掉文件');
  assert.ok(okHarness.view.container.querySelector('[data-attachment-kind="file"]'), '被阻断的文件标签不得被清空');

  // 单点移除该本地文件后，文字消息可正常发送
  fireEvent.click(okHarness.view.container.querySelector('[data-attachment-remove]'));
  await waitFor(() => assert.equal(okHarness.view.container.querySelector('[data-attachment-chip]'), null));
  fireEvent.keyDown(okInput, { key: 'Enter' });
  await waitFor(() => assert.equal(okHarness.sentOps.length, 1));
  assert.equal(okHarness.sentOps[0].req.kind, 'say');
  assert.equal(okHarness.sentOps[0].req.payload.text, '请看这个文件');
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

  // 3) 输入 / 唤出指令页签并回显实时值（不含假 /compact），点 /stop 发真实 stop 写操作（非 say）
  fireEvent.change(textarea, { target: { value: '/', selectionStart: 1 } });
  await waitFor(() => {
    const tri = document.querySelector('[data-composer-panel="tri"]');
    assert.ok(tri && tri.getAttribute('data-tri-tab') === 'slash');
  });
  assert.match(document.querySelector('[data-tri-item="slash:effort"]').textContent, /高/);
  assert.match(document.querySelector('[data-tri-item="slash:model"]').textContent, /Claude Opus 4\.6/);
  assert.equal(document.querySelector('[data-tri-item="slash:compact"]'), null, '直连暂不支持压缩，不应出现假 /compact 项');

  fireEvent.click(document.querySelector('[data-tri-item="slash:stop"]'));
  await waitFor(() => assert.equal(sentOps.length, 2));
  assert.equal(sentOps[1].req.kind, 'stop');
  assert.equal(sentOps[1].req.payload.target_job_id, '502');
});

test('test_p1_context_ring_honest_without_fake_compact：零假百分比、真实 5 段细账与直连不支持压缩直白提示', async () => {
  // 1) 无上报数据态：展示「上下文」且不编假百分比，绝不提供假 /compact 发送钮
  const emptyHarness = createP1Harness({ withContextData: false });
  await waitFor(() => assert.ok(emptyHarness.view.container.querySelector('[data-composer-context-btn]')));
  const emptyBtn = emptyHarness.view.container.querySelector('[data-composer-context-btn]');
  assert.equal(emptyBtn.getAttribute('data-ctx-state'), 'unavailable');
  assert.equal(emptyBtn.textContent.trim(), '上下文');
  fireEvent.click(emptyBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-context-breakdown="unavailable"]')));
  const noteEl = document.querySelector('[data-context-compact-unsupported="true"]');
  assert.ok(noteEl);
  assert.match(noteEl.textContent, /快到窗口上限时，Harness 会自己压缩，会话照常接着用；目前没有手动压缩入口。/);
  assert.equal(noteEl.querySelector('a'), null, '压缩说明处不应再放前往旧页面链接');
  assert.equal(document.querySelector('[data-compact-submit]'), null);
  assert.equal(document.querySelector('[data-compact-focus-input]'), null);

  // 2) 有真实 5 段细账态：准确呈现 128k / 200k (64%) 与 5 段，同样诚实说明暂不支持发起压缩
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
  assert.ok(document.querySelector('[data-context-compact-unsupported="true"]'));
  assert.equal(document.querySelector('[data-compact-submit]'), null);
});

test('test_p1_autonomy_unreported_question_and_hold_auto：未下发显暂未上报、问题卡显本卡按XX推进、切档预览与先等我真发 hold_auto', async () => {
  // 1) 未下发托管档位且无带档问题卡：盾牌、底部托盘、+ 菜单与面板全标「暂未上报」，绝不假显「跟随」
  const unreportedHarness = createP1Harness({ withHoldableQuestion: false });
  await waitFor(() => assert.ok(unreportedHarness.view.container.querySelector('[data-composer-autonomy-btn]')));
  const uBtn = unreportedHarness.view.container.querySelector('[data-composer-autonomy-btn]');
  assert.equal(uBtn.getAttribute('data-autonomy-mode'), 'unreported');
  assert.match(uBtn.getAttribute('aria-label'), /暂未上报/);
  assert.match(unreportedHarness.view.container.querySelector('[data-subtray-autonomy]').textContent, /托管：暂未上报/);
  fireEvent.click(uBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="autonomy"]')));
  const uPanel = document.querySelector('[data-composer-panel="autonomy"]');
  assert.match(uPanel.textContent, /暂未上报/);
  assert.equal(uPanel.textContent.includes('生效中'), false, '未下发时任何档位卡均不得标生效中');

  // 2) 话题未下发但有带档位可暂停问题卡：标「本卡按标准推进」（不冒充话题生效中），可切预览并真点先等我
  cleanup();
  topicDraftStore.set('t1', '');
  const { sentOps, view } = createP1Harness({ withHoldableQuestion: true });
  const { container } = view;

  await waitFor(() => {
    const btn = container.querySelector('[data-composer-autonomy-btn]');
    assert.ok(btn && btn.getAttribute('data-autonomy-mode') === 'standard');
  });

  const shieldBtn = container.querySelector('[data-composer-autonomy-btn]');
  assert.match(shieldBtn.getAttribute('aria-label'), /本卡按标准推进/);
  assert.match(container.querySelector('[data-subtray-autonomy]').textContent, /本卡按标准推进/);
  fireEvent.click(shieldBtn);
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="autonomy"]')));
  const qPanel = document.querySelector('[data-composer-panel="autonomy"]');
  assert.match(qPanel.textContent, /本卡按标准推进/);
  assert.equal(qPanel.textContent.includes('生效中'), false, '问题卡档位不得标为话题生效中');

  // 切换预览到信任档：图标模式属性与警告色即时变化并写清拦截边界
  fireEvent.click(document.querySelector('[data-autonomy-option="trust"]'));
  assert.equal(shieldBtn.getAttribute('data-autonomy-mode'), 'trust');
  assert.equal(shieldBtn.getAttribute('data-autonomy-tone'), 'warn');
  assert.equal(shieldBtn.getAttribute('data-preview-active'), 'true');
  assert.match(document.querySelector('[data-composer-panel="autonomy"]').textContent, /拦截边界/);

  // 恢复真实显示回到本卡按标准推进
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

  // 从 + 抽屉一键切换上下文抽屉；未上报态下手机 + 菜单里上下文角标显「暂未上报」、图片说明写明暂不能发出
  cleanup();
  topicDraftStore.set('t1', '');
  const uMob = createP1Harness({ mobile: true, withContextData: false });
  await waitFor(() => assert.ok(uMob.view.container.querySelector('[data-composer-plus-btn]')));
  fireEvent.click(uMob.view.container.querySelector('[data-composer-plus-btn]'));
  await waitFor(() => assert.ok(document.querySelector('[data-plus-action="context"]')));
  assert.match(document.querySelector('[data-plus-action="context"]').textContent, /暂未上报/);
  assert.match(document.querySelector('[data-plus-action="image"]').textContent, /暂不能随消息发出/);
  fireEvent.click(document.querySelector('[data-plus-action="context"]'));
  await waitFor(() => {
    const sheet = document.querySelector('[data-composer-overlay="context"]');
    assert.ok(sheet && sheet.getAttribute('data-side') === 'bottom');
  });
});

test('test_p1_mobile_390_typing_keeps_focus_no_truncation：手机 390px 连续键入 #/@// 不弹抽屉不抢焦点、输入完整无截断，+ 菜单照常进带筛选框抽屉', async () => {
  const { view } = createP1Harness({ mobile: true });
  const { container } = view;
  await waitFor(() => assert.ok(container.querySelector('[data-topic-input="t1"]')));
  const el = container.querySelector('[data-topic-input="t1"]');

  const typeCharByChar = (phrase) => {
    el.focus();
    let cur = '';
    for (const ch of phrase) {
      cur += ch;
      fireEvent.change(el, { target: { value: cur, selectionStart: cur.length } });
      assert.equal(document.activeElement, el, `键入「${cur}」时焦点不得被抽屉抢走`);
      assert.equal(document.querySelector('[data-composer-panel="tri"]'), null, `手机键入「${cur}」不得自动弹模态抽屉`);
    }
    assert.equal(el.value, phrase);
  };

  typeCharByChar('fix #12 now');
  fireEvent.change(el, { target: { value: '', selectionStart: 0 } });
  typeCharByChar('@xiaowang look');
  fireEvent.change(el, { target: { value: '', selectionStart: 0 } });
  typeCharByChar('see /mnt/a/b.log');

  // 从 + 菜单显式打开 @ / # 贴底抽屉时仍带筛选框且正常工作
  fireEvent.click(container.querySelector('[data-composer-plus-btn]'));
  await waitFor(() => assert.ok(document.querySelector('[data-plus-action="hash"]')));
  fireEvent.click(document.querySelector('[data-plus-action="hash"]'));
  await waitFor(() => {
    const sheet = document.querySelector('[data-composer-overlay="tri"]');
    assert.ok(sheet && sheet.getAttribute('data-side') === 'bottom');
    assert.ok(document.querySelector('[data-tri-search="true"]'));
  });
});

test('test_p1_topic_page_zero_rerender_on_other_topic_and_run_updates：别的话题与别的话题在跑任务各更新 60 次，当前 TopicPage 0 次重渲染', async () => {
  let commits = 0;
  const { store, view } = createP1Harness({
    otherRun: true,
    onTopicRender: () => {
      commits += 1;
    },
  });
  await waitFor(() => assert.ok(view.container.querySelector('[data-topic-composer="t1"]')));
  await new Promise((r) => setTimeout(r, 80));

  commits = 0;
  let seq = 100;
  for (let i = 1; i <= 60; i += 1) {
    seq += 1;
    store.applyDelta({
      t: 'delta',
      generation: 'gen-p1',
      seq,
      entity: 'topic',
      id: 't2',
      op: 'upsert',
      rev: i + 10,
      patch: { title: `别的话题更新 ${i}`, updated_at: NOW + i },
    });
    store.flush();
  }
  await new Promise((r) => setTimeout(r, 80));
  assert.equal(commits, 0, `别的话题更新 60 次时本话题页应 0 次重渲染，实际 ${commits} 次`);

  commits = 0;
  for (let i = 1; i <= 60; i += 1) {
    seq += 1;
    store.applyDelta({
      t: 'delta',
      generation: 'gen-p1',
      seq,
      entity: 'turn',
      id: '900',
      op: 'upsert',
      rev: i + 10,
      patch: {
        job_key: 'jk_900',
        topic_id: 't2',
        status: 'running',
        updated_at: NOW + 100 + i,
        live_state: { stage: 'tool_running', stage_since: NOW, started_at: NOW - 9, label: `步骤 ${i}` },
      },
    });
    store.flush();
  }
  await new Promise((r) => setTimeout(r, 80));
  assert.equal(commits, 0, `别的话题在跑任务更新 60 次时本话题页应 0 次重渲染，实际 ${commits} 次`);
});

test('test_p1_hash_panel_isolates_current_topic_checkpoints：# 面板仅读本话题轮次检查点，绝不串入别的话题产物（R1）', async () => {
  const { view } = createP1Harness({ otherRun: true });
  await waitFor(() => assert.ok(view.container.querySelector('[data-topic-input="t1"]')));
  await new Promise((r) => setTimeout(r, 60));
  const el = view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(el, { target: { value: '#', selectionStart: 1 } });
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="tri"]')));
  const items = [...document.querySelectorAll('[data-tri-item]')].map((b) => b.textContent ?? '');
  assert.equal(
    items.some((txt) => txt.includes('other-topic-secret')),
    false,
    `# 面板串入了别的话题产物: ${JSON.stringify(items)}`,
  );
  assert.equal(
    items.some((txt) => txt.includes('capture-1440.png') || txt.includes('delivery-report.md')),
    true,
    '# 面板应正常展示本话题自身产物',
  );
});

test('test_p1_tri_edge_cases_R2_R3_R4_R5_R7：发送清忽略标记、无匹配回车收起、按已发编号移除引用、空闲 /stop 非静默与带引用 /stop 仍停任务', async () => {
  // R2: Esc 收起后发送，下一条消息开头键入 @ 能重新唤出面板
  const h2 = createP1Harness();
  await waitFor(() => assert.ok(h2.view.container.querySelector('[data-topic-input="t1"]')));
  const el2 = h2.view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(el2, { target: { value: '@小王', selectionStart: 3 } });
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="tri"]')));
  fireEvent.keyDown(el2, { key: 'Escape' });
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));
  fireEvent.keyDown(el2, { key: 'Enter' });
  await waitFor(() => assert.equal(h2.sentOps.length, 1));
  await waitFor(() => assert.equal(el2.value, ''));
  fireEvent.change(el2, { target: { value: '@', selectionStart: 1 } });
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="tri"]')), 'R2: 发送后再次键入 @ 必须重新唤出面板');

  // R3: 无匹配项的 @ 回车发送后面板随之收起
  cleanup();
  topicDraftStore.set('t1', '');
  const h3 = createP1Harness();
  await waitFor(() => assert.ok(h3.view.container.querySelector('[data-topic-input="t1"]')));
  const el3 = h3.view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(el3, { target: { value: '@没有这个人', selectionStart: 6 } });
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="tri"]')));
  fireEvent.keyDown(el3, { key: 'Enter' });
  await waitFor(() => assert.equal(h3.sentOps.length, 1));
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));

  // R4: 发送途中新加引用，仅移除已发出的 ref:a，保留新加的 ref:b
  cleanup();
  topicDraftStore.set('t1', '');
  topicAttachmentStore.clear('t1');
  let release;
  const gate = { promise: new Promise((r) => { release = r; }) };
  const h4 = createP1Harness({ gate });
  await waitFor(() => assert.ok(h4.view.container.querySelector('[data-topic-input="t1"]')));
  const el4 = h4.view.container.querySelector('[data-topic-input="t1"]');
  act(() => {
    topicAttachmentStore.add('t1', {
      id: 'ref:a',
      kind: 'ref',
      refKind: 'file',
      key: 'a',
      label: 'a.ts',
      detail: '',
      textToken: '[引用文件：a.ts]',
    });
  });
  fireEvent.change(el4, { target: { value: '第一条', selectionStart: 3 } });
  fireEvent.keyDown(el4, { key: 'Enter' });
  await waitFor(() => assert.equal(h4.sentOps.length, 1));
  act(() => {
    topicAttachmentStore.add('t1', {
      id: 'ref:b',
      kind: 'ref',
      refKind: 'file',
      key: 'b',
      label: 'b.ts',
      detail: '',
      textToken: '[引用文件：b.ts]',
    });
  });
  release();
  await waitFor(() => assert.equal(el4.value, ''));
  assert.deepEqual(
    topicAttachmentStore.get('t1').map((a) => a.id),
    ['ref:b'],
  );

  // R5: 空闲时输入 /stop 回车不静默，面板随之收起且不误发 say
  cleanup();
  topicDraftStore.set('t1', '');
  topicAttachmentStore.clear('t1');
  const h5 = createP1Harness({ running: false });
  await waitFor(() => assert.ok(h5.view.container.querySelector('[data-topic-input="t1"]')));
  const el5 = h5.view.container.querySelector('[data-topic-input="t1"]');
  fireEvent.change(el5, { target: { value: '/stop', selectionStart: 5 } });
  await waitFor(() => assert.ok(document.querySelector('[data-composer-panel="tri"]')));
  fireEvent.keyDown(el5, { key: 'Enter' });
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));
  assert.equal(h5.sentOps.length, 0);

  // R7: 带引用标签时先收起面板再发 /stop 仍走 kind=stop
  cleanup();
  topicDraftStore.set('t1', '');
  topicAttachmentStore.clear('t1');
  const h7 = createP1Harness({ running: true });
  await waitFor(() => assert.ok(h7.view.container.querySelector('[data-composer-stop]')));
  const el7 = h7.view.container.querySelector('[data-topic-input="t1"]');
  act(() => {
    topicAttachmentStore.add('t1', {
      id: 'ref:a',
      kind: 'ref',
      refKind: 'file',
      key: 'a',
      label: 'a.ts',
      detail: '',
      textToken: '[引用文件：a.ts]',
    });
  });
  fireEvent.change(el7, { target: { value: '/stop', selectionStart: 5 } });
  fireEvent.keyDown(el7, { key: 'Escape' });
  fireEvent.keyDown(el7, { key: 'Enter' });
  await waitFor(() => assert.equal(h7.sentOps.length, 1));
  assert.equal(h7.sentOps[0].req.kind, 'stop');
});

test('test_p1_running_tri_no_match_ctrl_enter_queues_and_arrow_passes：运行中无匹配面板按 ⌘Enter/Ctrl+Enter 走 queue 且无匹配时 ↑↓ 放行光标', async () => {
  const { sentOps, view } = createP1Harness({ running: true });
  const { container } = view;
  await waitFor(() => assert.ok(container.querySelector('[data-composer-stop]')));
  const el = container.querySelector('[data-topic-input="t1"]');

  // 1) 运行中、面板开着、无匹配项：↑↓ 不被拦截（defaultPrevented=false），Ctrl+Enter 走 queue 且关面板
  fireEvent.change(el, { target: { value: '看下 #12zzz', selectionStart: 9 } });
  await waitFor(() => {
    const tri = document.querySelector('[data-composer-panel="tri"]');
    assert.ok(tri && tri.getAttribute('data-tri-tab') === 'hash');
  });
  const upEv = new window.KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true, cancelable: true });
  const downEv = new window.KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true, cancelable: true });
  el.dispatchEvent(upEv);
  el.dispatchEvent(downEv);
  assert.equal(upEv.defaultPrevented, false, '无匹配项时 ArrowUp 应放行给多行输入框移动光标');
  assert.equal(downEv.defaultPrevented, false, '无匹配项时 ArrowDown 应放行给多行输入框移动光标');

  fireEvent.keyDown(el, { key: 'Enter', ctrlKey: true });
  await waitFor(() => assert.equal(sentOps.length, 1));
  assert.equal(sentOps[0].req.kind, 'say');
  assert.equal(sentOps[0].req.payload.text, '看下 #12zzz');
  assert.equal(sentOps[0].req.payload.delivery, 'queue');
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));

  // 2) 运行中、面板开着且有匹配项：⌘Enter（metaKey）同样直接走 queue
  fireEvent.change(el, { target: { value: '看下 #', selectionStart: 4 } });
  await waitFor(() => assert.ok(document.querySelector('[data-tri-item]')));
  fireEvent.keyDown(el, { key: 'Enter', metaKey: true });
  await waitFor(() => assert.equal(sentOps.length, 2));
  assert.equal(sentOps[1].req.payload.delivery, 'queue');
  await waitFor(() => assert.equal(document.querySelector('[data-composer-panel="tri"]'), null));
});
