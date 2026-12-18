// 插件面板槽阶段 1B 前端方案 A 单测：覆盖 panelModel、panelDoc、panelStream、panelStore、docRoute 与关键安全/接线护栏。
// 跑：node --import ./scripts/alias.mjs --test scripts/panel-slot-ui.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import {
  buildPanelCallRequest,
  buildPanelSayRequest,
  canCallPanelReadTool,
  formatPanelKey,
  hasUnreadPanel,
  isHighRiskProposal,
  panelBackendNotice,
  parsePanelDeepLink,
  parsePanelKeyString,
  pickActivePanel,
  resolveTopicPanels,
  validatePanelCallArgs,
  validatePanelStructured,
  verifyPanelBundleIntegrity,
  withoutTurnSearch,
  withPanelSearch,
} from '../client/src/cv/panelModel.ts';
import {
  buildPanelSrcDoc,
  canPushPanelMessage,
  createPanelLoadTracker,
  createPanelRateLimiter,
  createPanelToken,
  PANEL_CSP,
  PANEL_MSG_TAG,
  parsePanelMessage,
} from '../client/src/cv/panelDoc.ts';
import {
  createPanelStreamController,
  createSseParser,
  mergePanelEvents,
  panelBackoffMs,
  panelBackoffWithJitterMs,
} from '../client/src/cv/panelStream.ts';
import {
  claimPanelHost,
  clearPanelTurnFiltersForTopic,
  getCachedPanelBundle,
  markPanelSeqSeen,
  panelInstanceKey,
  releasePanelHost,
  resetPanelStoreForTest,
  setActivePanelForTopic,
  setCachedPanelBundle,
  setMobilePanelOpen,
  setPanelTurnFilter,
  usePanelStore,
} from '../client/src/cv/panelStore.ts';
import { opToPending } from '../client/src/data/pendingOps.ts';
import { buildResendPlan } from '../client/src/cv/recallState.ts';
import {
  docRoutePath,
  isDocKeyValid,
  panelDocKey,
  panelDocPath,
  parseDocKey,
  parseDocRoute,
  resolveDocDisplayMeta,
} from '../client/src/cv/docRoute.ts';

const TOPIC = '0123456789abcdef';
const sha256 = (s) => createHash('sha256').update(s, 'utf8').digest('hex');

const makeRef = (overrides = {}) => ({
  plugin_id: 'code-review',
  panel_id: 'diff_board',
  title: '变更审阅面板',
  bundle_sha256: 'a'.repeat(64),
  last_seq: 3,
  updated_at: 1_700_000_000_000,
  read_tools: ['get_diff', 'list_files'],
  ...overrides,
});

test('panelModel：深链解析、多面板挑选与未读小红点判断', () => {
  assert.deepEqual(parsePanelDeepLink('?panel=code-review:diff_board&turn=t1'), {
    pluginId: 'code-review',
    panelId: 'diff_board',
    turnKey: 't1',
  });
  assert.deepEqual(parsePanelDeepLink('?panel=code-review%3Adiff_board'), {
    pluginId: 'code-review',
    panelId: 'diff_board',
  });
  assert.equal(parsePanelDeepLink('?panel=BAD:diff'), null);
  assert.equal(parsePanelDeepLink('?foo=bar'), null);
  assert.deepEqual(parsePanelKeyString('echo:board'), { pluginId: 'echo', panelId: 'board' });
  assert.equal(formatPanelKey('echo', 'board'), 'echo:board');
  assert.equal(withPanelSearch('?a=1', { pluginId: 'echo', panelId: 'board' }), '?a=1&panel=echo:board');
  assert.equal(withPanelSearch('?a=1&panel=echo:board', null), '?a=1');
  assert.equal(withPanelSearch('?panel=echo:board&turn=t1', { pluginId: 'echo', panelId: 'p2' }, { clearTurn: true }), '?panel=echo:p2');
  assert.equal(withoutTurnSearch('?panel=echo:board&turn=t1&a=1'), '?panel=echo:board&a=1');

  const refs = resolveTopicPanels({
    panel_refs: [
      makeRef({ plugin_id: 'BAD' }),
      ...Array.from({ length: 10 }, (_, i) => makeRef({ panel_id: `p${i}`, last_seq: i + 1 })),
    ],
  });
  assert.equal(refs.length, 8);
  assert.equal(refs[0].panel_id, 'p0');

  assert.equal(pickActivePanel(refs, { pluginId: 'code-review', panelId: 'p2' }, null)?.panel_id, 'p2');
  // 深链指向未绑定面板时必须返回 null（让宿主提示未绑定），不得悄悄跳去第一个面板
  assert.equal(pickActivePanel(refs, null, { pluginId: 'other', panelId: 'ghost' }), null);
  assert.equal(pickActivePanel(refs, null, { pluginId: 'code-review', panelId: 'p5' })?.panel_id, 'p5');

  const seen = { [`${TOPIC}:code-review:p0`]: 1 };
  assert.equal(hasUnreadPanel([refs[0]], TOPIC, seen), false);
  assert.equal(hasUnreadPanel([refs[0], refs[1]], TOPIC, seen), true);
});

