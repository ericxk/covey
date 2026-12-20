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
