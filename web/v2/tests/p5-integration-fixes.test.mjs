// 包 5 联调三项缺陷回归测试：
// 1) 多机器人上下文一致性（非默认 bot 的详情、答题、停止与同代重取禁静默切 bot）；
// 2) WS 普通重连使已缓存步骤失效，已展开/运行中任务按需从 after_seq=0 重拉；
// 3) 补充说明去空白 20,000 字上限（normal/skip/delegate）与 400 失败/修改后换新 op_id、仅无回音未改沿用原 op_id。
import { after, beforeEach, test } from 'node:test';
import { testDom } from './dom-setup.mjs';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import React, { act } from 'react';
import { cleanup, fireEvent, render, waitFor } from '@testing-library/react';
import { createServer } from 'vite';
import {
  ANSWER_NOTE_MAX_CHARS,
  OP_ID_HEADER,
  buildAnswerOpRequest,
  validateAnswerNote,
  validateStep1OpRequest,
} from '@v2/shared';
import { createHubClient, extractBotIdFromSearch, HubRequestError } from '@v2/net';
import { EntityStore } from '@v2/store';
import { WorkspaceEngine } from '../src/features/runtime/mockWorkspace.ts';
import {
  canSubmitDelegateWithNote,
  canSubmitQuestionForm,
  canSubmitSkipWithNote,
} from '../src/features/cockpit/questionCardLogic.ts';

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const V2_SRC = path.join(WEB_ROOT, 'v2', 'src');

// 仅借 Vite 的 TSX 编译与 @v2 别名加载真实 React 组件，不监听文件、不启动端口
const viteServer = await createServer({
  configFile: false,
  root: WEB_ROOT,
  server: { middlewareMode: true, watch: null },
  appType: 'custom',
  logLevel: 'silent',
  resolve: {
    alias: {
      '@v2': V2_SRC,
    },
  },
  plugins: [
    {
      name: 'v2-test-ignore-css',
      load(id) {
        if (id.endsWith('.css')) return 'export default {};';
        return null;
      },
    },
  ],
});

const [
  { StoreProvider, EntityStore: ViteEntityStore },
  { FeatureWorkspaceProvider, useWorkspace },
  { ProcessCard },
  { QuestionCard },
  { HubWsClient: ViteHubWsClient, HubRequestError: ViteHubRequestError },
  { App },
] = await Promise.all([
  viteServer.ssrLoadModule('/v2/src/store/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/WorkspaceContext.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/runtime/ProcessCard.tsx'),
  viteServer.ssrLoadModule('/v2/src/features/cockpit/QuestionCard.tsx'),
  viteServer.ssrLoadModule('/v2/src/net/index.ts'),
  viteServer.ssrLoadModule('/v2/src/App.tsx'),
  // 预热懒加载页面模块，避免高负载下 React.lazy 首次编译超时
  viteServer.ssrLoadModule('/v2/src/features/cockpit/index.ts'),
  viteServer.ssrLoadModule('/v2/src/features/topic/index.ts'),
]);

beforeEach(() => {
  cleanup();
  testDom.window.localStorage.clear();
  testDom.window.sessionStorage.clear();
});

after(async () => {
  cleanup();
  await viteServer.close();
  testDom.window.close();
});