test('panelModel：read_tools 预检遵守 mcp 白名单与 plugin_rpc 省略放行约定', () => {
  const mcpRef = makeRef({ read_tools: ['get_diff', 'list_files'] });
  assert.equal(canCallPanelReadTool(mcpRef, 'get_diff').ok, true);
  assert.equal(canCallPanelReadTool(mcpRef, 'delete_repo').ok, false);
  assert.equal(canCallPanelReadTool(makeRef({ read_tools: [] }), 'get_diff').ok, false);

  // plugin_rpc 后端省略 read_tools（undefined）：合规工具名免前端预检直接透传，非法名照旧拦
  const rpcRef = makeRef({ read_tools: undefined });
  assert.equal(canCallPanelReadTool(rpcRef, 'fetch_metrics').ok, true);
  assert.equal(canCallPanelReadTool(rpcRef, 'bad tool').ok, false);
  assert.equal(canCallPanelReadTool(rpcRef, '../secret').ok, false);
});

test('panelModel：args / structured 限额校验与 say / panel_call 契约构造', () => {
  assert.equal(validatePanelCallArgs({ limit: 20 }).ok, true);
  assert.equal(validatePanelCallArgs({ s: 'a\0b' }).ok, false);
  assert.equal(validatePanelCallArgs({ s: 'x'.repeat(33 * 1024) }).ok, false);
  assert.equal(validatePanelCallArgs({ n: Number.NaN }).ok, false);

  assert.equal(validatePanelStructured({ files: ['a.ts'] }).ok, true);
  assert.equal(validatePanelStructured(['bad']).ok, false);
  assert.equal(validatePanelStructured({ s: 'a\0b' }).ok, false);
  assert.equal(validatePanelStructured({ s: 'x'.repeat(17 * 1024) }).ok, false);

  const say = buildPanelSayRequest({
    opId: 'op-say-1',
    topicKey: TOPIC,
    text: '请重点审阅这两个改动',
    delivery: 'queue',
    pluginId: 'code-review',
    panelId: 'diff_board',
    panelTitle: '超'.repeat(80),
    action: 'submit_review',
    proposalId: 'prop-1',
    turnKey: 'turn-9',
    structured: { count: 2 },
  });
  assert.equal(say.ok, true);
  assert.equal(say.request.kind, 'say');
  assert.equal(say.request.topic_key, TOPIC);
  assert.equal(say.request.payload.delivery, 'queue');
  assert.equal(Array.from(say.request.payload.panel_origin.panel_title).length, 64);
  for (const forbidden of ['target_job_id', 'quote', 'room', 'target_room', 'from_activity', 'to', 'integrator', 'reply_external']) {
    assert.equal(Object.hasOwn(say.request.payload, forbidden), false);
  }

  const call = buildPanelCallRequest({
    opId: 'op-call-1',
    topicKey: TOPIC,
    pluginId: 'code-review',
    panelId: 'diff_board',
    tool: 'get_diff',
    args: { path: 'a.ts' },
  });
  assert.equal(call.ok, true);
  assert.equal(call.request.kind, 'plugin_op');
  assert.equal(call.request.topic_key, TOPIC);
  assert.equal(Object.hasOwn(call.request.payload, 'topic_key'), false);
  assert.equal(call.request.payload.action, 'panel_call');

  assert.equal(isHighRiskProposal({ action: 'submit_review', highRisk: false }), false);
  assert.equal(isHighRiskProposal({ action: 'delete_branch', highRisk: false }), true);
  assert.equal(isHighRiskProposal({ action: 'submit_review', highRisk: true }), true);
  assert.equal(panelBackendNotice('running'), '');
  assert.match(panelBackendNotice('error_paused'), /熔断暂停/u);
  assert.match(panelBackendNotice('needs_setup'), /初始化配置/u);
});

test('panelModel：单包字节长度与 SHA-256 完整性校验', async () => {
  const html = '<!doctype html><html><head></head><body><h1>面板</h1></body></html>';
  const digest = sha256(html);
  const bytes = Buffer.byteLength(html, 'utf8');
  assert.equal((await verifyPanelBundleIntegrity(html, bytes, digest)).ok, true);
  assert.equal((await verifyPanelBundleIntegrity(html, bytes + 1, digest)).ok, false);
  assert.equal((await verifyPanelBundleIntegrity(html, bytes, 'f'.repeat(64))).ok, false);
  assert.equal((await verifyPanelBundleIntegrity('a\0b', 3, sha256('a\0b'))).ok, false);
  const tooBig = 'x'.repeat(512 * 1024 + 1);
  assert.equal((await verifyPanelBundleIntegrity(tooBig, tooBig.length, sha256(tooBig))).ok, false);
});

