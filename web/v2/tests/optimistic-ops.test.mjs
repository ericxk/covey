// optimisticOps 与 hubClient 单测：乐观 overlay、按 seq 自动收口、失败无损回滚、幂等头与嵌套 HubApiError.detail。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CSRF_HEADER, CSRF_VALUE, OP_ID_HEADER } from '@v2/shared';
import { createHubClient, HubRequestError } from '@v2/net';
import { EntityStore, executeOptimisticOp } from '@v2/store';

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
