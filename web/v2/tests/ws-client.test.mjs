// HubWsClient 单测：单条 /api/v1/ws 游标重放、去重、频道订阅重放、grace 宽限期与 resync_required 3 次防风暴熔断。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { HubWsClient, MAX_RESYNC_ATTEMPTS } from '@v2/net';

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

function withFakeWebSocket(t) {
  const original = globalThis.WebSocket;
  FakeWebSocket.instances = [];
  globalThis.WebSocket = FakeWebSocket;
  t.after(() => {
    globalThis.WebSocket = original;
  });
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

test('wsClient 握手、游标重放去重、频道 sub 重放、ping/pong 与 hub_restarting 宽限重连', async (t) => {
  withFakeWebSocket(t);
  const deltas = [];
  const states = [];

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    reconnectBaseMs: 10,
    reconnectMaxMs: 20,
    onStateChange: (s) => states.push(s),
    onDelta: (f) => deltas.push(f.seq),
    onResync: async () => ({ generation: 'g1', afterSeq: 10 }),
  });
  t.after(() => client.stop());

  const releaseSub = client.subscribe('topic:t_1', { afterStepSeq: 4, foldWork: true });
  client.start({ generation: 'g1', afterSeq: 10 });

  assert.equal(FakeWebSocket.instances.length, 1);
  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  assert.deepEqual(sock1.sent[0], {
    t: 'hello',
    generation: 'g1',
    after_seq: 10,
    client_rev: 'v2',
    subscriptions: ['topic:t_1'],
  });

  sock1.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 12, min_seq: 1, server_time: 1 });
  assert.equal(client.getState(), 'live');
  assert.deepEqual(sock1.sent[1], {
    t: 'sub',
    channel: 'topic:t_1',
    after_step_seq: 4,
    fold_work: true,
  });

  // 重复游标忽略，合法增量顺序推进
  sock1.emitFrame({ t: 'delta', generation: 'g1', seq: 10, entity: 'topic', id: 't_1', op: 'upsert', rev: 1 });
  sock1.emitFrame({ t: 'delta', generation: 'g1', seq: 11, entity: 'topic', id: 't_1', op: 'upsert', rev: 2 });
  sock1.emitFrame({ t: 'delta', generation: 'g1', seq: 12, entity: 'topic', id: 't_1', op: 'upsert', rev: 3 });
  assert.deepEqual(deltas, [11, 12]);
  assert.deepEqual(client.getCursor(), { generation: 'g1', afterSeq: 12 });

  // ping 自动回 pong
  sock1.emitFrame({ t: 'ping', ts: 999 });
  assert.deepEqual(sock1.sent.at(-1), { t: 'pong', ts: 999 });

  // hub_restarting 宽限重连携带最新游标 12
  sock1.emitFrame({ t: 'hub_restarting', grace_seconds: 30, reason: 'upgrade' });
  assert.equal(client.getState(), 'grace');
  sock1.emitClose(1001);
  assert.equal(client.getState(), 'grace');

  await wait(30);
  assert.equal(FakeWebSocket.instances.length, 2);
  const sock2 = FakeWebSocket.instances[1];
  sock2.emitOpen();
  assert.equal(sock2.sent[0].after_seq, 12);
  sock2.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 12, min_seq: 1, server_time: 2 });
  assert.equal(client.getState(), 'live');

  releaseSub();
  assert.deepEqual(sock2.sent.at(-1), { t: 'unsub', channel: 'topic:t_1' });
  assert.ok(states.includes('grace'));
});