test('panelDoc：无条件字节 0 前置注入严格 CSP、样式与桥接（抗伪造 <head>/<body> 绕过且不透传话题标题）', () => {
  const token = createPanelToken();
  assert.match(token, /^[0-9a-f]{32}$/u);

  const fullHtml = '<!doctype html><html><head><title>Diff</title></head><body><div id="app">hi</div></body></html>';
  const fullDoc = buildPanelSrcDoc({
    html: fullHtml,
    token,
    theme: 'dark',
    layout: 'rail',
    readOnly: false,
    pluginId: 'code-review',
    panelId: 'diff_board',
    panelVersion: '1.2.0',
  });
  assert.ok(fullDoc.startsWith('<!doctype html><html lang="zh-CN" data-theme="dark" data-layout="rail"><head>'));
  assert.ok(fullDoc.includes(`content="${PANEL_CSP}"`));
  assert.ok(fullDoc.indexOf('<meta http-equiv="Content-Security-Policy"') < fullDoc.indexOf('<title>Diff</title>'));
  assert.ok(fullDoc.includes('window.COVEY_PANEL'));
  assert.ok(fullDoc.endsWith(`\n${fullHtml}`));
  assert.equal(fullDoc.includes('topicTitle'), false);
  assert.equal(fullDoc.includes('topicNumber'), false);

  // P0-1 四类绕过样本：诱饵 <head>、head 前 script、注释 <!-- <head> -->、script 内 <body> 字面量均不得逃出 CSP 或被正则破坏
  const decoyCases = [
    '<!doctype html><html><script>var decoy="<head>";new Image().src="http://127.0.0.1/leak";</script><head><title>x</title></head><body>hi</body></html>',
    '<!doctype html><html><script>fetch("http://127.0.0.1/leak")</script><head></head><body>hi</body></html>',
    '<!-- <head> --><script>new Image().src="http://127.0.0.1/leak"</script><body>hi</body>',
    '<script>var s=\'<body>\';</script><body>hi</body>',
  ];
  for (const sample of decoyCases) {
    const out = buildPanelSrcDoc({
      html: sample,
      token,
      theme: 'light',
      layout: 'sheet',
      readOnly: true,
      pluginId: 'echo',
      panelId: 'board',
    });
    const cspIdx = out.indexOf('<meta http-equiv="Content-Security-Policy"');
    const bridgeIdx = out.indexOf('data-covey-panel-bridge="1"');
    const sampleIdx = out.indexOf(sample);
    assert.ok(cspIdx > 0 && bridgeIdx > cspIdx && sampleIdx > bridgeIdx, 'CSP 与桥接脚本必须严格位于插件原始字节 0 之前');
    assert.ok(out.endsWith(`\n${sample}`), '插件原始 HTML 不得被正则改写');
  }

  // 去除前导 UTF-8 BOM，避免 HTML5 解析器提前闭合 <head>
  const withBom = buildPanelSrcDoc({
    html: '\uFEFF<div id="frag">ok</div>',
    token,
    theme: 'light',
    layout: 'sheet',
    readOnly: true,
    pluginId: 'echo',
    panelId: 'board',
  });
  assert.ok(withBom.endsWith('\n<div id="frag">ok</div>'));
});

test('panelDoc：消息解析兼容 propose_action 与 steer_request 脚手架协议，并严守令牌/大小/导航/限流护栏', () => {
  const token = '0123456789abcdef0123456789abcdef';
  assert.equal(parsePanelMessage({ [PANEL_MSG_TAG]: 0, token, type: 'ready' }, token), null);
  assert.equal(parsePanelMessage({ [PANEL_MSG_TAG]: 1, token: 'bad', type: 'ready' }, token), null);
  assert.deepEqual(parsePanelMessage({ [PANEL_MSG_TAG]: 1, token, type: 'ready', sdkVersion: 1 }, token), {
    type: 'ready',
    sdkVersion: 1,
  });

  const prop = parsePanelMessage(
    {
      [PANEL_MSG_TAG]: 1,
      token,
      type: 'propose_action',
      proposalId: 'p-1',
      mode: 'send',
      action: 'submit_review',
      title: '发送 2 条代码评论',
      summary: '涉及 auth.ts 与 login.ts',
      promptText: '请修复这两处空指针检查',
      structured: { files: 2 },
      highRisk: false,
    },
    token,
  );
  assert.equal(prop?.type, 'propose_action');
  assert.equal(prop.proposal.action, 'submit_review');
  assert.deepEqual(prop.proposal.structured, { files: 2 });

  // 兼容官方静态脚手架的 steer_request 协议
  const compat = parsePanelMessage(
    {
      [PANEL_MSG_TAG]: 1,
      token,
      type: 'steer_request',
      req_id: 'r-42',
      idempotency_key: 'idem-42',
      summary: '让模型复核日志',
      text: '请检查最新错误栈并定位根因',
    },
    token,
  );
  assert.equal(compat?.type, 'propose_action');
  assert.equal(compat.proposal.compatReqId, 'r-42');
  assert.equal(compat.proposal.proposalId, 'idem-42');

  // 超过 64 KiB 单条消息直接丢弃
  assert.equal(
    parsePanelMessage({ [PANEL_MSG_TAG]: 1, token, type: 'propose_action', promptText: 'x'.repeat(70 * 1024) }, token),
    null,
  );
  assert.equal(
    parsePanelMessage({ [PANEL_MSG_TAG]: 1, token, type: 'tool_call_read', reqId: 'q1', tool: 'bad tool' }, token),
    null,
  );

  // 导航二次加载熔断与推送门禁
  const tracker = createPanelLoadTracker();
  const boot = { theme: 'light', layout: 'rail', readOnly: false };
  const entry = tracker.setActive(token, boot);
  assert.equal(canPushPanelMessage(entry), false);
  assert.deepEqual(tracker.onLoad(token, boot), { loads: 1, navBlocked: false });
  entry.ready = true;
  assert.equal(canPushPanelMessage(entry), true);
  assert.deepEqual(tracker.onLoad(token, boot), { loads: 2, navBlocked: true });
  assert.equal(tracker.onLoad('stale-token', boot), null);
  assert.equal(canPushPanelMessage(entry), false);

  // 30 msg/s 令牌桶限流
  const limiter = createPanelRateLimiter();
  for (let i = 0; i < 30; i += 1) assert.equal(limiter.allow(1000 + i), true);
  assert.equal(limiter.allow(1050), false);
  assert.equal(limiter.allow(2050), true);
});

