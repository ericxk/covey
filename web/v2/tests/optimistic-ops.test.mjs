// optimisticOps 与 hubClient 单测：乐观 overlay、按 seq 自动收口、失败无损回滚、幂等头与嵌套 HubApiError.detail。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CSRF_HEADER, CSRF_VALUE, OP_ID_HEADER } from '@v2/shared';
import { createHubClient, HubRequestError } from '@v2/net';
import { EntityStore, executeOptimisticOp, retryOptimisticOp } from '@v2/store';

function seedStore() {
  const store = new EntityStore();
  store.applyBootstrap({
    generation: 'gen-ops',
    head_seq: 100,
    desk_topics: [
      {
        id: 't_7',
        number: 7,
        title: '原始标题',
        tone: 'waiting',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: true,
        dismissed: false,
        updated_at: 1000,
        rev: 4,
      },
    ],
  });
  store.flush();
  return store;
}

test('optimisticOps：入队即刻叠加、不污染真源、ack 等 seq 抵达自动收口', () => {
  const store = seedStore();
  const baseRef = store.getEntity('topic', 't_7');
  assert.equal(baseRef, store.getRawEntity('topic', 't_7'));

  const op = store.enqueueOp({
    kind: 'topic_rename',
    target: { topic_id: 't_7' },
    expect_rev: 4,
    payload: { title: '乐观新标题' },
  });
  assert.equal(store.getEntity('topic', 't_7')?.title, '乐观新标题');
  assert.equal(store.getRawEntity('topic', 't_7')?.title, '原始标题');

  // 多次读 getEntity 在未变时保持引用恒等（useSyncExternalStore 要求）
  assert.equal(store.getEntity('topic', 't_7'), store.getEntity('topic', 't_7'));

  // 回执 seq=105 尚未被 delta 追上：保留 overlay 避免闪回
  store.acknowledgeOp(op.opId, {
    op_id: op.opId,
    ok: true,
    generation: 'gen-ops',
    seq: 105,
  });
  assert.equal(store.getInflightOps().length, 1);
  assert.equal(store.getEntity('topic', 't_7')?.title, '乐观新标题');

  // seq=105 的 delta 到达后自动收口并恢复零拷贝直出真源
  store.applyDelta({
    t: 'delta',
    generation: 'gen-ops',
    seq: 105,
    entity: 'topic',
    id: 't_7',
    op: 'upsert',
    rev: 5,
    patch: { title: '服务端确认标题' },
  });
  assert.equal(store.getInflightOps().length, 0);
  assert.equal(store.getEntity('topic', 't_7')?.title, '服务端确认标题');
  assert.equal(store.getEntity('topic', 't_7'), store.getRawEntity('topic', 't_7'));
});

test('optimisticOps：写命令失败立刻撤除 overlay 无损回滚，markOpRetrying 复用原 opId', () => {
  const store = seedStore();
  const op = store.enqueueOp(
    {
      kind: 'seen',
      target: { topic_id: 't_7' },
      payload: {},
    },
    { opId: 'op-fixed-1' },
  );
  assert.equal(store.getEntity('topic', 't_7')?.unread, false);

  const retried = store.markOpRetrying(op.opId);
  assert.equal(retried?.opId, 'op-fixed-1');
  assert.equal(retried?.attempts, 2);

  store.failOp(op.opId, { code: 'rev_conflict', message: '版本冲突' });
  assert.equal(store.getEntity('topic', 't_7')?.unread, true);
  assert.equal(store.getInflightOps()[0]?.status, 'failed');
  assert.equal(store.getInflightOps()[0]?.error?.code, 'rev_conflict');
});