test('resync_required 连续 3 次 bootstrap 失败触发防风暴熔断并支持 manualResync 恢复', async (t) => {
  withFakeWebSocket(t);
  let resyncCalls = 0;
  let shouldFail = true;
  let haltedInfo = null;

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    resyncBaseMs: 5,
    onResync: async () => {
      resyncCalls += 1;
      if (shouldFail) throw new Error(`bootstrap fail #${resyncCalls}`);
      return { generation: 'g2', afterSeq: 200 };
    },
    onHalted: (info) => {
      haltedInfo = info;
    },
  });
  t.after(() => client.stop());

  client.start({ generation: 'g1', afterSeq: 1 });
  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  sock1.emitFrame({ t: 'resync_required', reason: 'cursor_expired', generation: 'g2', head_seq: 200 });

  await wait(80);
  assert.equal(resyncCalls, MAX_RESYNC_ATTEMPTS);
  assert.equal(client.getState(), 'halted');
  assert.ok(haltedInfo);
  assert.equal(haltedInfo.attempts, 3);
  assert.equal(haltedInfo.lastReason, 'cursor_expired');
  assert.match(haltedInfo.lastError, /bootstrap fail #3/);

  // 熔断后等待一段时间不得继续打爆 bootstrap
  await wait(40);
  assert.equal(resyncCalls, 3);

  // 手动刷新恢复正常连接
  shouldFail = false;
  await client.manualResync();
  assert.equal(resyncCalls, 4);
  const sock2 = FakeWebSocket.instances.at(-1);
  sock2.emitOpen();
  sock2.emitFrame({ t: 'hello_ok', generation: 'g2', head_seq: 200, min_seq: 100, server_time: 3 });
  assert.equal(client.getState(), 'live');
  assert.deepEqual(client.getCursor(), { generation: 'g2', afterSeq: 200 });
});

test('resync_required 服务端反复打回风暴：即使 bootstrap 返回 200，最多自动重同步 3 次即熔断', async (t) => {
  withFakeWebSocket(t);
  let resyncCalls = 0;
  let halted = false;

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    resyncBaseMs: 5,
    stableWindowMs: 5_000,
    onResync: async () => {
      resyncCalls += 1;
      return { generation: `g-${resyncCalls}`, afterSeq: resyncCalls * 10 };
    },
    onHalted: () => {
      halted = true;
    },
  });
  t.after(() => client.stop());

  client.start({ generation: 'g-0', afterSeq: 0 });
  for (let round = 0; round < 4; round += 1) {
    const sock = FakeWebSocket.instances.at(-1);
    sock.emitOpen();
    sock.emitFrame({ t: 'resync_required', reason: 'generation_changed', generation: 'g-next', head_seq: 99 });
    await wait(35);
    if (client.getState() === 'halted') break;
  }

  assert.equal(resyncCalls, 3);
  assert.equal(halted, true);
  assert.equal(client.getState(), 'halted');
});

test('Close 4401 触发认证失效回调并停止自动重连，Close 4008 走受控 slow_consumer resync', async (t) => {
  withFakeWebSocket(t);
  let authExpired = 0;
  const reasons = [];

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    resyncBaseMs: 5,
    onAuthExpired: () => {
      authExpired += 1;
    },
    onResync: async (reason) => {
      reasons.push(reason);
      return { generation: 'g1', afterSeq: 88 };
    },
  });
  t.after(() => client.stop());

  client.start({ generation: 'g1', afterSeq: 1 });
  FakeWebSocket.instances[0].emitOpen();
  FakeWebSocket.instances[0].emitClose(4008);
  await wait(25);
  assert.deepEqual(reasons, ['slow_consumer']);

  const sock2 = FakeWebSocket.instances.at(-1);
  sock2.emitOpen();
  sock2.emitClose(4401);
  await wait(25);
  assert.equal(authExpired, 1);
  assert.equal(client.getState(), 'offline');
});