class FakeWebSocket {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.readyState = 0;
    this.sent = [];
    this.onopen = null;
    this.onmessage = null;
    this.onerror = null;
    this.onclose = null;
    FakeWebSocket.instances.push(this);
  }

  send(data) {
    this.sent.push(JSON.parse(data));
  }

  close(code = 1000) {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.onclose?.({ code });
  }

  emitOpen() {
    this.readyState = 1;
    this.onopen?.({});
  }

  emitFrame(frame) {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }

  emitClose(code) {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function jsonResp(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

// ── 问题 1：多机器人一致性 ────────────────────────────────────────────────────

test('[缺陷 1] 非默认机器人锁定后，所有 REST 与 /ops 统一带 bot_id，答题与停止不串台且同代重取不静默换 bot', async (t) => {
  const now = 1_700_000_000;
  const origFetch = globalThis.fetch;
  const requestedUrls = [];
  const opsByBot = { bot_alpha: [], bot_beta: [] };
  let alphaMounted = false;
  let forceBadSameGenBot = false;

  assert.equal(extractBotIdFromSearch('?bot_id=bot_beta'), 'bot_beta');
  assert.equal(
    extractBotIdFromSearch('?returnTo=%2Ftopics%2Ft_beta%3Fbot_id%3Dbot_beta%23turn-1'),
    'bot_beta',
  );
  assert.equal(extractBotIdFromSearch('?foo=1'), null);

  globalThis.fetch = async (url, init = {}) => {
    const parsed = new URL(String(url), 'http://localhost');
    requestedUrls.push({
      method: init.method ?? 'GET',
      path: parsed.pathname,
      botId: parsed.searchParams.get('bot_id'),
    });
    // 模拟后端 state_bridge.resolve：未传 bot_id 时回落到字典序首台（bot_alpha 挂载后就是 bot_alpha）
    const resolvedBot = parsed.searchParams.get('bot_id') || (alphaMounted ? 'bot_alpha' : 'bot_beta');

    if (parsed.pathname === '/api/v1/bootstrap') {
      if (forceBadSameGenBot) {
        return jsonResp({
          bot_id: 'bot_alpha',
          generation: 'gen-beta-1',
          head_seq: 12,
          min_seq: 1,
          desk_topics: [],
        });
      }
      if (resolvedBot === 'bot_beta') {
        return jsonResp({
          bot_id: 'bot_beta',
          generation: 'gen-beta-1',
          head_seq: 10,
          min_seq: 1,
          bridge: { online: true, at: now },
          desk_topics: [
            {
              id: 't_beta',
              number: 202,
              title: '非默认机器人任务',
              tone: 'running',
              project_id: null,
              custody: 'owner',
              pinned_at: null,
              unread: false,
              dismissed: false,
              updated_at: now,
              rev: 1,
            },
          ],
        });
      }
      return jsonResp({
        bot_id: 'bot_alpha',
        generation: 'gen-alpha-1',
        head_seq: 99,
        min_seq: 1,
        desk_topics: [],
      });
    }

    if (parsed.pathname === '/api/v1/topics/t_beta' || parsed.pathname === '/api/v1/topics/by-number/202') {
      if (resolvedBot !== 'bot_beta') return jsonResp({ code: 'not_found', message: 'not on alpha' }, 404);
      return jsonResp({
        id: 't_beta',
        number: 202,
        title: '非默认机器人任务',
        tone: 'running',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 2,
      });
    }

    if (parsed.pathname === '/api/v1/topics/t_beta/turns') {
      if (resolvedBot !== 'bot_beta') return jsonResp({ code: 'not_found', message: 'not on alpha' }, 404);
      return jsonResp({
        items: [
          {
            id: '501',
            job_key: 'jk_beta_501',
            topic_id: 't_beta',
            track: 0,
            status: 'running',
            started_at: now - 10,
            rev: 1,
          },
        ],
        has_more: false,
        checkpoints: [],
        questions: [],
      });
    }

    if (parsed.pathname === '/api/v1/turns/jk_beta_501/steps') {
      if (resolvedBot !== 'bot_beta') return jsonResp({ code: 'not_found', message: 'not on alpha' }, 404);
      return jsonResp({
        items: [{ job_key: 'jk_beta_501', step_seq: 1, kind: 'tool', status: 'running', payload: { title: '分析' } }],
        has_more: false,
      });
    }

    if (parsed.pathname === '/api/v1/questions/tok_beta_01') {
      if (resolvedBot !== 'bot_beta') return jsonResp({ code: 'not_found', message: 'not on alpha' }, 404);
      return jsonResp({
        id: 'q_beta',
        token: 'tok_beta_01',
        topic_id: 't_beta',
        project_id: null,
        title: '非默认机器人确认题',
        status: 'open',
        created_at: now,
        rev: 1,
      });
    }

    if (parsed.pathname === '/api/v1/search') {
      if (resolvedBot !== 'bot_beta') return jsonResp({ items: [], has_more: false });
      return jsonResp({
        items: [{ id: 't_beta', kind: 'topic', title: '非默认机器人任务' }],
        has_more: false,
      });
    }

    if (parsed.pathname === '/api/v1/ops' && init.method === 'POST') {
      const headers = new Headers(init.headers);
      const opId = headers.get(OP_ID_HEADER);
      const body = JSON.parse(String(init.body));
      opsByBot[resolvedBot].push({ opId, body });
      return jsonResp(
        {
          op_id: opId,
          ok: true,
          generation: resolvedBot === 'bot_beta' ? 'gen-beta-1' : 'gen-alpha-1',
          seq: 11,
          result: {
            op: {
              id: opId,
              op_id: opId,
              topic_id: body.target.topic_id,
              kind: body.kind,
              state: 'accepted',
              payload: body.payload,
              created_at: now,
              updated_at: now,
              rev: 1,
            },
          },
        },
        202,
      );
    }

    return jsonResp({ code: 'not_found', message: `unexpected ${parsed.pathname}` }, 404);
  };
  t.after(() => {
    globalThis.fetch = origFetch;
  });

  // 1) 初始不传 botId，首次 bootstrap 返回 bot_beta，随后字典序更小的 bot_alpha 挂载成为后端默认
  const client = createHubClient();
  const store = new EntityStore('light');
  const boot = await client.getBootstrap();
  assert.equal(boot.bot_id, 'bot_beta');
  assert.equal(client.getBotId(), 'bot_beta');
  store.applyBootstrap(boot);
  store.flush();

  alphaMounted = true; // 此时省略 bot_id 会落到 bot_alpha

  const engine = new WorkspaceEngine(store, client);

  // 2) 非默认 bot 详情、轮次、步骤、问题详情与搜索全部须带 bot_id=bot_beta 且命中 bot_beta
  const byNum = await client.getTopicByNumber(202);
  assert.equal(byNum.id, 't_beta');
  const turnsRes = await engine.loadTopicTurns('t_beta');
  assert.equal(turnsRes.count, 1);
  const stepCount = await engine.loadTurnSteps('jk_beta_501');
  assert.equal(stepCount, 1);
  await engine.loadQuestionDetail('tok_beta_01');
  assert.equal(store.getEntity('question', 'q_beta')?.token, 'tok_beta_01');
  const searchRes = await client.search({ q: '非默认' });
  assert.equal(searchRes.items.length, 1);

  // 3) 非默认 bot 答题与停止（#501 在两台机器都存在）绝不能落到 bot_alpha
  await engine.submitQuestionAnswer({
    mode: 'normal',
    topicId: 't_beta',
    token: 'tok_beta_01',
    answers: { q1: '方案 A' },
  });
  await engine.stopRunByJobId('t_beta', '501', { jobKey: 'jk_beta_501' });

  assert.equal(opsByBot.bot_alpha.length, 0, '任何答题与停止请求都不得落到默认 bot_alpha');
  assert.equal(opsByBot.bot_beta.length, 2, '答题与停止必须准确落到当前工作区 bot_beta');
  assert.equal(opsByBot.bot_beta[0].body.kind, 'answer');
  assert.equal(opsByBot.bot_beta[1].body.kind, 'stop');
  assert.equal(opsByBot.bot_beta[1].body.payload.target_job_id, '501');

  // 除首次未绑定前的 bootstrap 外，所有后续请求都必须显式携带 bot_id=bot_beta
  const afterBootstrap = requestedUrls.slice(1);
  for (const req of afterBootstrap) {
    assert.equal(req.botId, 'bot_beta', `${req.method} ${req.path} 必须携带 bot_id=bot_beta`);
  }

  // 4) 同代重取返回不同 bot_id 时必须报错阻止静默切换，且后续请求仍固定在 bot_beta
  forceBadSameGenBot = true;
  await assert.rejects(
    () => client.getBootstrap(),
    (err) => err instanceof HubRequestError && /静默切换|不同机器人|bot_beta/.test(err.message),
  );
  assert.equal(client.getBotId(), 'bot_beta');
  forceBadSameGenBot = false;
  const byNumAfter = await client.getTopicByNumber(202);
  assert.equal(byNumAfter.id, 't_beta');
});

test('[缺陷 1b] App 挂载于 ?bot_id=bot_beta 时，首屏 bootstrap 与 WS 均绑定非默认机器人，且同代重同步不静默换 bot', async (t) => {
  const now = 1_700_000_000;
  const origFetch = globalThis.fetch;
  const origWs = globalThis.WebSocket;
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  const seenBootstrapBots = [];
  let resyncReturnsWrongBot = false;

  testDom.window.history.replaceState({}, '', '/?bot_id=bot_beta');

  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), 'http://localhost');
    if (parsed.pathname === '/api/v1/auth/me') {
      return jsonResp({ authenticated: true, device_id: 'dev_1', label: '测试机', expires_at: now + 3600 });
    }
    if (parsed.pathname === '/api/v1/bootstrap') {
      seenBootstrapBots.push(parsed.searchParams.get('bot_id'));
      if (resyncReturnsWrongBot) {
        return jsonResp({
          bot_id: 'bot_alpha',
          generation: 'gen-beta-app',
          head_seq: 8,
          min_seq: 1,
          bridge: { online: true, at: now },
          desk_topics: [],
        });
      }
      return jsonResp({
        bot_id: parsed.searchParams.get('bot_id') || 'bot_alpha',
        generation: 'gen-beta-app',
        head_seq: 5,
        min_seq: 1,
        bridge: { online: true, at: now },
        desk_topics: [],
      });
    }
    return jsonResp({ code: 'not_found', message: 'not found' }, 404);
  };

  t.after(() => {
    globalThis.fetch = origFetch;
    globalThis.WebSocket = origWs;
    testDom.window.history.replaceState({}, '', '/');
  });

  const view = render(React.createElement(App));
  t.after(() => view.unmount());

  await waitFor(() => {
    assert.ok(seenBootstrapBots.length >= 1);
    assert.ok(FakeWebSocket.instances.length >= 1);
  });

  assert.equal(seenBootstrapBots[0], 'bot_beta', 'App 启动 bootstrap 必须带上 URL 选定的 bot_id=bot_beta');
  const sock = FakeWebSocket.instances[0];
  act(() => {
    sock.emitOpen();
    sock.emitFrame({
      t: 'hello_ok',
      bot_id: 'bot_beta',
      generation: 'gen-beta-app',
      head_seq: 5,
      min_seq: 1,
      server_time: 1,
    });
  });
  assert.equal(sock.sent[0].t, 'hello');
  assert.equal(sock.sent[0].bot_id, 'bot_beta');
  assert.deepEqual(sock.sent[0].subscriptions, ['bot:bot_beta']);

  // 触发同代 resync_required，后端错返 bot_alpha -> 不得切去订阅 bot:bot_alpha
  resyncReturnsWrongBot = true;
  act(() => {
    sock.emitFrame({
      t: 'resync_required',
      bot_id: 'bot_beta',
      reason: 'cursor_expired',
      generation: 'gen-beta-app',
      head_seq: 8,
    });
  });
  await waitFor(() => assert.ok(seenBootstrapBots.length >= 2));
  assert.equal(seenBootstrapBots[1], 'bot_beta', 'resync 重取仍必须请求 bot_id=bot_beta');
  assert.equal(
    FakeWebSocket.instances.some((ws) =>
      ws.sent.some((f) => f.t === 'hello' && f.bot_id === 'bot_alpha'),
    ),
    false,
    '不得向错误的 bot_alpha 发起 WS 握手或静默切台',
  );
});

