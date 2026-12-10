// sendOp 发件后怎么收回执：POST 一跳就回了 done 时什么情况下直接收工，什么情况下还得按 op_id 再问一次回执。
// 只把网络请求和几个 React 数据钩子换成假的，sendOp、trackOp、opTrack、pendingOps 都跑真代码。跑：npm run test:sendop
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import { registerHooks } from 'node:module';
import { QueryClient } from '@tanstack/query-core';

const net = { posts: [], gets: [], post: null, status: null };
globalThis.__sendOpTestNet = net;

const STUBS = {
  '@client/src/api/workbench': [
    'const n = () => globalThis.__sendOpTestNet;',
    'export const postOutbox = async (body, waitSec) => { n().posts.push({ body, waitSec }); return n().post(body); };',
    'export const fetchOutboxStatus = async (opId, waitSec) => { n().gets.push({ opId, waitSec }); return n().status(opId); };',
  ].join('\n'),
  '@client/src/hooks/use-workbench': [
    "export const MEMORY_KEY = ['memory'], QUOTA_KEY = ['quota'], ROOM_KEY = ['room'], SCHEDULES_KEY = ['schedules'];",
    "export const SETTINGS_KEY = ['settings'], SNAPSHOT_KEY = ['snapshot'], TIDY_KEY = ['tidy'], UPGRADE_KEY = ['upgrade'];",
    "export const projectKey = (k) => ['project', k]; export const turnsKey = (k) => ['turns', k];",
  ].join('\n'),
  '@client/src/hooks/use-plugins': "export const PLUGINS_INDEX_KEY = ['plugins']; export const pluginDetailKey = (id) => ['plugin', id];",
  '@client/src/lib/conv-store': [
    'export const clearSeenSent = () => {}; export const flushDrafts = () => {}; export const getDraft = () => "";',
    'export const markSeenSent = () => {}; export const setDraft = () => {};',
  ].join('\n'),
};

registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    return next(specifier, context);
  },
});

// opTrack 的等待用 window.setTimeout
globalThis.window = { setTimeout, clearTimeout };
const { sendOp } = await import('../client/src/cv/sendOp.ts');

afterEach(() => {
  net.posts.length = 0;
  net.gets.length = 0;
  net.post = null;
  net.status = null;
});

const ARTIFACT = { key: 'ab'.repeat(12), name: 'report.md', ext: '.md', size: 12, kind: 'text', text: '# 结论\n', encoding: 'utf-8', truncated: false };
const STEPS = { steps: [{ seq: 1, text: '读代码' }], total: 1 };

const NEEDS_DATA = [
  { kind: 'artifact_fetch', payload: { job_id: '7', key: ARTIFACT.key }, data: ARTIFACT },
  { kind: 'steps_fetch', payload: { job_id: '7' }, data: STEPS },
  { kind: 'note_op', payload: { action: 'fetch' }, data: { meta: null } },
  { kind: 'share_doc', payload: { job_id: '7' }, data: { url: 'https://example.feishu.cn/docx/Share1' } },
];

for (const c of NEEDS_DATA) {
  test(`${c.kind}：POST 复用到已回执的旧单却没带 data（旧服务端）时，按旧 op_id 再问一次回执把数据取回来`, async () => {
    net.post = () => ({ seq: 5185, op_id: 'old-op', state: 'done' });
    net.status = (opId) => ({ op_id: opId, kind: c.kind, state: 'done', message: '', created_at: '', data: c.data });
    const res = await sendOp({ op_id: `new-op-${c.kind}`, kind: c.kind, topic_key: 't9', payload: c.payload }, new QueryClient());
    assert.equal(res.phase, 'done');
    assert.deepEqual(res.data, c.data, '拿到的是旧单的结果数据');
    assert.deepEqual(net.gets.map((g) => g.opId), ['old-op'], '问的是复用到的旧单，只问一次');
  });
}

test('POST 复用直接带回 data（新服务端）时一跳收工，不再多问一次回执', async () => {
  net.post = () => ({ seq: 5185, op_id: 'old-op', state: 'done', message: '', data: ARTIFACT });
  net.status = () => assert.fail('带了 data 不该再问');
  const res = await sendOp({ op_id: 'new-op', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key: ARTIFACT.key } }, new QueryClient());
  assert.equal(res.phase, 'done');
  assert.deepEqual(res.data, ARTIFACT);
  assert.equal(net.gets.length, 0);
});

test('不靠结果数据的操作 POST 回了 done 照旧直接收工；failed 也不再追问', async () => {
  net.status = () => assert.fail('不该再问');
  net.post = (body) => ({ seq: 1, op_id: body.op_id, state: 'done' });
  const pin = await sendOp({ op_id: 'pin-op', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  assert.equal(pin.phase, 'done');
  net.post = (body) => ({ seq: 2, op_id: body.op_id, state: 'failed', message: '文件不在了' });
  const gone = await sendOp({ op_id: 'af-failed', kind: 'artifact_fetch', topic_key: 't9', payload: { job_id: '7', key: ARTIFACT.key } }, new QueryClient());
  assert.equal(gone.phase, 'failed');
  assert.equal(gone.message, '文件不在了');
  assert.equal(net.gets.length, 0);
});