test('delta 到达不得击穿 stableWindowMs 防风暴熔断：4008 反复断开必须在第 3 次熔断', async (t) => {
  withFakeWebSocket(t);
  let resyncCalls = 0;
  let halted = false;

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    resyncBaseMs: 5,
    stableWindowMs: 5_000,
    onResync: async () => {
      resyncCalls += 1;
      return { generation: 'g1', afterSeq: resyncCalls * 10 };
    },
    onHalted: () => {
      halted = true;
    },
  });
  t.after(() => client.stop());

  client.start({ generation: 'g1', afterSeq: 0 });
  for (let round = 1; round <= 6; round += 1) {
    const sock = FakeWebSocket.instances.at(-1);
    sock.emitOpen();
    sock.emitFrame({
      t: 'hello_ok',
      generation: 'g1',
      head_seq: round * 10,
      min_seq: 1,
      server_time: round,
    });
    // 刚重连即收到 1 条新 delta，不得清零 resyncAttempts
    sock.emitFrame({
      t: 'delta',
      generation: 'g1',
      seq: round * 10 + 1,
      entity: 'topic',
      id: 't_1',
      op: 'upsert',
      rev: round,
    });
    sock.emitClose(4008);
    await wait(35);
    if (client.getState() === 'halted') break;
  }

  assert.equal(resyncCalls, MAX_RESYNC_ATTEMPTS);
  assert.equal(halted, true);
  assert.equal(client.getState(), 'halted');
});

test('manualResync 受 opEpoch 保护且 stop 后不篡改状态；心跳超时立刻切断半开连接重连', async (t) => {
  class HalfOpenWebSocket extends FakeWebSocket {
    close() {
      // 模拟半开 TCP：调用 sock.close() 不会立即触发 onclose
      this.closeCalled = true;
    }
  }
  const original = globalThis.WebSocket;
  HalfOpenWebSocket.instances = [];
  FakeWebSocket.instances = [];
  globalThis.WebSocket = HalfOpenWebSocket;
  t.after(() => {
    globalThis.WebSocket = original;
  });

  // 1) 心跳空闲超时立刻重连，不等对端 FIN
  const hbClient = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 10,
    idleTimeoutMs: 25,
    reconnectBaseMs: 10,
    reconnectMaxMs: 20,
    onResync: async () => ({ generation: 'g1', afterSeq: 1 }),
  });
  t.after(() => hbClient.stop());

  hbClient.start({ generation: 'g1', afterSeq: 1 });
  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  sock1.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 1, min_seq: 1, server_time: 1 });
  assert.equal(hbClient.getState(), 'live');

  await wait(80);
  assert.ok(sock1.closeCalled);
  assert.ok(FakeWebSocket.instances.length >= 2, '半开超时后必须主动新建重连 Socket');

  // 2) 并发 manualResync 与 stop() 期间 reject 不得覆写游标或状态
  let resolveFirst;
  let rejectSecond;
  let callIndex = 0;
  const epochClient = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    onResync: () => {
      callIndex += 1;
      if (callIndex === 1) {
        return new Promise((resolve) => {
          resolveFirst = resolve;
        });
      }
      return new Promise((_, reject) => {
        rejectSecond = reject;
      });
    },
  });
  t.after(() => epochClient.stop());

  const p1 = epochClient.manualResync();
  const p2 = epochClient.manualResync();
  resolveFirst({ generation: 'stale-gen', afterSeq: 999 });
  await p1;
  assert.notEqual(epochClient.getCursor().generation, 'stale-gen');

  epochClient.stop();
  rejectSecond(new Error('late failure after stop'));
  await p2;
  assert.equal(epochClient.getState(), 'idle');
});