// ── 问题 2：WS 普通重连刷新步骤 ──────────────────────────────────────────────

test('[缺陷 2] 旧步骤已展开、仅步骤更新、WS 普通重连后按需从 after_seq=0 重拉，再次展开拿到最新 done 态', async (t) => {
  const now = 1_700_000_000;
  const origWs = globalThis.WebSocket;
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  t.after(() => {
    globalThis.WebSocket = origWs;
  });

  const store = new ViteEntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-step-1',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [
      {
        id: 't_1',
        number: 10,
        title: '步骤重连回归',
        tone: 'done',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 1,
      },
    ],
  });
  store.flush();

  const turn = {
    id: '701',
    job_key: 'jk_hist_701',
    topic_id: 't_1',
    track: 0,
    status: 'done',
    started_at: now - 30,
    finished_at: now - 5,
    tool_step_count: 1,
    rev: 1,
  };

  let stepStatusOnServer = 'running';
  const stepFetches = [];
  const hubClient = {
    async sendOp() {
      throw new Error('unused');
    },
    async getTurnSteps(jobKey, afterSeq) {
      stepFetches.push({ jobKey, afterSeq });
      return {
        items: [
          {
            job_key: jobKey,
            step_seq: 1,
            kind: 'tool',
            status: stepStatusOnServer,
            payload: { title: '执行构建检查' },
          },
        ],
        has_more: false,
      };
    },
  };

  const wsClient = new ViteHubWsClient({
    url: 'ws://127.0.0.1:18650/api/v1/ws',
    pingIntervalMs: 60_000,
    reconnectBaseMs: 10,
    reconnectMaxMs: 20,
    onStateChange: (state, meta) => store.setConnState(state, meta),
    onHelloOk: (frame) => store.applyHelloOk(frame),
    onTurnStep: (frame) => store.applyTurnStep(frame),
    onResync: async () => ({ botId: 'bot_1', generation: 'gen-step-1', afterSeq: 10 }),
  });
  t.after(() => wsClient.stop());

  wsClient.subscribe('bot:bot_1');
  wsClient.start({ botId: 'bot_1', generation: 'gen-step-1', afterSeq: 10 });
  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  sock1.emitFrame({
    t: 'hello_ok',
    bot_id: 'bot_1',
    generation: 'gen-step-1',
    head_seq: 10,
    min_seq: 1,
    server_time: 1,
  });
  assert.equal(wsClient.getState(), 'live');

  let capturedEngine = null;
  function CardWrapper() {
    const { engine } = useWorkspace();
    capturedEngine = engine;
    const onLoadSteps = React.useCallback(
      (jobKey) => engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 }),
      [engine],
    );
    return React.createElement(ProcessCard, {
      turn,
      onLoadSteps,
      // 模拟不改 TopicPage 时的 prop 透传，验证 ProcessCard 自身随重连刷新
      stepsLoaded: engine.hasLoadedTurnSteps(turn.job_key),
    });
  }

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(FeatureWorkspaceProvider, { hubClient }, React.createElement(CardWrapper)),
    ),
  );
  t.after(() => view.unmount());

  // 1) 首次展开旧步骤 -> 拉取 after_seq=0，拿到 running（在做）
  const toggleBtn = view.container.querySelector('[data-steps-toggle="jk_hist_701"]');
  assert.ok(toggleBtn);
  fireEvent.click(toggleBtn);
  await waitFor(() => assert.equal(stepFetches.length, 1));
  assert.deepEqual(stepFetches[0], { jobKey: 'jk_hist_701', afterSeq: 0 });
  assert.equal(store.getTurnSteps('jk_hist_701')[0]?.status, 'running');

  // 2) 收起步骤
  fireEvent.click(toggleBtn);
  assert.equal(toggleBtn.getAttribute('aria-expanded'), 'false');

  // 3) 断线窗口内仅服务端步骤 running -> done（不发 turn delta、不切代、不 resync）
  stepStatusOnServer = 'done';
  await act(async () => {
    sock1.emitClose(1006);
    await wait(35);
    assert.equal(FakeWebSocket.instances.length, 2);
    const sock2 = FakeWebSocket.instances[1];
    sock2.emitOpen();
    sock2.emitFrame({
      t: 'hello_ok',
      bot_id: 'bot_1',
      generation: 'gen-step-1',
      head_seq: 10,
      min_seq: 1,
      server_time: 2,
    });
  });

  assert.equal(capturedEngine.getStepsEpoch(), 1, '普通重连成功后必须递增步骤缓存代际');
  assert.equal(stepFetches.length, 1, '已收起的历史任务在普通重连时不应立刻发请求');
  assert.equal(capturedEngine.hasLoadedTurnSteps('jk_hist_701'), false, '普通重连后必须使已缓存步骤标记失效');

  // 4) 再次展开 -> 必须从 after_seq=0 重拉，拿到最新 done（做完）
  fireEvent.click(toggleBtn);
  await waitFor(() => assert.equal(stepFetches.length, 2));
  assert.deepEqual(stepFetches[1], { jobKey: 'jk_hist_701', afterSeq: 0 });
  assert.equal(store.getTurnSteps('jk_hist_701')[0]?.status, 'done');
});