test('panelStream：SSE 分块解析（含 retry 指令）、事件合并去重（200 上限）与抖动退避曲线', (t) => {
  assert.equal(panelBackoffMs(0), 1000);
  assert.equal(panelBackoffMs(1), 2000);
  assert.equal(panelBackoffMs(2), 5000);
  assert.equal(panelBackoffMs(9), 5000);
  let randVal = 0;
  t.mock.method(Math, 'random', () => randVal);
  assert.equal(panelBackoffWithJitterMs(0), 750);
  randVal = 0.5;
  assert.equal(panelBackoffWithJitterMs(0), 1000);
  assert.equal(panelBackoffWithJitterMs(0, 4000), 4000);
  randVal = 1;
  assert.equal(panelBackoffWithJitterMs(0), 1250);

  const frames = [];
  const retries = [];
  const parser = createSseParser((f) => frames.push(f), (ms) => retries.push(ms));
  parser.push(': ping\r\nretry: 3000\r\nretry: invalid\r\nretry: 100\r\nretry: 999999\r\nid: 7\r\nevent: panel_event\r\ndata: {"seq":');
  parser.push('7}\r\n\r\nevent: reset\ndata: {}\n\n');
  parser.finish();
  assert.equal(frames.length, 2);
  assert.equal(frames[0].id, '7');
  assert.equal(frames[0].event, 'panel_event');
  assert.equal(frames[0].data, '{"seq":7}');
  assert.equal(frames[1].event, 'reset');
  assert.deepEqual(retries, [3000, 500, 60_000]);

  const big = Array.from({ length: 210 }, (_, i) => ({
    topic_key: TOPIC,
    plugin_id: 'echo',
    panel_id: 'board',
    seq: i + 1,
    kind: 'tool_result',
    ts: 1000 + i,
  }));
  const merged = mergePanelEvents(big.slice(0, 5), big);
  assert.equal(merged.length, 200);
  assert.equal(merged[0].seq, 11);
  assert.equal(merged[199].seq, 210);
});

test('panelStream：SSE 409 降级长轮询、reset 重拉快照、payload_ref 拉取与 gone 解绑状态机', async () => {
  const enc = new TextEncoder();
  const makeStreamResp = (chunks) =>
    new Response(
      new ReadableStream({
        start(ctrl) {
          for (const c of chunks) ctrl.enqueue(enc.encode(c));
          ctrl.close();
        },
      }),
      { status: 200, headers: { 'content-type': 'text/event-stream' } },
    );

  // 场景 1：SSE 409 fallback -> 长轮询收到 payload_ref 事件 -> reset 重拉快照 -> 404 gone 优雅收尾
  let snapCalls = 0;
  let pollCalls = 0;
  let refDownloads = 0;
  const statuses = [];
  const events = [];
  let goneCount = 0;

  let ctrl;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('stream test timeout')), 5000);
    ctrl = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => {
          snapCalls += 1;
          if (snapCalls === 1) {
            return {
              kind: 'ok',
              snapshot: {
                topic_key: TOPIC,
                plugin_id: 'echo',
                panel_id: 'board',
                last_seq: 1,
                stream_mode: 'sse',
                backend_status: 'running',
                events: [{ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board', seq: 1, kind: 'tool_result', ts: 100 }],
                truncated: false,
              },
            };
          }
          return { kind: 'gone' };
        },
        openStream: async () =>
          new Response(JSON.stringify({ fallback: 'long_poll' }), {
            status: 409,
            headers: { 'content-type': 'application/json' },
          }),
        fetchEvents: async () => {
          pollCalls += 1;
          if (pollCalls === 1) {
            return {
              kind: 'ok',
              poll: {
                last_seq: 2,
                waited: true,
                events: [
                  {
                    topic_key: TOPIC,
                    plugin_id: 'echo',
                    panel_id: 'board',
                    seq: 2,
                    kind: 'tool_result',
                    ts: 200,
                    payload_ref: { upload_id: 'a'.repeat(32), bytes: 12, sha256: sha256('{"rows":[9]}') },
                  },
                ],
              },
            };
          }
          return { kind: 'ok', poll: { last_seq: 2, waited: true, events: [], reset: true } };
        },
        resolvePayloadRef: async () => {
          refDownloads += 1;
          return { rows: [9] };
        },
        sleep: async () => {},
      },
      {
        onStatus: (st) => statuses.push(st),
        onSnapshot: () => {},
        onEvent: (ev) => events.push(ev),
        onGone: () => {
          goneCount += 1;
          clearTimeout(timer);
          resolve();
        },
        onError: () => {},
      },
    );
    ctrl.start();
  });
  ctrl.stop();

  assert.equal(snapCalls, 2);
  assert.equal(pollCalls, 2);
  assert.equal(refDownloads, 1);
  assert.equal(goneCount, 1);
  assert.deepEqual(events[0].payload, { rows: [9] });
  assert.ok(statuses.includes('live_poll'));
  assert.equal(statuses[statuses.length - 1], 'gone');

  // 场景 2：SSE 正常收事件后遇 event: gone 立即停流
  const sseEvents = [];
  let sseGone = 0;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('sse gone timeout')), 5000);
    const c2 = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 1,
            stream_mode: 'sse',
            backend_status: 'running',
            events: [],
            truncated: false,
          },
        }),
        openStream: async () =>
          makeStreamResp([
            'id: 2\nevent: panel_event\ndata: {"topic_key":"0123456789abcdef","plugin_id":"echo","panel_id":"board","seq":2,"kind":"server_event","ts":300,"payload":{"x":1}}\n\n',
            'event: gone\ndata: {}\n\n',
          ]),
        fetchEvents: async () => ({ kind: 'gone' }),
        resolvePayloadRef: async () => null,
        sleep: async () => {},
      },
      {
        onStatus: () => {},
        onSnapshot: () => {},
        onEvent: (ev) => sseEvents.push(ev),
        onGone: () => {
          sseGone += 1;
          clearTimeout(timer);
          c2.stop();
          resolve();
        },
        onError: () => {},
      },
    );
    c2.start();
  });
  assert.equal(sseGone, 1);
  assert.equal(sseEvents.length, 1);
  assert.equal(sseEvents[0].seq, 2);
});