test('频道订阅竞态防泄漏、二次变更重发 sub、jobStepSeqs 续传清理、Close 4009 与 NaN 防护', async (t) => {
  withFakeWebSocket(t);
  let replacedCalls = 0;
  const deltas = [];

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    reconnectBaseMs: 10,
    reconnectMaxMs: 20,
    onReplaced: () => {
      replacedCalls += 1;
    },
    onDelta: (f) => deltas.push(f.seq),
    onHelloOk: () => {
      // onHelloOk 内新订阅不得重复发送两次 sub
      client.subscribe('topic:late_join');
    },
    onResync: async () => ({ generation: 'g1', afterSeq: 1 }),
  });
  t.after(() => client.stop());

  const unsubEarly = client.subscribe('topic:cancel_before_ok');
  const unsubJob1 = client.subscribe('job:j_42', { afterStepSeq: 2, foldWork: false });
  client.start({ generation: 'g1', afterSeq: 5 });

  const sock1 = FakeWebSocket.instances[0];
  sock1.emitOpen();
  // hello 已发出后、hello_ok 到达前退订
  unsubEarly();
  sock1.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 5, min_seq: 1, server_time: 1 });

  assert.ok(
    sock1.sent.some((f) => f.t === 'unsub' && f.channel === 'topic:cancel_before_ok'),
    'hello_ok 前退订必须在 hello_ok 后补发 unsub',
  );
  assert.equal(
    sock1.sent.filter((f) => f.t === 'sub' && f.channel === 'topic:late_join').length,
    1,
    'onHelloOk 内新增订阅只应发送 1 次 sub',
  );

  // 同频道引用计数二次订阅变更 foldWork 应补发 sub；先释放 1 次不得发 unsub
  const unsubJob2 = client.subscribe('job:j_42', { foldWork: true });
  assert.deepEqual(sock1.sent.at(-1), {
    t: 'sub',
    channel: 'job:j_42',
    after_step_seq: 2,
    fold_work: true,
  });
  unsubJob2();
  assert.equal(sock1.sent.filter((f) => f.t === 'unsub' && f.channel === 'job:j_42').length, 0);

  // 收到 turn_step 推进 jobStepSeqs，在线态二次订阅续传最新 step_seq，并拒绝 NaN seq
  sock1.emitFrame({ t: 'turn_step', job_key: 'j_42', step_seq: 17, kind: 'tool', status: 'done', payload: {} });
  assert.equal(client.getJobStepSeq('j_42'), 17);
  const unsubJob3 = client.subscribe('job:j_42', { foldWork: false });
  assert.deepEqual(sock1.sent.at(-1), {
    t: 'sub',
    channel: 'job:j_42',
    after_step_seq: 17,
    fold_work: false,
  });
  unsubJob3();
  sock1.emitFrame({ t: 'delta', generation: 'g1', seq: Number.NaN, entity: 'topic', id: 't_1', op: 'upsert', rev: 1 });
  assert.equal(deltas.length, 0);
  assert.equal(client.getCursor().afterSeq, 5);

  // 附录 A6.3：普通断线重连必须清空 jobStepSeqs 并从 after_step_seq=0 恢复，避免遗漏旧步骤状态变更
  sock1.emitClose(1006);
  await wait(30);
  const sock2 = FakeWebSocket.instances.at(-1);
  sock2.emitOpen();
  sock2.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 5, min_seq: 1, server_time: 2 });
  assert.equal(client.getJobStepSeq('j_42'), undefined, '普通重连后必须清空 jobStepSeqs 游标');
  assert.ok(
    sock2.sent.some((f) => f.t === 'sub' && f.channel === 'job:j_42' && f.after_step_seq === 0),
    '普通重连后 sub 必须从 after_step_seq=0 恢复',
  );

  // 重连后在线态新收到的 turn_step 正常记录，退订后清理
  sock2.emitFrame({ t: 'turn_step', job_key: 'j_42', step_seq: 18, kind: 'tool', status: 'done', payload: {} });
  assert.equal(client.getJobStepSeq('j_42'), 18);
  unsubJob1();
  assert.equal(client.getJobStepSeq('j_42'), undefined);

  // Close 4009 触发 onReplaced 且停在 offline 不再自动重连
  const countBefore4009 = FakeWebSocket.instances.length;
  sock2.emitClose(4009);
  await wait(35);
  assert.equal(replacedCalls, 1);
  assert.equal(client.getState(), 'offline');
  assert.equal(FakeWebSocket.instances.length, countBefore4009);
});