test('[缺陷 2b] 已展开的历史任务与在跑任务在普通 WS 重连（含 grace 宽限重连）时自动从 after_seq=0 刷新步骤', async (t) => {
  const now = 1_700_000_000;
  const origWs = globalThis.WebSocket;
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  t.after(() => {
    globalThis.WebSocket = origWs;
  });

  const store = new ViteEntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-step-2',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [],
  });
  store.flush();

  const histTurn = {
    id: '702',
    job_key: 'jk_open_702',
    topic_id: 't_1',
    track: 0,
    status: 'done',
    started_at: now - 30,
    finished_at: now - 5,
    tool_step_count: 1,
    rev: 1,
  };
  const runningTurn = {
    id: '703',
    job_key: 'jk_run_703',
    topic_id: 't_1',
    track: 0,
    status: 'running',
    started_at: now - 10,
    rev: 1,
  };

  let stepStatus = 'running';
  const fetches = [];
  const hubClient = {
    async sendOp() {
      throw new Error('unused');
    },
    async getTurnSteps(jobKey, afterSeq) {
      fetches.push({ jobKey, afterSeq });
      return {
        items: [{ job_key: jobKey, step_seq: 1, kind: 'tool', status: stepStatus, payload: { title: '跑回归' } }],
        has_more: false,
      };
    },
  };

  const wsClient = new ViteHubWsClient({
    url: 'ws://127.0.0.1:18650/api/v1/ws',
    pingIntervalMs: 60_000,
    reconnectBaseMs: 10,
    reconnectMaxMs: 20,
    onStateChange: (state, meta) => store.setConnState(state, meta),
    onHelloOk: (frame) => store.applyHelloOk(frame),
    onResync: async () => ({ botId: 'bot_1', generation: 'gen-step-2', afterSeq: 1 }),
  });
  t.after(() => wsClient.stop());

  wsClient.subscribe('bot:bot_1');
  wsClient.start({ botId: 'bot_1', generation: 'gen-step-2', afterSeq: 1 });
  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  sock1.emitFrame({ t: 'hello_ok', bot_id: 'bot_1', generation: 'gen-step-2', head_seq: 1, min_seq: 1, server_time: 1 });

  function CardsWrapper() {
    const { engine } = useWorkspace();
    const onLoadSteps = React.useCallback(
      (jobKey) => engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 }),
      [engine],
    );
    return React.createElement(
      'div',
      null,
      React.createElement(ProcessCard, { turn: histTurn, onLoadSteps, stepsLoaded: false }),
      React.createElement(ProcessCard, { turn: runningTurn, onLoadSteps, stepsLoaded: false }),
    );
  }

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(FeatureWorkspaceProvider, { hubClient }, React.createElement(CardsWrapper)),
    ),
  );
  t.after(() => view.unmount());

  // 展开历史任务并保持展开状态
  fireEvent.click(view.container.querySelector('[data-steps-toggle="jk_open_702"]'));
  await waitFor(() => assert.equal(fetches.length, 1));
  assert.equal(store.getTurnSteps('jk_open_702')[0]?.status, 'running');

  // 模拟 hub_restarting 宽限重连（grace -> live），期间步骤变 done
  stepStatus = 'done';
  await act(async () => {
    sock1.emitFrame({ t: 'hub_restarting', grace_seconds: 30, reason: 'upgrade' });
    sock1.emitClose(1001);
    await wait(35);
    const sock2 = FakeWebSocket.instances[1];
    sock2.emitOpen();
    sock2.emitFrame({
      t: 'hello_ok',
      bot_id: 'bot_1',
      generation: 'gen-step-2',
      head_seq: 1,
      min_seq: 1,
      server_time: 2,
    });
  });

  await waitFor(() => {
    assert.ok(fetches.filter((f) => f.jobKey === 'jk_open_702' && f.afterSeq === 0).length === 2);
    assert.ok(fetches.filter((f) => f.jobKey === 'jk_run_703' && f.afterSeq === 0).length === 1);
  });
  await waitFor(() => {
    assert.equal(
      /正在(刷新|加载)执行步骤/.test(view.container.textContent ?? ''),
      false,
      '重连刷新完成后“正在刷新执行步骤…”提示必须消失',
    );
  });
  assert.equal(store.getTurnSteps('jk_open_702')[0]?.status, 'done');
  assert.equal(store.getTurnSteps('jk_run_703')[0]?.status, 'done');
});

// ── 问题 3：补充说明 20,000 字上限与重发操作号 ────────────────────────────────

test('[缺陷 3a] normal / skip / delegate 三种模式共享去空白 20,000 字上限校验（含码点与空白边界）', () => {
  assert.equal(ANSWER_NOTE_MAX_CHARS, 20_000);
  const exact20k = 'a'.repeat(20_000);
  const exact20kWithSpaces = `  \n${exact20k}\t  `;
  const exact20kEmoji = '😀'.repeat(20_000);
  const over20k = 'a'.repeat(20_001);
  const over20kWithSpaces = `  ${over20k}  `;
  const over20kEmoji = '😀'.repeat(20_001);

  assert.equal(validateAnswerNote(exact20kWithSpaces), null);
  assert.equal(validateAnswerNote(exact20kEmoji), null);
  assert.match(validateAnswerNote(over20kWithSpaces) ?? '', /20000/);
  assert.match(validateAnswerNote(over20kEmoji) ?? '', /20000/);

  // 1) 边界正好 20,000 字（含前后空白及 emoji 码点）三种模式全部通过
  for (const okNote of [exact20k, exact20kWithSpaces, exact20kEmoji]) {
    const normalReq = buildAnswerOpRequest({
      mode: 'normal',
      topicId: 't_1',
      token: 'tok_note_ok',
      answers: { q1: '方案 A' },
      note: okNote,
    });
    assert.equal(validateStep1OpRequest(normalReq), null);

    const skipReq = buildAnswerOpRequest({
      mode: 'skip',
      topicId: 't_1',
      token: 'tok_note_ok',
      note: okNote,
    });
    assert.equal(validateStep1OpRequest(skipReq), null);

    const delegateReq = buildAnswerOpRequest({
      mode: 'delegate',
      topicId: 't_1',
      token: 'tok_note_ok',
      note: okNote,
    });
    assert.equal(validateStep1OpRequest(delegateReq), null);
  }

  // 2) 超出 20,000 字（20,001 字）三种模式全部被 validateStep1OpRequest 与 buildAnswerOpRequest 拦截
  for (const badNote of [over20k, over20kWithSpaces, over20kEmoji]) {
    assert.match(
      validateStep1OpRequest({
        kind: 'answer',
        target: { topic_id: 't_1' },
        payload: { token: 'tok_note_bad', answers: { q1: '方案 A' }, note: badNote },
      }) ?? '',
      /20000/,
      'normal 模式超 20,000 字须被拦截',
    );
    assert.match(
      validateStep1OpRequest({
        kind: 'answer',
        target: { topic_id: 't_1' },
        payload: { token: 'tok_note_bad', skip: true, answers: {}, note: badNote },
      }) ?? '',
      /20000/,
      'skip 模式超 20,000 字须被拦截',
    );
    assert.match(
      validateStep1OpRequest({
        kind: 'answer',
        target: { topic_id: 't_1' },
        payload: { token: 'tok_note_bad', delegate: true, note: badNote },
      }) ?? '',
      /20000/,
      'delegate 模式超 20,000 字须被拦截',
    );

    assert.throws(
      () =>
        buildAnswerOpRequest({
          mode: 'normal',
          topicId: 't_1',
          token: 'tok_note_bad',
          answers: { q1: '方案 A' },
          note: badNote,
        }),
      /20000/,
    );
    assert.throws(
      () =>
        buildAnswerOpRequest({
          mode: 'skip',
          topicId: 't_1',
          token: 'tok_note_bad',
          note: badNote,
        }),
      /20000/,
    );
    assert.throws(
      () =>
        buildAnswerOpRequest({
          mode: 'delegate',
          topicId: 't_1',
          token: 'tok_note_bad',
          note: badNote,
        }),
      /20000/,
    );
  }

  // 3) 表单纯逻辑同步拦截 normal / skip / delegate 超长补充说明
  const subQs = [{ id: 'q1', question: '选哪个？', options: [{ id: 'o1', label: '方案 A' }] }];
  const picked = { q1: { picked: ['方案 A'], typed: '', skip: false, other: false } };
  assert.equal(canSubmitQuestionForm(subQs, picked, exact20k), true);
  assert.equal(canSubmitQuestionForm(subQs, picked, over20k), false);
  assert.equal(canSubmitQuestionForm(subQs, {}, exact20k), true);
  assert.equal(canSubmitQuestionForm(subQs, {}, over20k), false);
  assert.equal(canSubmitSkipWithNote(exact20k), true);
  assert.equal(canSubmitSkipWithNote(over20k), false);
  assert.equal(canSubmitDelegateWithNote(exact20k), true);
  assert.equal(canSubmitDelegateWithNote(over20k), false);
});