test('panelStream：P0-2 长轮询游标仅按实收事件推进（50 条上限不漏 151..180）', async () => {
  const all = Array.from({ length: 80 }, (_, i) => ({
    topic_key: TOPIC,
    plugin_id: 'echo',
    panel_id: 'board',
    seq: 101 + i,
    kind: 'tool_result',
    ts: 1000 + i,
    payload: { i },
  }));
  const delivered = [];
  const seenAfter = [];
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('cursor jump test timeout')), 5000);
    const c = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 100,
            stream_mode: 'long_poll',
            backend_status: 'running',
            events: [],
            truncated: false,
          },
        }),
        openStream: async () => new Response(null, { status: 409 }),
        fetchEvents: async (_t, _p, _b, opts) => {
          seenAfter.push(opts.afterSeq);
          const slice = all.filter((e) => e.seq > opts.afterSeq).slice(0, opts.limit);
          if (slice.length === 0) {
            clearTimeout(timer);
            c.stop();
            resolve();
            return { kind: 'ok', poll: { last_seq: 180, waited: true, events: [] } };
          }
          return { kind: 'ok', poll: { last_seq: 180, waited: false, events: slice } };
        },
        sleep: async () => {},
      },
      {
        onStatus: () => {},
        onSnapshot: () => {},
        onEvent: (ev) => delivered.push(ev.seq),
        onGone: () => {},
      },
    );
    c.start();
  });
  assert.equal(delivered.length, 80);
  assert.equal(delivered[0], 101);
  assert.equal(delivered[79], 180);
  assert.deepEqual(seenAfter, [100, 150, 180]);
});

test('panelStream：P1-2 中止后绝不触发 onSnapshot/onGone；P1-5/N3/N7 退避、畸形响应升级与游标取大值；P2-13 401 停循环', async (t) => {
  t.mock.method(Math, 'random', () => 0.5);
  t.mock.timers.enable({ apis: ['Date'], now: 10_000 });

  // 1. loadSnapshot 在 resolvePayloadRef 期间被 stop() 中止时不得触发 onSnapshot
  let snapFired = 0;
  let releaseHydrate;
  const cAbort = createPanelStreamController(
    { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
    {
      fetchSnapshot: async () => ({
        kind: 'ok',
        snapshot: {
          topic_key: TOPIC,
          plugin_id: 'echo',
          panel_id: 'board',
          last_seq: 1,
          stream_mode: 'long_poll',
          backend_status: 'running',
          events: [
            {
              topic_key: TOPIC,
              plugin_id: 'echo',
              panel_id: 'board',
              seq: 1,
              kind: 'tool_result',
              ts: 1,
              payload_ref: { upload_id: 'b'.repeat(32), bytes: 2, sha256: sha256('{}') },
            },
          ],
          truncated: false,
        },
      }),
      openStream: async () => new Response(null, { status: 409 }),
      fetchEvents: async () => ({ kind: 'gone' }),
      resolvePayloadRef: () => new Promise((r) => { releaseHydrate = () => r({ ok: 1 }); }),
      sleep: async () => {},
    },
    {
      onStatus: () => {},
      onSnapshot: () => { snapFired += 1; },
      onEvent: () => {},
      onGone: () => {},
    },
  );
  cAbort.start();
  await new Promise((r) => setTimeout(r, 10));
  cAbort.stop();
  releaseHydrate?.();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(snapFired, 0);

  // 2. 短耗时 SSE 空断流 + retry: 3000 退避（使用 mock.timers 推进 Date.now，不往生产代码塞测试钩子）
  const enc = new TextEncoder();
  const sseSleeps = [];
  let sseOpens = 0;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('short sse backoff timeout')), 5000);
    const cShort = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 1,
            stream_mode: 'sse',
            backend_status: 'running',
            events: [],
            truncated: false,
          },
        }),
        openStream: async () => {
          sseOpens += 1;
          t.mock.timers.tick(40);
          if (sseOpens >= 3) {
            clearTimeout(timer);
            cShort.stop();
            resolve();
            return new Response(null, { status: 204 });
          }
          const chunk = sseOpens === 1 ? 'retry: 3000\n\n' : ': empty\n\n';
          return new Response(
            new ReadableStream({
              start(ctrl) {
                ctrl.enqueue(enc.encode(chunk));
                ctrl.close();
              },
            }),
            { status: 200, headers: { 'content-type': 'text/event-stream' } },
          );
        },
        fetchEvents: async () => ({ kind: 'gone' }),
        sleep: async (ms) => { sseSleeps.push(ms); },
      },
      { onStatus: () => {}, onSnapshot: () => {}, onEvent: () => {}, onGone: () => {} },
    );
    cShort.start();
  });
  assert.deepEqual(sseSleeps, [3000, 3000]);

  // 3. 快空轮询与连续 reset 均带退避
  const pollSleeps = [];
  let pollStep = 0;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('poll backoff timeout')), 5000);
    const cPoll = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 5,
            stream_mode: 'long_poll',
            backend_status: 'running',
            events: [],
            truncated: false,
          },
        }),
        openStream: async () => new Response(null, { status: 409 }),
        fetchEvents: async () => {
          pollStep += 1;
          t.mock.timers.tick(50);
          if (pollStep === 1) return { kind: 'ok', poll: { last_seq: 5, waited: true, events: [] } };
          if (pollStep === 2) return { kind: 'ok', poll: { last_seq: 5, waited: true, events: [], reset: true } };
          if (pollStep === 3) return { kind: 'ok', poll: { last_seq: 5, waited: true, events: [], reset: true } };
          clearTimeout(timer);
          cPoll.stop();
          resolve();
          return { kind: 'ok', poll: { last_seq: 5, waited: true, events: [] } };
        },
        sleep: async (ms) => { pollSleeps.push(ms); },
      },
      { onStatus: () => {}, onSnapshot: () => {}, onEvent: () => {}, onGone: () => {} },
    );
    cPoll.start();
  });
  assert.deepEqual(pollSleeps, [1000, 1000]);

  // 4. N3 + N7：快照游标取 max(last_seq, maxEventSeq)；畸形 200 轮询不归零 errAttempt，退避递增至 1s -> 2s -> 5s
  const malformedSleeps = [];
  let firstAfterSeq = -1;
  let malformedCalls = 0;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('malformed backoff timeout')), 5000);
    const cBad = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 10,
            stream_mode: 'long_poll',
            backend_status: 'running',
            events: [{ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board', seq: 12, kind: 'tool_result', ts: 12 }],
            truncated: false,
          },
        }),
        openStream: async () => new Response(null, { status: 409 }),
        fetchEvents: async (_t, _p, _b, opts) => {
          if (firstAfterSeq < 0) firstAfterSeq = opts.afterSeq;
          malformedCalls += 1;
          if (malformedCalls >= 4) {
            clearTimeout(timer);
            cBad.stop();
            resolve();
            return { kind: 'gone' };
          }
          return { kind: 'ok', poll: {} };
        },
        sleep: async (ms) => { malformedSleeps.push(ms); },
      },
      { onStatus: () => {}, onSnapshot: () => {}, onEvent: () => {}, onGone: () => {} },
    );
    cBad.start();
  });
  assert.equal(firstAfterSeq, 12, 'N7：快照初始游标必须取 snap.last_seq 与事件最大 seq 中较大值');
  assert.deepEqual(malformedSleeps, [1000, 2000, 5000], 'N3：畸形 200 响应必须按 1s -> 2s -> 5s 升级退避');

  // 5. SSE 401 立即转 unauthorized 并停止循环（绝不无限重试）
  let sse401Opens = 0;
  const st401 = [];
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('401 test timeout')), 5000);
    const c401 = createPanelStreamController(
      { topicKey: TOPIC, pluginId: 'echo', panelId: 'board' },
      {
        fetchSnapshot: async () => ({
          kind: 'ok',
          snapshot: {
            topic_key: TOPIC,
            plugin_id: 'echo',
            panel_id: 'board',
            last_seq: 1,
            stream_mode: 'sse',
            backend_status: 'running',
            events: [],
            truncated: false,
          },
        }),
        openStream: async () => {
          sse401Opens += 1;
          return new Response(JSON.stringify({ error: 'unauthorized' }), { status: 401 });
        },
        fetchEvents: async () => ({ kind: 'unauthorized' }),
        sleep: async () => {},
      },
      {
        onStatus: (s) => {
          st401.push(s);
          if (s === 'unauthorized') {
            clearTimeout(timer);
            setTimeout(() => { c401.stop(); resolve(); }, 20);
          }
        },
        onSnapshot: () => {},
        onEvent: () => {},
        onGone: () => {},
      },
    );
    c401.start();
  });
  assert.equal(sse401Opens, 1);
  assert.equal(st401[st401.length - 1], 'unauthorized');
});