test('stop() 清零 resyncAttempts（熔断后重登可正常重试），onStateChange(live) 新订阅不重复发 sub', async (t) => {
  withFakeWebSocket(t);
  let resyncCalls = 0;
  let shouldFail = true;

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18660/api/v1/ws',
    pingIntervalMs: 60_000,
    resyncBaseMs: 5,
    onStateChange: (state) => {
      if (state === 'live') {
        client.subscribe('topic:on_live_sub');
      }
    },
    onResync: async () => {
      resyncCalls += 1;
      if (shouldFail) throw new Error('boom');
      return { generation: 'g3', afterSeq: 50 };
    },
  });
  t.after(() => client.stop());

  client.start({ generation: 'g1', afterSeq: 1 });
  FakeWebSocket.instances[0].emitOpen();
  FakeWebSocket.instances[0].emitFrame({
    t: 'resync_required',
    reason: 'cursor_expired',
    generation: 'g2',
    head_seq: 10,
  });
  await wait(70);
  assert.equal(client.getState(), 'halted');
  assert.equal(resyncCalls, MAX_RESYNC_ATTEMPTS);

  // 熔断后执行 stop() 再 start()，resyncAttempts 必须归零，不再 0 次重试即熔断
  client.stop();
  assert.equal(client.getResyncAttempts(), 0);
  shouldFail = false;
  client.start({ generation: 'g2', afterSeq: 10 });
  const sockAfterStop = FakeWebSocket.instances.at(-1);
  sockAfterStop.emitOpen();
  sockAfterStop.emitFrame({
    t: 'resync_required',
    reason: 'cursor_expired',
    generation: 'g3',
    head_seq: 50,
  });
  await wait(35);
  assert.equal(resyncCalls, MAX_RESYNC_ATTEMPTS + 1);
  assert.notEqual(client.getState(), 'halted');

  const liveSock = FakeWebSocket.instances.at(-1);
  liveSock.emitOpen();
  liveSock.emitFrame({ t: 'hello_ok', generation: 'g3', head_seq: 50, min_seq: 1, server_time: 9 });
  assert.equal(
    liveSock.sent.filter((f) => f.t === 'sub' && f.channel === 'topic:on_live_sub').length,
    1,
    'onStateChange(live) 内新订阅只应发送 1 次 sub',
  );
});

test('第一步 WS 协议：hello 透传 bot_id、仅订阅 bot:<id> 频道并分发 bridge 帧不推进 seq', async (t) => {
  withFakeWebSocket(t);
  const bridges = [];

  const client = new HubWsClient({
    url: 'ws://127.0.0.1:18650/api/v1/ws',
    pingIntervalMs: 60_000,
    onBridge: (frame) => bridges.push(frame),
    onResync: async () => ({ botId: 'bot_b', generation: 'g2', afterSeq: 20 }),
  });
  t.after(() => client.stop());

  client.subscribe('bot:bot_a');
  client.start({ botId: 'bot_a', generation: 'g1', afterSeq: 7 });

  const sock = FakeWebSocket.instances[0];
  sock.emitOpen();
  assert.deepEqual(sock.sent[0], {
    t: 'hello',
    bot_id: 'bot_a',
    generation: 'g1',
    after_seq: 7,
    client_rev: 'v2',
    subscriptions: ['bot:bot_a'],
  });

  sock.emitFrame({ t: 'hello_ok', generation: 'g1', head_seq: 7, min_seq: 1, server_time: 100 });
  sock.emitFrame({
    t: 'bridge',
    online: false,
    at: 95,
    reconcile_degraded: true,
  });

  assert.equal(bridges.length, 1);
  assert.equal(bridges[0].online, false);
  assert.equal(bridges[0].reconcile_degraded, true);
  assert.deepEqual(client.getCursor(), { botId: 'bot_a', generation: 'g1', afterSeq: 7 });
});