test('[缺陷 3b] QuestionCard 表单拦截超 20,000 字（normal/skip/delegate），明确 400 与修改后换新 op_id、仅无回音未改沿用原 op_id', async (t) => {
  const now = 1_700_000_000;
  const store = new ViteEntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-q-1',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [
      {
        id: 't_1',
        number: 11,
        title: '问题卡上限与重发回归',
        tone: 'waiting',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: now,
        rev: 1,
      },
    ],
    pending_questions: [
      {
        id: 'q_len_1',
        token: 'tok_len_01',
        topic_id: 't_1',
        project_id: null,
        title: '确认发布参数',
        status: 'open',
        delegatable: true,
        created_at: now,
        rev: 1,
        questions: [
          {
            id: 'q1',
            question: '选择发布路径？',
            options: [{ id: 'o1', label: '先灰度' }],
          },
        ],
      },
    ],
  });
  store.flush();

  const sent = [];
  let serverMode = 'ok';
  const hubClient = {
    async sendOp(req, opId) {
      sent.push({ req, opId });
      if (serverMode === '400') {
        throw new ViteHubRequestError(400, { code: 'bad_request', message: '补充说明不合规' });
      }
      if (serverMode === 'network') {
        throw new TypeError('Failed to fetch');
      }
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-q-1',
        seq: sent.length + 1,
        result: {
          op: {
            id: opId,
            op_id: opId,
            topic_id: req.target.topic_id,
            kind: req.kind,
            state: 'accepted',
            payload: req.payload,
            created_at: now,
            updated_at: now,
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
        React.createElement(QuestionCard, { questionId: 'q_len_1' }),
      ),
    ),
  );
  t.after(() => view.unmount());

  const noteInput = view.container.querySelector('[data-question-note="tok_len_01"]');
  const submitBtn = () => view.container.querySelector('[data-question-submit="tok_len_01"]');
  const skipBtn = () => view.container.querySelector('[data-question-skip-all="tok_len_01"]');
  const delegateBtn = () => view.container.querySelector('[data-question-delegate="tok_len_01"]');

  // 1) 输入 20,001 字：表单显示超限提示，normal / skip / delegate 按钮全部禁用
  fireEvent.change(noteInput, { target: { value: '字'.repeat(20_001) } });
  const errEl = view.container.querySelector('[data-question-note-error="tok_len_01"]');
  assert.ok(errEl, '补充说明超过 20,000 字时表单必须给出错误提示');
  assert.match(errEl.textContent ?? '', /20000/);
  assert.equal(noteInput.getAttribute('aria-invalid'), 'true');
  assert.equal(submitBtn().disabled, true, '超限时 normal 提交按钮必须禁用');
  assert.equal(delegateBtn().disabled, true, '超限时 delegate（交给你定）按钮必须禁用');
  assert.equal(skipBtn().disabled, true, '超限时 skip 按钮必须禁用');

  // 2) 改短到 20,000 字内：按钮恢复可用
  fireEvent.change(noteInput, { target: { value: '原始说明' } });
  assert.equal(view.container.querySelector('[data-question-note-error="tok_len_01"]'), null);
  assert.equal(submitBtn().disabled, false);
  assert.equal(delegateBtn().disabled, false);
  assert.equal(skipBtn().disabled, false);

  // 3) 明确 400 失败后修改内容重发 -> 必须使用新 op_id，且不滞留原号重试条
  serverMode = '400';
  fireEvent.click(submitBtn());
  await waitFor(() => assert.equal(sent.length, 1));
  assert.equal(store.getInflightOps().length, 0, '400 失败后不应保留在原号重试队列');

  fireEvent.change(noteInput, { target: { value: '改短后的说明' } });
  serverMode = 'network';
  fireEvent.click(submitBtn());
  await waitFor(() => assert.equal(sent.length, 2));
  assert.notEqual(sent[1].opId, sent[0].opId, '明确 400 失败后修改重发必须换新 op_id');

  // 4) 网络无回音后：不改内容重试 -> 沿用原 op_id（主按钮显示重试文案）
  assert.match(submitBtn().textContent ?? '', /重试提交回答/);
  serverMode = 'network';
  fireEvent.click(submitBtn());
  await waitFor(() => assert.equal(sent.length, 3));
  assert.equal(sent[2].opId, sent[1].opId, '网络无回音且内容未变重试必须沿用原 op_id');

  // 5) 网络无回音后：修改补充说明再提交 -> 主按钮切回“提交回答”，使用新 op_id 防止 409 op_id_conflict
  fireEvent.change(noteInput, { target: { value: '再次改短的说明' } });
  assert.match(submitBtn().textContent ?? '', /提交回答/);
  assert.doesNotMatch(submitBtn().textContent ?? '', /重试提交回答/);
  serverMode = 'ok';
  fireEvent.click(submitBtn());
  await waitFor(() => assert.equal(sent.length, 4));
  assert.notEqual(sent[3].opId, sent[2].opId, '修改补充说明后提交必须换新 op_id，避免撞上服务端已有记录');
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed').length,
    0,
    '新内容提交成功后应清掉旧题卡的失败重试条',
  );
});

