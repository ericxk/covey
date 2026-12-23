// Covey 2.0 回归单测：已办完回执自动收起与上限、关闭按钮定位锚点门禁、网络报错中文归一化与重试清理同内容失败条。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  ABORT_ERROR_ZH,
  createHubClient,
  formatHubErrorMessage,
  HubRequestError,
  NETWORK_ERROR_ZH,
  TIMEOUT_ERROR_ZH,
} from '@v2/net';
import { EntityStore } from '@v2/store';
import {
  DONE_PAGE_OP_VISIBLE_SEC,
  MAX_VISIBLE_DONE_PAGE_OPS,
  selectVisiblePageOps,
} from '../src/features/runtime/onlineDetail.ts';
import { WorkspaceEngine } from '../src/features/runtime/mockWorkspace.ts';

const V2_SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../src');

function makePageOp(id, n, state, refAt, message = '已开下一轮') {
  return {
    id,
    op_id: id,
    n,
    kind: 'say',
    topic_id: 't_1',
    payload: { text: `msg-${n}` },
    state,
    message,
    created_at: refAt - 1,
    updated_at: refAt,
    finished_at: state === 'done' ? refAt : null,
    rev: 2,
  };
}

test('selectVisiblePageOps：带提示语的已办完回执按 8 秒过期并限同屏最多 2 条，失败/活跃条永不被吞', () => {
  const now = 2_000_000;
  const ops = [
    makePageOp('done_expired', 1, 'done', now - DONE_PAGE_OP_VISIBLE_SEC, '已开下一轮'),
    makePageOp('done_old_fresh', 2, 'done', now - 5, '已请 #2 停下'),
    makePageOp('failed_keep', 3, 'failed', now - 300, '状态冲突'),
    makePageOp('done_mid_fresh', 4, 'done', now - 3, '已开下一轮'),
    makePageOp('expired_keep', 5, 'expired', now - 900, '已超时作废'),
    makePageOp('uncertain_keep', 6, 'uncertain', now - 600, '结果不确定'),
    makePageOp('running_keep', 7, 'running', now - 10, '在办'),
    makePageOp('done_newest', 8, 'done', now - 1, '已开下一轮'),
  ];

  const sel = selectVisiblePageOps(ops, new Set(), now);
  assert.equal(DONE_PAGE_OP_VISIBLE_SEC, 8);
  assert.equal(MAX_VISIBLE_DONE_PAGE_OPS, 2);
  assert.deepEqual(
    sel.items.map((o) => o.id),
    ['failed_keep', 'done_mid_fresh', 'expired_keep', 'uncertain_keep', 'running_keep', 'done_newest'],
  );
  assert.equal(sel.collapsedDoneCount, 1, '3 条未过期 done 中保留最新 2 条，其余 1 条记为收起');
  assert.equal(
    sel.nextExpiryAtSec,
    now - 5 + DONE_PAGE_OP_VISIBLE_SEC,
    'nextExpiryAtSec 须覆盖被折叠的更早过期 done 条目，保证收起计数准时更新',
  );
  // maxDoneVisible=0 时仍须返回最早过期的 freshDone 时刻
  const zeroCap = selectVisiblePageOps(ops, new Set(), now, { maxDoneVisible: 0 });
  assert.equal(zeroCap.collapsedDoneCount, 3);
  assert.equal(zeroCap.nextExpiryAtSec, now - 5 + DONE_PAGE_OP_VISIBLE_SEC);

  // 推进时间到全部 done 过期：非 done 4 条完整保留，done 清零，无定时器需求
  const later = selectVisiblePageOps(ops, new Set(), now + DONE_PAGE_OP_VISIBLE_SEC);
  assert.deepEqual(
    later.items.map((o) => o.id),
    ['failed_keep', 'expired_keep', 'uncertain_keep', 'running_keep'],
  );
  assert.equal(later.collapsedDoneCount, 0);
  assert.equal(later.nextExpiryAtSec, null);

  // 手动关闭其中一条后从结果移除
  const dismissed = selectVisiblePageOps(ops, new Set(['failed_keep', 'done_newest']), now);
  assert.equal(dismissed.items.some((o) => o.id === 'failed_keep'), false);
  assert.equal(dismissed.items.some((o) => o.id === 'done_old_fresh'), true, '关掉最新一条后次新未过期 done 可补位');
});