test('docRoute 与 panelStore：独立分屏文档路由、话题选中记忆与 16 槽 LRU 缓存', () => {
  const dk = panelDocKey(TOPIC, 'code-review', 'diff_board');
  assert.equal(dk, `panel/${TOPIC}/code-review/diff_board`);
  assert.equal(isDocKeyValid(dk, new Set([TOPIC]), new Set()), true);
  assert.equal(isDocKeyValid(dk, new Set(), new Set()), false);
  assert.equal(panelDocPath(TOPIC, 'code-review', 'diff_board'), `/docs/panel/${TOPIC}/code-review/diff_board`);
  const parsed = parseDocKey(dk);
  assert.deepEqual(parsed, {
    docKind: 'panel',
    topicKey: TOPIC,
    pluginId: 'code-review',
    panelId: 'diff_board',
    key: dk,
  });
  assert.equal(docRoutePath(parsed), `/docs/panel/${TOPIC}/code-review/diff_board`);
  assert.deepEqual(parseDocRoute(`/docs/panel/${TOPIC}/code-review/diff_board`), parsed);

  const meta = resolveDocDisplayMeta(dk, {
    topics: [{ key: TOPIC, number: 88, title: '主话题', panel_refs: [makeRef()] }],
    projects: [],
  });
  assert.equal(meta.title, '变更审阅面板');
  assert.equal(meta.docKind, 'panel');
  assert.equal(meta.code, 'T88');

  setActivePanelForTopic(TOPIC, { pluginId: 'code-review', panelId: 'diff_board' });
  assert.deepEqual(usePanelStore.getState().activePanelByTopic[TOPIC], {
    pluginId: 'code-review',
    panelId: 'diff_board',
  });
  setMobilePanelOpen(TOPIC, true);
  assert.equal(usePanelStore.getState().mobileOpenByTopic[TOPIC], true);
  markPanelSeqSeen(TOPIC, 'code-review', 'diff_board', 5);
  markPanelSeqSeen(TOPIC, 'code-review', 'diff_board', 3);
  assert.equal(usePanelStore.getState().seenSeqByPanel[`${TOPIC}:code-review:diff_board`], 5);

  for (let i = 0; i < 18; i += 1) {
    setCachedPanelBundle({
      plugin_id: 'echo',
      panel_id: `p${i}`,
      sha256: String(i).padStart(64, 'a'),
      bytes: 10,
      version: '1.0.0',
      html: `<p>${i}</p>`,
    });
  }
  assert.equal(getCachedPanelBundle('echo', 'p0', '0'.padStart(64, 'a')), undefined);
  assert.equal(getCachedPanelBundle('echo', 'p17', '17'.padStart(64, 'a'))?.html, '<p>17</p>');

  // P1-8：全局单实例占用登记（split 优先于 rail，rail 不可反向抢占 split，释放后自动可重新申领）
  resetPanelStoreForTest();
  const instKey = panelInstanceKey(TOPIC, 'code-review', 'diff_board');
  claimPanelHost(instKey, 'rail-1', 'rail');
  assert.deepEqual(usePanelStore.getState().activeHosts[instKey], { holderId: 'rail-1', layout: 'rail' });
  claimPanelHost(instKey, 'split-1', 'split');
  assert.deepEqual(usePanelStore.getState().activeHosts[instKey], { holderId: 'split-1', layout: 'split' });
  claimPanelHost(instKey, 'rail-1', 'rail');
  assert.deepEqual(usePanelStore.getState().activeHosts[instKey], { holderId: 'split-1', layout: 'split' });
  releasePanelHost(instKey, 'rail-1');
  assert.deepEqual(usePanelStore.getState().activeHosts[instKey], { holderId: 'split-1', layout: 'split' });
  releasePanelHost(instKey, 'split-1');
  assert.equal(usePanelStore.getState().activeHosts[instKey], undefined);
  claimPanelHost(instKey, 'rail-1', 'rail');
  assert.deepEqual(usePanelStore.getState().activeHosts[instKey], { holderId: 'rail-1', layout: 'rail' });

  // N1：按话题+面板键存储与清理轮次过滤状态（不依赖 URL 残留 ?turn=）
  setPanelTurnFilter(TOPIC, 'code-review', 'diff_board', 't1');
  setPanelTurnFilter('other-topic', 'code-review', 'diff_board', 't9');
  assert.equal(usePanelStore.getState().turnFilterByPanel[instKey], 't1');
  setPanelTurnFilter(TOPIC, 'code-review', 'diff_board', '');
  assert.equal(usePanelStore.getState().turnFilterByPanel[instKey], undefined);
  setPanelTurnFilter(TOPIC, 'code-review', 'diff_board', 't2');
  clearPanelTurnFiltersForTopic(TOPIC);
  assert.equal(usePanelStore.getState().turnFilterByPanel[instKey], undefined);
  assert.equal(usePanelStore.getState().turnFilterByPanel['other-topic:code-review:diff_board'], 't9');
  resetPanelStoreForTest();
});