test('[缺陷 3c] normal / skip / delegate 三种模式在 400、断网未改与断网修改后的 op_id 边界行为', async () => {
  const now = 1_700_000_000;
  const store = new EntityStore('light');
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-q-3c',
    head_seq: 1,
    min_seq: 1,
    desk_topics: [],
  });

  const sent = [];
  let mode = 'ok';
  const engine = new WorkspaceEngine(store, {
    async sendOp(req, opId) {
      sent.push({ req, opId });
      if (mode === '400') {
        throw new HubRequestError(400, { code: 'bad_request', message: '请求参数非法' });
      }
      if (mode === 'net') {
        throw new TypeError('Failed to fetch');
      }
      return {
        op_id: opId,
        ok: true,
        generation: 'gen-q-3c',
        seq: sent.length + 1,
        result: {
          op: {
            id: opId,
            op_id: opId,
            topic_id: req.target.topic_id,
            kind: req.kind,
            state: 'accepted',
            payload: req.payload,
            created_at: now,
            updated_at: now,
            rev: 1,
          },
        },
      };
    },
  });

  const cases = [
    {
      label: 'normal',
      first: { mode: 'normal', topicId: 't_1', token: 'tok_3c_norm', answers: { q1: 'A' }, note: '第一版' },
      edited: { mode: 'normal', topicId: 't_1', token: 'tok_3c_norm', answers: { q1: 'A' }, note: '第二版' },
    },
    {
      label: 'skip',
      first: { mode: 'skip', topicId: 't_1', token: 'tok_3c_skip', note: '跳过第一版' },
      edited: { mode: 'skip', topicId: 't_1', token: 'tok_3c_skip', note: '跳过第二版' },
    },
    {
      label: 'delegate',
      first: { mode: 'delegate', topicId: 't_1', token: 'tok_3c_del', note: '委托第一版' },
      edited: { mode: 'delegate', topicId: 't_1', token: 'tok_3c_del', note: '委托第二版' },
    },
  ];

  for (const c of cases) {
    const start = sent.length;
    // 1) 明确 400 -> 清队列，改后换新 op_id
    mode = '400';
    await assert.rejects(() => engine.submitQuestionAnswer(c.first), /参数非法/);
    assert.equal(store.getInflightOps().filter((o) => o.payload?.token === c.first.token).length, 0);

    // 2) 断网无回音 -> 原内容重试沿用原 op_id
    mode = 'net';
    await assert.rejects(() => engine.submitQuestionAnswer(c.first), /Failed to fetch/);
    assert.notEqual(sent[start + 1].opId, sent[start].opId, `${c.label}: 400 后重发须换新 op_id`);

    await assert.rejects(() => engine.submitQuestionAnswer(c.first), /Failed to fetch/);
    assert.equal(sent[start + 2].opId, sent[start + 1].opId, `${c.label}: 断网未改须沿用原 op_id`);

    // 3) 断网后改短/修改内容 -> 必须换新 op_id 防 409 op_id_conflict
    mode = 'ok';
    await engine.submitQuestionAnswer(c.edited);
    assert.notEqual(sent[start + 3].opId, sent[start + 2].opId, `${c.label}: 修改内容后必须换新 op_id`);
    assert.equal(
      store.getInflightOps().filter((o) => o.status === 'failed' && o.payload?.token === c.first.token).length,
      0,
    );
  }
});

test('[缺陷 1c] 从 /?bot_id= 站内跳转丢失查询串后刷新仍保持原机器人，退出登录后清掉会话锁定', async (t) => {
  const now = 1_700_000_000;
  const origFetch = globalThis.fetch;
  const origWs = globalThis.WebSocket;
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  let reqs = [];

  const topicBeta = {
    id: 't_beta',
    number: 7,
    title: '乙机器人刷新测试话题',
    tone: 'running',
    project_id: null,
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: now,
    rev: 1,
  };

  globalThis.fetch = async (url) => {
    const parsed = new URL(String(url), 'http://localhost');
    const bot = parsed.searchParams.get('bot_id');
    reqs.push({ path: parsed.pathname, botId: bot });
    const eff = bot || 'bot_alpha';
    if (parsed.pathname === '/api/v1/auth/me') {
      return jsonResp({ authenticated: true, device_id: 'dev_1', label: 'test', expires_at: now + 3600 });
    }
    if (parsed.pathname === '/api/v1/auth/logout') {
      return jsonResp({ ok: true });
    }
    if (parsed.pathname === '/api/v1/bootstrap') {
      return jsonResp({
        bot_id: eff,
        generation: `gen-${eff}`,
        head_seq: 3,
        min_seq: 1,
        bridge: { online: true, at: now },
        desk_topics: eff === 'bot_beta' ? [topicBeta] : [],
      });
    }
    if (eff !== 'bot_beta') {
      return jsonResp({ code: 'not_found', message: `not on ${eff}` }, 404);
    }
    if (parsed.pathname === '/api/v1/topics/t_beta') {
      return jsonResp(topicBeta);
    }
    if (parsed.pathname === '/api/v1/topics/t_beta/turns') {
      return jsonResp({ items: [], has_more: false, checkpoints: [], questions: [] });
    }
    return jsonResp({ code: 'not_found', message: 'unknown' }, 404);
  };

  t.after(() => {
    globalThis.fetch = origFetch;
    globalThis.WebSocket = origWs;
    testDom.window.history.replaceState({}, '', '/');
  });

  // 1) 从 /?bot_id=bot_beta 进入并完成首屏锁定
  testDom.window.history.replaceState({}, '', '/?bot_id=bot_beta');
  let view = render(React.createElement(App));
  await waitFor(() => assert.ok(FakeWebSocket.instances.length >= 1), { timeout: 5000 });
  await act(async () => {
    FakeWebSocket.instances[0].emitOpen();
    FakeWebSocket.instances[0].emitFrame({
      t: 'hello_ok',
      bot_id: 'bot_beta',
      generation: 'gen-bot_beta',
      head_seq: 3,
      min_seq: 1,
      server_time: now,
    });
  });
  await waitFor(() => {
    const entry = Array.from(view.container.querySelectorAll('button,a,[role="treeitem"],[role="link"]')).find(
      (el) => (el.textContent ?? '').includes('乙机器人刷新测试话题'),
    );
    assert.ok(entry, '桌面应渲染乙机器人话题入口');
  }, { timeout: 5000 });

  // 2) 点站内入口跳到 /topics/t_beta（不再带 ?bot_id=），然后模拟刷新页面
  const entry = Array.from(view.container.querySelectorAll('button,a,[role="treeitem"],[role="link"]')).find(
    (el) => (el.textContent ?? '').includes('乙机器人刷新测试话题'),
  );
  fireEvent.click(entry);
  await waitFor(() => assert.equal(testDom.window.location.pathname, '/topics/t_beta'));
  assert.equal(testDom.window.location.search, '');

  view.unmount();
  reqs = [];
  view = render(React.createElement(App));
  t.after(() => view.unmount());

  await waitFor(() => {
    assert.ok(reqs.some((r) => r.path === '/api/v1/bootstrap'));
    assert.ok(reqs.some((r) => r.path.startsWith('/api/v1/topics/t_beta')));
  }, { timeout: 5000 });
  assert.equal(reqs.find((r) => r.path === '/api/v1/bootstrap')?.botId, 'bot_beta');
  assert.equal(reqs.find((r) => r.path.startsWith('/api/v1/topics/t_beta'))?.botId, 'bot_beta');
  assert.deepEqual(
    reqs.filter((r) => !r.path.startsWith('/api/v1/auth/') && r.botId !== 'bot_beta'),
    [],
    '刷新后所有业务请求必须全部携带 bot_beta',
  );
  assert.equal(testDom.window.sessionStorage.getItem('covey.v2.workspace_bot_id'), 'bot_beta');

  // 3) 退出登录必须清空 sessionStorage 锁定，后续新挂载不再黏住旧机器人
  const logoutBtn = Array.from(view.container.querySelectorAll('button')).find(
    (b) => (b.textContent ?? '').trim() === '退出',
  );
  assert.ok(logoutBtn, '左栏底部应渲染退出登录按钮');
  fireEvent.click(logoutBtn);
  await waitFor(() => {
    assert.equal(testDom.window.sessionStorage.getItem('covey.v2.workspace_bot_id'), null);
  });
  view.unmount();
  reqs = [];
  testDom.window.history.replaceState({}, '', '/');
  view = render(React.createElement(App));
  await waitFor(() => assert.ok(reqs.some((r) => r.path === '/api/v1/bootstrap')), { timeout: 5000 });
  assert.equal(
    reqs.find((r) => r.path === '/api/v1/bootstrap')?.botId,
    null,
    '退出登录后重新进入无查询串的首页不应继续黏住旧机器人',
  );
});