test('executeOptimisticOp 与 hubClient：强制附带 CSRF/Op-Id、校验 39 写命令并解析嵌套 HubApiError.detail', async (t) => {
  const originalFetch = globalThis.fetch;
  const captured = [];
  let mode = 'ok';

  globalThis.fetch = async (url, init) => {
    const headers = new Headers(init.headers);
    captured.push({ url, method: init.method, headers, body: init.body });
    if (mode === 'conflict') {
      return new Response(
        JSON.stringify({
          code: 'cursor_expired',
          message: '游标已过期',
          detail: { reason: 'cursor_expired', generation: 'g-new', min_seq: 120, head_seq: 180 },
        }),
        {
          status: 409,
          headers: { 'Content-Type': 'application/json', 'Retry-After': '3' },
        },
      );
    }
    return new Response(
      JSON.stringify({
        op_id: headers.get(OP_ID_HEADER),
        ok: true,
        generation: 'gen-ops',
        seq: 100,
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  };
  t.after(() => {
    globalThis.fetch = originalFetch;
  });

  const store = seedStore();
  const client = createHubClient();

  // 非法写命令在外边界即被拦截
  await assert.rejects(
    async () =>
      client.sendOp({
        kind: 'steps_fetch',
        target: {},
        payload: {},
      }),
    (err) => err instanceof HubRequestError && err.code === 'unsupported_op',
  );

  // 正常写命令（store.seq 已为 100，ack seq=100 当场收口）
  const res = await executeOptimisticOp(
    store,
    client,
    {
      kind: 'topic_custody',
      target: { topic_id: 't_7' },
      payload: { custody: 'lead' },
    },
    { opId: 'op-custody-1' },
  );
  assert.equal(res.ok, true);
  assert.equal(captured[0].headers.get(CSRF_HEADER), CSRF_VALUE);
  assert.equal(captured[0].headers.get(OP_ID_HEADER), 'op-custody-1');
  assert.equal(store.getInflightOps().length, 0);

  // 错误返回带嵌套 detail 与 Retry-After，且自动回滚 overlay
  mode = 'conflict';
  await assert.rejects(
    () =>
      executeOptimisticOp(store, client, {
        kind: 'topic_rename',
        target: { topic_id: 't_7' },
        payload: { title: '会被回滚的标题' },
      }),
    (err) => {
      assert.ok(err instanceof HubRequestError);
      assert.equal(err.status, 409);
      assert.equal(err.code, 'cursor_expired');
      assert.deepEqual(err.detail, {
        reason: 'cursor_expired',
        generation: 'g-new',
        min_seq: 120,
        head_seq: 180,
      });
      assert.equal(err.retryAfterMs, 3000);
      return true;
    },
  );
  assert.equal(store.getEntity('topic', 't_7')?.title, '原始标题');
});

test('hubClient 拒绝 200 非 JSON 与损坏 JSON，兼容大小写 JSON/嵌套 detail/trimmed 与空白 Retry-After', async (t) => {
  const originalFetch = globalThis.fetch;
  let nextResponse = null;

  globalThis.fetch = async () => nextResponse;
  t.after(() => {
    globalThis.fetch = originalFetch;
  });

  const client = createHubClient();

  // 1) 200 OK 返回 HTML 拦截页必须显式抛 HubRequestError
  nextResponse = new Response('<!doctype html><html><body>SPA fallback</body></html>', {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
  await assert.rejects(
    () => client.getTopicByNumber(1024),
    (err) => err instanceof HubRequestError && err.code === 'hub_unavailable',
  );

  // 2) 200 OK 返回损坏 JSON 必须抛 HubRequestError
  nextResponse = new Response('{"id": "t_1"', {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
  });
  await assert.rejects(
    () => client.getBootstrap(),
    (err) => err instanceof HubRequestError && err.code === 'hub_unavailable',
  );

  // 3) 大小写混合 application/problem+json 与嵌套 detail / trimmed / retry_after_ms / op_id
  nextResponse = new Response(
    JSON.stringify({
      detail: {
        code: 'cursor_expired',
        message: '游标已被裁剪',
        detail: {
          reason: 'trimmed',
          generation: 'gen-9',
          min_seq: 40,
          head_seq: 80,
          retry_after_ms: 2500,
          op_id: 'op-trim-1',
        },
      },
    }),
    {
      status: 409,
      headers: {
        'Content-Type': 'APPLICATION/PROBLEM+JSON; charset=utf-8',
        'Retry-After': '   ',
      },
    },
  );
  await assert.rejects(
    () => client.getBootstrap(),
    (err) => {
      assert.ok(err instanceof HubRequestError);
      assert.equal(err.code, 'cursor_expired');
      assert.equal(err.detail?.reason, 'cursor_expired');
      assert.equal(err.detail?.generation, 'gen-9');
      assert.equal(err.retryAfterMs, 2500);
      assert.equal(err.opId, 'op-trim-1');
      return true;
    },
  );

  // 4) 网关 502 HTML 页（含极短标签）不得原样塞入错误文案，且空白 Retry-After 不得误算为 0
  nextResponse = new Response('<p>502</p>', {
    status: 502,
    statusText: 'Bad Gateway',
    headers: { 'Content-Type': 'text/html', 'Retry-After': '   ' },
  });
  await assert.rejects(
    () => client.getBootstrap(),
    (err) => {
      assert.ok(err instanceof HubRequestError);
      assert.doesNotMatch(err.message, /<p>/i);
      assert.equal(err.retryAfterMs, undefined);
      return true;
    },
  );

  // 4b) 非 JSON Accept 下直接返回文本响应
  nextResponse = new Response('plain-ok', {
    status: 200,
    headers: { 'Content-Type': 'text/plain' },
  });
  const plainText = await client.request('/api/v1/health', { headers: { Accept: 'text/plain' } });
  assert.equal(plainText, 'plain-ok');

  // 5) 非法写命令应返回异步 rejected Promise，可被 .catch() 接住而非同步 throw
  let caughtAsync = false;
  await client
    .sendOp({ kind: 'not_a_real_op', target: {}, payload: {} })
    .catch((err) => {
      caughtAsync = err instanceof HubRequestError && err.code === 'unsupported_op';
    });
  assert.equal(caughtAsync, true);
});

test('optimisticOps 跨 generation 代际收口与防提前闪回，以及无 delta 写命令兜底收口', () => {
  const store = seedStore();
  let inflightHits = 0;
  let entityHits = 0;
  store.subscribeKey('inflight', () => {
    inflightHits += 1;
  });
  store.subscribeEntity('topic', 't_7', () => {
    entityHits += 1;
  });

  // 场景 A：gen-ops(seq=100) 下 ack(gen-ops, seq=505)，随后切代 bootstrap(gen-2, head_seq=10)
  const op1 = store.enqueueOp({
    kind: 'topic_rename',
    target: { topic_id: 't_7' },
    payload: { title: '旧代乐观标题' },
  });
  store.acknowledgeOp(op1.opId, { op_id: op1.opId, ok: true, generation: 'gen-ops', seq: 505 });
  assert.equal(store.getEntity('topic', 't_7')?.title, '旧代乐观标题');

  inflightHits = 0;
  entityHits = 0;
  store.applyBootstrap({
    generation: 'gen-2',
    head_seq: 10,
    desk_topics: [
      {
        ...store.getRawEntity('topic', 't_7'),
        title: '重建后服务端标题',
        rev: 1,
      },
    ],
  });
  assert.equal(store.getInflightOps().length, 0, '切代 bootstrap 必须清理旧代 acked 叠加层');
  assert.equal(store.getEntity('topic', 't_7')?.title, '重建后服务端标题');
  assert.ok(inflightHits >= 1);
  assert.ok(entityHits >= 1);

  // 场景 B：当前停在 gen-2(seq=500)，收到 gen-3(seq=10) ack 时不得因 500>=10 提前撤除，且超时兜底不误杀跨代 acked
  store.applyBootstrap({
    generation: 'gen-2',
    head_seq: 500,
    desk_topics: [store.getRawEntity('topic', 't_7')],
  });
  const op2 = store.enqueueOp({
    kind: 'topic_rename',
    target: { topic_id: 't_7' },
    payload: { title: '新代未到前保留' },
  });
  store.acknowledgeOp(op2.opId, { op_id: op2.opId, ok: true, generation: 'gen-3', seq: 10 });
  assert.equal(store.getInflightOps().length, 1);
  assert.equal(store.getEntity('topic', 't_7')?.title, '新代未到前保留');
  assert.equal(store.settleExpiredOps(1000, Date.now() + 2000), 0, '跨代 acked 不得被超时兜底误杀');
  assert.equal(store.getInflightOps().length, 1);

  // 场景 C：同代不发 delta 的 acked 操作可通过超时兜底收口
  const op3 = store.enqueueOp({
    kind: 'say',
    target: { topic_id: 't_7' },
    payload: { text: '无增量回执' },
  });
  store.acknowledgeOp(op3.opId, { op_id: op3.opId, ok: true, generation: 'gen-2', seq: 505 });
  const settled = store.settleExpiredOps(1000, Date.now() + 2000);
  assert.equal(settled, 1);
  assert.equal(store.getOp(op3.opId), undefined);
  assert.equal(store.getOp(op2.opId)?.status, 'acked');
});

test('ackFallbackMs 定时器仅在 live 态生效、非 live 不误杀，且 fail 保护 acked / enqueue 拒绝跨目标复用 opId', async (t) => {
  const store = new EntityStore('light', { ackFallbackMs: 40 });
  t.after(() => store.dispose());
  store.applyBootstrap({
    generation: 'gen-live',
    head_seq: 10,
    desk_topics: [
      {
        id: 't_7',
        number: 7,
        title: '初始标题',
        tone: 'idle',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: 100,
        rev: 1,
      },
      {
        id: 't_8',
        number: 8,
        title: '另一话题',
        tone: 'idle',
        project_id: null,
        custody: 'owner',
        pinned_at: null,
        unread: false,
        dismissed: false,
        updated_at: 100,
        rev: 1,
      },
    ],
  });

  // 1) 非 live（resyncing）态下超过 ackFallbackMs 不得误杀 acked 叠加层
  store.setConnState('resyncing');
  const op = store.enqueueOp(
    { kind: 'topic_rename', target: { topic_id: 't_7' }, payload: { title: '重同步期保留' } },
    { opId: 'op-acked-guard' },
  );
  store.acknowledgeOp(op.opId, { op_id: op.opId, ok: true, generation: 'gen-live', seq: 25 });
  await new Promise((resolve) => setTimeout(resolve, 75));
  assert.equal(store.getOp(op.opId)?.status, 'acked');
  assert.equal(store.getEntity('topic', 't_7')?.title, '重同步期保留');

  // 2) failOp 不得覆写已 acked 状态；同 opId 换目标实体必须抛错
  store.failOp(op.opId, { code: 'hub_unavailable', message: '迟到失败' });
  assert.equal(store.getOp(op.opId)?.status, 'acked');
  assert.equal(store.getEntity('topic', 't_7')?.title, '重同步期保留');

  assert.throws(
    () =>
      store.enqueueOp(
        { kind: 'topic_rename', target: { topic_id: 't_8' }, payload: { title: '换目标' } },
        { opId: 'op-acked-guard' },
      ),
    /不能跨目标复用/,
  );

  // 3) 恢复 live 态后，定时器按到期阈值自动收口同代 acked 操作
  store.setConnState('live');
  await new Promise((resolve) => setTimeout(resolve, 65));
  assert.equal(store.getOp(op.opId), undefined);
});

test('31 类无 patch 写命令在 reconcileSeq 自动收口时必须通知 inflight 订阅者', () => {
  const store = seedStore();
  let inflightHits = 0;
  store.subscribeKey('inflight', () => {
    inflightHits += 1;
  });

  const op = store.enqueueOp({
    kind: 'say',
    target: { topic_id: 't_7' },
    payload: { text: '你好' },
  });
  assert.equal(op.patch, undefined);
  store.acknowledgeOp(op.opId, { op_id: op.opId, ok: true, generation: 'gen-ops', seq: 105 });

  inflightHits = 0;
  store.applyDelta({
    t: 'delta',
    generation: 'gen-ops',
    seq: 105,
    entity: 'topic',
    id: 't_7',
    op: 'upsert',
    rev: 5,
    patch: { unread: false },
  });
  store.flush();

  assert.equal(store.getInflightOps().length, 0);
  assert.ok(inflightHits >= 1, '无 patch 写命令收口必须唤醒 inflight 订阅者');
});

test('fail 保留 patch 支持 markOpRetrying/retryOptimisticOp，重复 opId 去重且校验 res.ok === false', async () => {
  const store = seedStore();
  const op1 = store.enqueueOp(
    {
      kind: 'topic_rename',
      target: { topic_id: 't_7' },
      payload: { title: '第一次改名' },
    },
    { opId: 'op-retry-1' },
  );
  const op2 = store.enqueueOp(
    {
      kind: 'topic_rename',
      target: { topic_id: 't_7' },
      payload: { title: '第二次改名' },
    },
    { opId: 'op-retry-2' },
  );
  assert.equal(store.getEntity('topic', 't_7')?.title, '第二次改名');

  // op1 失败撤除自身 overlay 但保留 patch；此时 op2 仍生效
  store.failOp(op1.opId, { code: 'hub_unavailable', message: '网络抖动' });
  assert.equal(store.getOp(op1.opId)?.patch?.fields.title, '第一次改名');
  assert.equal(store.getEntity('topic', 't_7')?.title, '第二次改名');

  // 复用原 opId 重试 op1：按原入队顺序重挂，不得反超覆盖 op2
  const dup = store.enqueueOp(
    {
      kind: 'topic_rename',
      target: { topic_id: 't_7' },
      payload: { title: '第一次改名' },
    },
    { opId: 'op-retry-1' },
  );
  assert.equal(dup.attempts, 2);
  assert.equal(store.getEntity('topic', 't_7')?.title, '第二次改名');

  // 移除 op2 后，op1 的乐观标题仍完整生效
  store.dismissOp(op2.opId);
  assert.equal(store.getEntity('topic', 't_7')?.title, '第一次改名');

  // retryOptimisticOp 走 client.sendOp 幂等重发并收口
  const sentIds = [];
  const fakeClient = {
    async sendOp(_req, opId) {
      sentIds.push(opId);
      return { op_id: opId, ok: true, generation: 'gen-ops', seq: 100 };
    },
  };
  await retryOptimisticOp(store, fakeClient, op1.opId);
  assert.deepEqual(sentIds, ['op-retry-1']);
  assert.equal(store.getInflightOps().length, 0);

  // executeOptimisticOp 遇 HTTP 200 ok: false 必须转 failOp 并回滚
  const rejectClient = {
    async sendOp(_req, opId) {
      return { op_id: opId, ok: false, generation: 'gen-ops', seq: 100, result: { message: '已锁定' } };
    },
  };
  await assert.rejects(
    () =>
      executeOptimisticOp(store, rejectClient, {
        kind: 'topic_rename',
        target: { topic_id: 't_7' },
        payload: { title: '不应残留' },
      }),
    (err) => err instanceof HubRequestError && err.message === '已锁定',
  );
  assert.equal(store.getEntity('topic', 't_7')?.title, '原始标题');
  assert.equal(store.getInflightOps()[0]?.status, 'failed');

  // topic_pin 使用 Unix 秒并即时反映到侧栏 pinnedTopicIds
  store.clearOps();
  const pinOp = store.enqueueOp({
    kind: 'topic_pin',
    target: { topic_id: 't_7' },
    payload: { pinned: true },
  });
  const pinnedAt = store.getEntity('topic', 't_7')?.pinned_at;
  assert.ok(typeof pinnedAt === 'number' && pinnedAt > 1_000_000_000 && pinnedAt < 10_000_000_000);
  assert.deepEqual(store.getPinnedTopicIds(), ['t_7']);
  store.failOp(pinOp.opId, { code: 'bad_request', message: '失败回滚' });
  assert.deepEqual(store.getPinnedTopicIds(), []);
});

test('第一步 REST 客户端扩展：getTurn / getTopicTurns(含 checkpoints/questions) / getTurnSteps(after_seq+limit) / op_id 格式校验', async (t) => {
  const originalFetch = globalThis.fetch;
  const requests = [];
  globalThis.fetch = async (url, init) => {
    requests.push({ url: String(url), method: init?.method || 'GET', headers: new Headers(init?.headers) });
    if (String(url).includes('/api/v1/turns/jk_1/steps')) {
      return new Response(
        JSON.stringify({
          items: [{ job_key: 'jk_1', step_seq: 4, kind: 'tool', status: 'done', payload: {} }],
          has_more: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (String(url).includes('/api/v1/turns/jk_1')) {
      return new Response(
        JSON.stringify({
          id: '101',
          job_key: 'jk_1',
          topic_id: 't_1',
          track: 0,
          status: 'done',
          started_at: 100,
          rev: 1,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (String(url).includes('/api/v1/topics/t_1/turns')) {
      return new Response(
        JSON.stringify({
          items: [],
          checkpoints: [{ id: 't_1', topic_id: 't_1', phase: '测试', updated_at: 100, rev: 1 }],
          questions: [],
          has_more: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    return new Response(
      JSON.stringify({ op_id: 'op-ok-1', ok: true, generation: 'g1', seq: 1 }),
      { status: 202, headers: { 'Content-Type': 'application/json' } },
    );
  };
  t.after(() => {
    globalThis.fetch = originalFetch;
  });

  const client = createHubClient();
  const turn = await client.getTurn('jk_1');
  assert.equal(turn.job_key, 'jk_1');

  const bundle = await client.getTopicTurns('t_1', { limit: 50 });
  assert.equal(bundle.checkpoints?.length, 1);

  const steps = await client.getTurnSteps('jk_1', 3, undefined, 200);
  assert.equal(steps.items.length, 1);
  assert.match(requests[2].url, /after_seq=3/);
  assert.match(requests[2].url, /limit=200/);

  // op_id 仅允许 [A-Za-z0-9_.:-]{8,64}
  await assert.rejects(
    () => client.sendOp({ kind: 'say', target: { topic_id: 't_1' }, payload: { text: 'hi' } }, 'bad id!'),
    (err) => err instanceof HubRequestError && err.code === 'bad_request',
  );
  const okRes = await client.sendOp(
    { kind: 'say', target: { topic_id: 't_1' }, payload: { text: 'hi' } },
    'op_valid_1234',
  );
  assert.equal(okRes.ok, true);
});