test('P2-5 / N6：opToPending 与 buildResendPlan 完整保留 panel_origin 且绝不夹带互斥字段或附件', () => {
  const origin = {
    plugin_id: 'code-review',
    panel_id: 'diff_board',
    panel_title: '变更审阅面板',
    action: 'submit_review',
    proposal_id: 'prop-9',
    turn_key: 'turn-3',
    structured: { count: 2 },
  };
  const pending = opToPending({
    opId: 'op-panel-1',
    kind: 'say',
    topicKey: TOPIC,
    phase: 'unsent',
    message: '网络中断',
    createdAt: 1000,
    updatedAt: 1000,
    settled: false,
    intent: {
      type: 'say',
      text: '请复核 auth.ts',
      baseSeq: 5,
      targetTopicKey: TOPIC,
      panelOrigin: origin,
    },
  });
  assert.deepEqual(pending.panelOrigin, origin);

  const plan = buildResendPlan(
    {
      ...pending,
      room: true,
      replyExternal: true,
      to: ['other'],
      files: [{ id: 'f1', name: 'a.txt', mime: 'text/plain', size: 12 }],
      reuseImages: ['a'.repeat(32)],
    },
    {
      viewTopicKey: TOPIC,
      inRoom: true,
      roomLead: true,
      running: false,
      stopping: false,
      queuedNow: false,
      queuedJobsCount: 0,
      canQueueSend: true,
    },
  );
  assert.ok(plan);
  assert.deepEqual(plan.panelOrigin, origin);
  assert.deepEqual(plan.payload.panel_origin, origin);
  assert.deepEqual(plan.files, []);
  assert.deepEqual(plan.reuseImages, []);
  for (const forbidden of ['target_job_id', 'quote', 'room', 'target_room', 'from_activity', 'to', 'integrator', 'reply_external', 'files', 'reuse_images']) {
    assert.equal(Object.hasOwn(plan.payload, forbidden), false);
  }
});