test('[缺陷 2c] 展开 → 重连（提示须消失）→ 收起 → 二次重连 → 再展开五步路径不卡锁、能拉到最新步骤', async (t) => {
  const now = 1_700_000_000;
  const store = new ViteEntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-p2',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [],
  });
  store.flush();
  store.setConnState('live', {});

  const histTurn = {
    id: '710',
    job_key: 'jk_p2_710',
    topic_id: 't_1',
    track: 0,
    status: 'done',
    started_at: now - 30,
    finished_at: now - 5,
    tool_step_count: 1,
    rev: 1,
  };

  let fetchCount = 0;
  let serverStatus = 'running';
  const hubClient = {
    async sendOp() {
      throw new Error('unused');
    },
    async getTurnSteps(jobKey) {
      fetchCount += 1;
      await wait(15);
      return {
        items: [{ job_key: jobKey, step_seq: 1, kind: 'tool', status: serverStatus, payload: { title: '步骤1' } }],
        has_more: false,
      };
    },
  };

  function Wrapper() {
    const { engine } = useWorkspace();
    const onLoadSteps = React.useCallback(
      (jobKey) => engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 }).catch(() => 0),
      [engine],
    );
    return React.createElement(ProcessCard, {
      turn: histTurn,
      onLoadSteps,
      stepsLoaded: engine.hasLoadedTurnSteps(histTurn.job_key),
    });
  }

  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(FeatureWorkspaceProvider, { hubClient }, React.createElement(Wrapper)),
    ),
  );
  t.after(() => view.unmount());

  const reconnect = async () => {
    await act(async () => {
      store.setConnState('reconnecting', {});
      await wait(5);
      store.setConnState('live', {});
      await wait(60);
    });
  };

  const toggleBtn = view.container.querySelector('[data-steps-toggle="jk_p2_710"]');
  assert.ok(toggleBtn);

  // 1) 首次展开
  fireEvent.click(toggleBtn);
  await waitFor(() => assert.equal(fetchCount, 1));
  await waitFor(() => assert.equal(/正在(刷新|加载)/.test(view.container.textContent ?? ''), false));

  // 2) 保持展开时首次重连 -> 刷新完成后“正在刷新执行步骤…”必须消失
  await reconnect();
  await waitFor(() => assert.equal(fetchCount, 2));
  await waitFor(() => {
    assert.equal(
      /正在(刷新|加载)/.test(view.container.textContent ?? ''),
      false,
      '展开态重连刷新完成后“正在刷新执行步骤…”提示必须消失',
    );
  });

  // 3) 收起 -> 服务端状态变 done -> 第二次重连
  fireEvent.click(toggleBtn);
  assert.equal(toggleBtn.getAttribute('aria-expanded'), 'false');
  serverStatus = 'done';
  await reconnect();
  assert.equal(fetchCount, 2, '收起态第二次重连不应立刻拉取');

  // 4) 再次展开 -> 必须发起第 3 次拉取并展示 done，提示不残留
  fireEvent.click(toggleBtn);
  await waitFor(() => assert.equal(fetchCount, 3));
  await waitFor(() => assert.equal(store.getTurnSteps('jk_p2_710')[0]?.status, 'done'));
  await waitFor(() => assert.equal(/正在(刷新|加载)/.test(view.container.textContent ?? ''), false));
});

test('[缺陷 2d] 重连重拉步骤按 step_seq 翻页至 has_more=false（500/501/620 步）且每页校验缓存代际', async () => {
  const store = new EntityStore('light');
  store.applyBootstrap({ bot_id: 'bot_1', generation: 'gen-p3', head_seq: 1, min_seq: 1, desk_topics: [] });
  store.flush();
  store.setConnState('live', {});

  const makeSteps = (jobKey, total) =>
    Array.from({ length: total }, (_, i) => ({
      job_key: jobKey,
      step_seq: i + 1,
      kind: 'tool',
      status: 'done',
      payload: { title: `步骤${i + 1}` },
    }));

  for (const total of [500, 501, 620]) {
    const jobKey = `jk_page_${total}`;
    const all = makeSteps(jobKey, total);
    const cursors = [];
    const engine = new WorkspaceEngine(store, {
      async sendOp() {
        throw new Error('unused');
      },
      async getTurnSteps(_k, afterSeq, _sig, limit) {
        cursors.push(afterSeq);
        const rest = all.filter((s) => s.step_seq > afterSeq);
        return { items: rest.slice(0, limit), has_more: rest.length > limit };
      },
    });
    const count = await engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 });
    const loaded = store.getTurnSteps(jobKey);
    assert.equal(count, total, `${total} 步应返回完整条数`);
    assert.equal(loaded.length, total, `${total} 步重拉后不得丢步`);
    assert.equal(loaded[loaded.length - 1]?.step_seq, total, `${total} 步最后一步应为 #${total}`);
    assert.deepEqual(
      cursors,
      total > 500 ? [0, 500] : [0],
      `${total} 步翻页游标应精确匹配 has_more`,
    );
    engine.dispose();
  }

  // 验证翻页途中发生二次重连（stepsEpoch 递增）：旧翻页结果必须被丢弃，不覆盖新代缓存
  const raceKey = 'jk_page_race';
  const all620 = makeSteps(raceKey, 620);
  let releasePage1;
  const page1Gate = new Promise((resolve) => {
    releasePage1 = resolve;
  });
  let calls = 0;
  const raceEngine = new WorkspaceEngine(store, {
    async sendOp() {
      throw new Error('unused');
    },
    async getTurnSteps(_k, afterSeq, _sig, limit) {
      calls += 1;
      if (calls === 1) await page1Gate;
      const rest = all620.filter((s) => s.step_seq > afterSeq);
      return { items: rest.slice(0, limit), has_more: rest.length > limit };
    },
  });
  const staleLoad = raceEngine.loadTurnSteps(raceKey, { afterSeq: 0, limit: 500 });
  raceEngine.invalidateStepsCache();
  releasePage1();
  await staleLoad;
  assert.equal(calls, 1, '第 1 页返回发现代际已过期后不得继续翻第 2 页');
  assert.equal(raceEngine.hasLoadedTurnSteps(raceKey), false, '过期请求不得把任务标为已加载');
  assert.equal(store.getTurnSteps(raceKey).length, 0, '过期请求不得写入陈旧步骤');
  raceEngine.dispose();
  store.dispose();
});