test('formatHubErrorMessage 与 createHubClient：浏览器原生英文网络/超时/中止错误统一转为直白中文', async () => {
  for (const raw of [
    new TypeError('Failed to fetch'),
    new TypeError('Load failed'),
    new TypeError('NetworkError when attempting to fetch resource.'),
    new TypeError('fetch failed'),
    'Failed to fetch',
    'ECONNREFUSED',
  ]) {
    const out = formatHubErrorMessage(raw);
    assert.equal(out, NETWORK_ERROR_ZH);
    assert.doesNotMatch(out, /Failed to fetch|Load failed|NetworkError/i);
  }

  const timeoutErr = new Error('The operation timed out.');
  timeoutErr.name = 'TimeoutError';
  assert.equal(formatHubErrorMessage(timeoutErr), TIMEOUT_ERROR_ZH);

  const abortErr = new Error('The user aborted a request.');
  abortErr.name = 'AbortError';
  assert.equal(formatHubErrorMessage(abortErr), ABORT_ERROR_ZH);

  // 已有业务中文报错原样保留
  const bizErr = new HubRequestError(400, { code: 'bad_request', message: '话题已归档，无法继续发话' });
  assert.equal(formatHubErrorMessage(bizErr), '话题已归档，无法继续发话');

  // createHubClient 在 fetch 断网抛 Failed to fetch 时转为可重试 HubRequestError(0, hub_unavailable, 中文)
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => {
    throw new TypeError('Failed to fetch');
  };
  try {
    const client = createHubClient({ baseUrl: 'http://localhost:18650' });
    await assert.rejects(
      () =>
        client.sendOp(
          { kind: 'say', target: { topic_id: 't_1' }, payload: { text: '你好' } },
          'op_net_test_01',
        ),
      (err) =>
        err instanceof HubRequestError &&
        err.status === 0 &&
        err.code === 'hub_unavailable' &&
        err.message === NETWORK_ERROR_ZH &&
        !/Failed to fetch/i.test(err.message),
    );

    // 响应头已返回但读取响应体（res.text()）中途断流时同样包装为可重试中文 HubRequestError(0)
    globalThis.fetch = async () =>
      ({
        ok: true,
        status: 200,
        statusText: 'OK',
        headers: new Headers({ 'content-type': 'application/json' }),
        async text() {
          throw new TypeError('Failed to fetch');
        },
      });
    await assert.rejects(
      () =>
        client.sendOp(
          { kind: 'say', target: { topic_id: 't_1' }, payload: { text: '你好' } },
          'op_net_test_02',
        ),
      (err) =>
        err instanceof HubRequestError &&
        err.status === 0 &&
        err.code === 'hub_unavailable' &&
        err.message === NETWORK_ERROR_ZH,
    );

    // 调用方主动 AbortController.abort() 时原样重抛取消异常，不误包装成 HubRequestError
    const ctrl = new AbortController();
    globalThis.fetch = async () => {
      ctrl.abort();
      const abortErr = new Error('The user aborted a request.');
      abortErr.name = 'AbortError';
      throw abortErr;
    };
    await assert.rejects(
      () => client.getTopic('t_1', ctrl.signal),
      (err) => !(err instanceof HubRequestError) && err instanceof Error && err.name === 'AbortError',
    );
  } finally {
    globalThis.fetch = origFetch;
  }
});

test('WorkspaceEngine：断网失败写入 store 的 error.message 为直白中文，重发同正文成功后清理旧失败条', async () => {
  const store = new EntityStore('light');
  store.applyBootstrap({ bot_id: 'b1', generation: 'g1', head_seq: 1, min_seq: 1, desk_topics: [] });

  let mode = 'net';
  const engine = new WorkspaceEngine(store, {
    async sendOp(req, opId) {
      if (mode === 'net') throw new TypeError('Failed to fetch');
      return { op_id: opId, ok: true, generation: 'g1', seq: 2, result: {} };
    },
  });

  await assert.rejects(() => engine.sendMessage('t_1', '测试消息'), /Failed to fetch/);
  const failed = store.getInflightOps().filter((o) => o.status === 'failed');
  assert.equal(failed.length, 1);
  assert.equal(failed[0].error?.message, NETWORK_ERROR_ZH);
  assert.doesNotMatch(failed[0].error?.message ?? '', /Failed to fetch/i);

  mode = 'ok';
  await engine.sendMessage('t_1', '测试消息');
  assert.equal(store.getInflightOps().filter((o) => o.status === 'failed').length, 0);

  engine.dispose();
  store.dispose();
});

test('结构防回退门禁：Button、SharedBars 关闭按钮与 AppShell 容器均带 relative，SharedBars 不再按 message 豁免 done 回执', () => {
  const buttonSrc = fs.readFileSync(path.join(V2_SRC, 'ui/button.tsx'), 'utf8');
  const sharedBarsSrc = fs.readFileSync(path.join(V2_SRC, 'features/runtime/SharedBars.tsx'), 'utf8');
  const shellSrc = fs.readFileSync(path.join(V2_SRC, 'shell/AppShell.tsx'), 'utf8');

  assert.match(buttonSrc, /buttonVariants[\s\S]*?'[^']*\brelative\b[^']*'/u);
  assert.match(buttonSrc, /iconButtonVariants[\s\S]*?'[^']*\brelative\b[^']*'/u);
  assert.doesNotMatch(sharedBarsSrc, /Boolean\(op\.message\?\.trim\(\)\)/u);
  assert.match(sharedBarsSrc, /selectVisiblePageOps\(/u);
  assert.match(shellSrc, /data-v2-root="true"\s+className="[^"]*\brelative\b[^"]*\boverflow-hidden\b/u);
  assert.match(shellSrc, /<main\s+className="[^"]*\brelative\b[^"]*\boverflow-y-auto\b/u);
});