test('安全与接线守卫：严格沙箱不含 allow-same-origin、单实例占用、防覆盖确认锁定、防伪气泡与样式分层', () => {
  const docSrc = readFileSync(new URL('../client/src/cv/panelDoc.ts', import.meta.url), 'utf8');
  assert.equal(/<head\\b|<body\\b/u.test(docSrc), false, 'panelDoc.ts 不得再保留正则扫描 <head> 或 <body>');
  assert.equal(docSrc.includes('topicTitle'), false, 'panelDoc.ts 不得透传 topicTitle');
  assert.equal(docSrc.includes('topicNumber'), false, 'panelDoc.ts 不得透传 topicNumber');

  const streamSrc = readFileSync(new URL('../client/src/cv/panelStream.ts', import.meta.url), 'utf8');
  assert.equal(streamSrc.includes('res.poll.last_seq > cursor'), false, 'panelStream.ts 不得把 cursor 直接跳到 res.poll.last_seq');
  assert.equal(/\bnow\?:\s*\(\)\s*=>/u.test(streamSrc), false, 'N7：PanelStreamDeps 不得保留单测专用 now 钩子');
  assert.equal(/\brandom\?:\s*\(\)\s*=>/u.test(streamSrc), false, 'N7：PanelStreamDeps 不得保留单测专用 random 钩子');

  const hostSrc = readFileSync(new URL('../client/src/cv/SandboxPanelHost.tsx', import.meta.url), 'utf8');
  assert.match(hostSrc, /sandbox="allow-scripts"/u);
  assert.match(hostSrc, /referrerPolicy="no-referrer"/u);
  assert.equal(hostSrc.includes('allow-same-origin'), false);
  assert.equal(hostSrc.includes('topicTitle'), false, 'SandboxPanelHost 不得透传 topicTitle');
  assert.equal(hostSrc.includes('topicNumber'), false, 'SandboxPanelHost 不得透传 topicNumber');
  assert.match(hostSrc, /key=\{proposal\.proposalId\}/u);
  assert.match(hostSrc, /trackerRef\.current\.isActive\(callToken\)/u);
  assert.match(hostSrc, /data-testid="panel-occupied-in-split"/u);
  assert.match(hostSrc, /data-testid="panel-turn-filter"/u);
  assert.match(hostSrc, /data-testid="panel-stream-unauthorized"/u);
  // P2-1：来源窗口与限流检查必须位于 parsePanelMessage 之前
  const srcCheckIdx = hostSrc.indexOf('ev.source !== frameRef.current.contentWindow');
  const rateCheckIdx = hostSrc.indexOf('rateRef.current.allow()');
  const parseIdx = hostSrc.indexOf('parsePanelMessage(raw, token)');
  assert.ok(srcCheckIdx > 0 && rateCheckIdx > srcCheckIdx && parseIdx > rateCheckIdx);

  const dockSrc = readFileSync(new URL('../client/src/cv/PanelConfirmDock.tsx', import.meta.url), 'utf8');
  assert.match(dockSrc, /PANEL_CONFIRM_LOCK_MS\s*=\s*(?:8\d\d|9\d\d|1000)\b/u);
  assert.match(dockSrc, /keyCode\s*===\s*229/u);
  assert.match(dockSrc, /disabled=\{readOnly \|\| sending \|\| !armed\}/u);

  const railSrc = readFileSync(new URL('../client/src/cv/GlobalNoteRail.tsx', import.meta.url), 'utf8');
  assert.match(railSrc, /parsed\?\.docKind === 'canvas'/u);
  assert.match(railSrc, /parsed\?\.docKind === 'panel'/u);
  assert.match(railSrc, /hidden=\{activeTab !== 'panel'\}/u);
  assert.match(railSrc, /key=\{topicKeyForScope\}/u);
  assert.match(railSrc, /handleCloseRail/u);

  const docViewSrc = readFileSync(new URL('../client/src/cv/PanelDocView.tsx', import.meta.url), 'utf8');
  assert.match(docViewSrc, /usePaneActive\(\)/u);
  assert.match(docViewSrc, /paused=\{!paneActive\}/u);
  assert.match(docViewSrc, /closePaneTab\(tabId\(/u);

  const topicSrc = readFileSync(new URL('../client/src/cv/TopicPage.tsx', import.meta.url), 'utf8');
  assert.equal(topicSrc.includes("${key}|${deepLinkKey}|${desktop ? 'd' : 'm'}"), false, 'deepLinkConsumedRef 不得把 desktop 写进签名');

  const feedWinSrc = readFileSync(new URL('../client/src/cv/useFeedWindow.ts', import.meta.url), 'utf8');
  assert.equal(feedWinSrc.includes("searchParams.has('panel')"), false, 'N1：useFeedWindow.ts 必须恢复一律剥掉 ?turn= 的一次性定位语义');

  const chatSrc = readFileSync(new URL('../client/src/cv/chatTurn.tsx', import.meta.url), 'utf8');
  assert.match(chatSrc, /o\.panel_origin/u);
  assert.match(chatSrc, /data-testid="turn-panel-origin"/u);

  const qSrc = readFileSync(new URL('../client/src/cv/Question.tsx', import.meta.url), 'utf8');
  assert.match(qSrc, /\.panel-msheet/u);

  const opSrc = readFileSync(new URL('../client/src/cv/opTrack.ts', import.meta.url), 'utf8');
  assert.match(opSrc, /'panel_call'/u);

  const cssSrc = readFileSync(new URL('../client/src/cv/panel.css', import.meta.url), 'utf8');
  assert.match(cssSrc, /@layer ui\s*\{/u);
  assert.match(cssSrc, /@layer desktop\s*\{/u);
  assert.match(cssSrc, /@layer phone\s*\{/u);
  assert.match(cssSrc, /\.cv\.m \.pa-confirm-preview\.is-expanded/u);
  assert.match(cssSrc, /\.cv\.m \.pa-confirm-acts\s*\{[^}]*position:\s*sticky/u);
  assert.match(cssSrc, /var\(--wm-inset,\s*var\(--wm-clear-y\)\)/u);
  assert.equal(cssSrc.includes('padding-bottom: 56px'), false, '桌面水印避让不得写死 56px');
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(cssSrc), false);
});