test('[缺陷 2e] 重拉在途期间 WS 推来的状态更新与新增步骤不被较旧 REST 快照覆盖', async () => {
  const store = new EntityStore('light');
  store.applyBootstrap({ bot_id: 'bot_1', generation: 'gen-p4', head_seq: 1, min_seq: 1, desk_topics: [] });
  store.flush();
  store.setConnState('live', {});

  const jobKey = 'jk_p4_race';
  // 重连前旧缓存：步骤 1 running、步骤 2 running
  store.setTurnSteps(
    jobKey,
    [
      { job_key: jobKey, step_seq: 1, kind: 'tool', status: 'running', payload: { title: '步骤1' } },
      { job_key: jobKey, step_seq: 2, kind: 'tool', status: 'running', payload: { title: '步骤2' } },
    ],
    'replace',
  );

  const engine = new WorkspaceEngine(store, {
    async sendOp() {
      throw new Error('unused');
    },
    async getTurnSteps() {
      // 模拟服务端读库快照：步骤 1 已 done、步骤 2 仍 running（读库早于 WS 推送）
      const snap = [
        { job_key: jobKey, step_seq: 1, kind: 'tool', status: 'done', payload: { title: '步骤1' } },
        { job_key: jobKey, step_seq: 2, kind: 'tool', status: 'running', payload: { title: '步骤2' } },
      ];
      await wait(15);
      // REST 在途期间 WS 推来：步骤 2 变为 done，新增步骤 3 running
      store.applyTurnStep({
        t: 'turn_step',
        job_key: jobKey,
        topic_id: 't_1',
        step_seq: 2,
        kind: 'tool',
        status: 'done',
        payload: { title: '步骤2' },
      });
      store.applyTurnStep({
        t: 'turn_step',
        job_key: jobKey,
        topic_id: 't_1',
        step_seq: 3,
        kind: 'tool',
        status: 'running',
        payload: { title: '步骤3' },
      });
      await wait(10);
      return { items: snap, has_more: false };
    },
  });

  await engine.loadTurnSteps(jobKey, { afterSeq: 0, limit: 500 });
  const got = store
    .getTurnSteps(jobKey)
    .map((s) => `${s.step_seq}:${s.status}`)
    .join(',');
  assert.equal(got, '1:done,2:done,3:running', '未推送步骤取 REST 最新值，在途推送更新与新增步骤必须保留');
  engine.dispose();
  store.dispose();
});

test('[缺陷 3d] 同一题卡多条失败记录：不论沿用原 op_id 还是重试栏重发，成功后一并清掉该题残留失败条', async () => {
  const store = new EntityStore('light');
  store.applyBootstrap({ bot_id: 'bot_1', generation: 'gen-o1', head_seq: 1, min_seq: 1, desk_topics: [] });

  let mode = 'net';
  const engine = new WorkspaceEngine(store, {
    async sendOp(_req, opId) {
      if (mode === 'net') throw new TypeError('Failed to fetch');
      return { op_id: opId, ok: true, generation: 'gen-o1', seq: 2, result: {} };
    },
  });

  const submit = (token, note) =>
    engine.submitQuestionAnswer({
      mode: 'normal',
      topicId: 't_1',
      token,
      answers: { q1: 'A' },
      note,
    });

  // 场景 A：断网先交“甲”失败、改“乙”再失败，改回“甲”沿用原号成功 -> “乙”也必须清除
  await assert.rejects(() => submit('tok_o1_a', '甲'));
  await assert.rejects(() => submit('tok_o1_a', '乙'));
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed' && o.payload?.token === 'tok_o1_a').length,
    2,
  );
  mode = 'ok';
  await submit('tok_o1_a', '甲');
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed' && o.payload?.token === 'tok_o1_a').length,
    0,
    '改回甲沿用原号成功后，同题残留的乙失败记录必须一并清理',
  );

  // 场景 B：通过 retryFailedOp 重试第一条失败记录成功后，同题第二条失败记录同样一并清理
  mode = 'net';
  await assert.rejects(() => submit('tok_o1_b', '丙'));
  await assert.rejects(() => submit('tok_o1_b', '丁'));
  const failedForB = store
    .getInflightOps()
    .filter((o) => o.status === 'failed' && o.payload?.token === 'tok_o1_b');
  assert.equal(failedForB.length, 2);
  mode = 'ok';
  await engine.retryFailedOp(failedForB[0].opId);
  assert.equal(
    store.getInflightOps().filter((o) => o.status === 'failed' && o.payload?.token === 'tok_o1_b').length,
    0,
    '通过重试入口成功后，同题其他失败记录也必须一并清理',
  );

  engine.dispose();
  store.dispose();
});

test('QuestionCard：不选推荐的代价不看题目类别，普通小题和一档确认题带了也显示，没带不占位', async (t) => {
  const now = 1_700_000_000;
  const cost = '手机入口会跟着往后推';
  const store = new ViteEntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({
    bot_id: 'bot_1',
    generation: 'gen-q-cost',
    head_seq: 1,
    min_seq: 1,
    bridge: { online: true, at: now },
    desk_topics: [],
    pending_questions: [
      {
        id: 'q_cost',
        token: 'tok_cost',
        topic_id: 't_1',
        project_id: null,
        title: '按哪种做',
        status: 'open',
        created_at: now,
        rev: 1,
        questions: [
          { id: 'other', kind: 'other', question: '按哪种做？', options: [{ label: '甲（推荐）' }], decision_pack: { cost } },
          { id: 'deploy', kind: 'deploy', question: '现在部署吗？', options: [{ label: '部署（推荐）' }], decision_pack: { cost } },
          { id: 'bare', kind: 'other', question: '先做哪件？', options: [{ label: '甲（推荐）' }] },
        ],
      },
    ],
  });
  store.flush();
  const view = render(
    React.createElement(
      StoreProvider,
      { store },
      React.createElement(
        FeatureWorkspaceProvider,
        { hubClient: { async sendOp() { throw new Error('不该发送'); } } },
        React.createElement(QuestionCard, { questionId: 'q_cost' }),
      ),
    ),
  );
  t.after(() => view.unmount());
  const blocks = [...view.container.querySelectorAll('[data-sub-question]')].map((el) => el.textContent ?? '');
  assert.equal(blocks.length, 3);
  for (const text of blocks.slice(0, 2)) assert.ok(text.includes(`不选推荐的代价${cost}`), text);
  assert.ok(!blocks[2].includes('不选推荐的代价'), blocks[2]);
});
