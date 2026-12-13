// sendOp 发件后怎么收回执：POST 一跳就回了 done 时什么情况下直接收工，什么情况下还得按 op_id 再问一次回执。
// 只把网络请求和几个 React 数据钩子换成假的，sendOp、trackOp、opTrack、pendingOps、conv-store 都跑真代码。跑：npm run test:sendop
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
  // conv-store 用真的，只把它转出去的草稿存取换掉（草稿模块一加载就要 document）
  './composerStore': 'export const getDraft = () => ""; export const setDraft = () => {}; export const useDraft = () => ""; export const flushDrafts = () => {};',
};

registerHooks({
  resolve(specifier, context, next) {
    if (Object.hasOwn(STUBS, specifier)) return { url: `data:text/javascript,${encodeURIComponent(STUBS[specifier])}`, shortCircuit: true };
    return next(specifier, context);
  },
});

// opTrack 的等待用 window.setTimeout；conv-store 在 window 上听用户点按、恢复联网（放行已读重发），这里记下来好手动触发
const winListeners = new Map();
globalThis.window = { setTimeout, clearTimeout, addEventListener: (type, fn) => winListeners.set(type, fn) };
const { resumeOp, sendOp, sendQuiet } = await import('../client/src/cv/sendOp.ts');
const PO = await import('../client/src/data/pendingOps.ts');
const CS = await import('../client/src/lib/conv-store.ts');
const { seenToken } = await import('../client/src/data/topicSeen.ts');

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

/* 回执从几处同时来、先后不定（opCore.nextPhase）：以前各处各写各的阶段，下面三种先后都会错 */

const turnsWith = (row) => ({ topic: { key: 't9', kind: 'topic', state: '在做' }, turns: [], outbox: [row], question: null });
const snapOf = (title) => ({ synced_at: 's', butler_key: null, projects: [], topics: [{ key: 't9', kind: 'topic', title, title_custom: false, state: '空闲', updated_at: 1 }], questions: [] });

test('等回执时发件箱那一行先说了拒收，接着页面走开、回执按超时收场：还是拒收，改名不再叠回去（以前改回等 Covey 确认，最长挂 24 小时）', async () => {
  let left = false;
  net.post = (body) => ({ seq: 1, op_id: body.op_id, state: 'new' });
  net.status = (opId) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: opId, kind: 'topic_rename', state: 'failed', message: '标题太长' }));
    left = true;
    return { op_id: opId, kind: 'topic_rename', state: 'new', message: '', created_at: '' };
  };
  const res = await sendOp({ op_id: 'rn-late', kind: 'topic_rename', topic_key: 't9', payload: { title: '新名字' } }, new QueryClient(), undefined, () => left);
  assert.equal(res.phase, 'timeout');
  assert.equal(PO.pendingOps.get('rn-late').phase, 'failed');
  assert.equal(PO.overlaySnapshot(snapOf('旧名字'), PO.pendingOps.snapshotOps()).topics[0].title, '旧名字', '拒收的改名不再画上去');
  PO.pendingOps.remove('rn-late');
});

test('Covey 已经办好了，这页的 POST 才报错：还是办好，不画成没发出去、也不回 unsent 让你再发一遍', async () => {
  net.post = (body) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: body.op_id, kind: 'topic_pin', state: 'done', message: '' }));
    throw new Error('网络断了一下');
  };
  net.status = () => assert.fail('POST 报错了不该再问');
  const res = await sendOp({ op_id: 'pin-late-error', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  assert.equal(res.phase, 'done');
  assert.equal(PO.pendingOps.get('pin-late-error').phase, 'done');
  PO.pendingOps.remove('pin-late-error');
});

test('POST 的回包比发件箱那一行晚到：办好以后不再退回等回执', async () => {
  net.post = (body) => {
    PO.pendingOps.reconcileTurns('t9', turnsWith({ op_id: body.op_id, kind: 'topic_pin', state: 'done', message: '' }));
    return { seq: 3, op_id: body.op_id, state: 'new' };
  };
  net.status = (opId) => ({ op_id: opId, kind: 'topic_pin', state: 'done', message: '', created_at: '' });
  const phases = [];
  const off = PO.pendingOps.subscribeOp('pin-late-reply', () => phases.push(PO.pendingOps.get('pin-late-reply')?.phase));
  const res = await sendOp({ op_id: 'pin-late-reply', kind: 'topic_pin', topic_key: 't9', payload: { pinned: true } }, new QueryClient());
  off();
  assert.equal(res.phase, 'done');
  assert.ok(phases.includes('done'));
  assert.deepEqual(phases.slice(phases.indexOf('done')).filter((p) => p !== 'done'), [], `办好以后的阶段：${phases.join(' → ')}`);
  PO.pendingOps.remove('pin-late-reply');
});

/* 已读请求一直失败时不能密集重发（以前失败就清掉去重记录，蓝点一回来页面马上再发，一秒十几次） */

const unreadTopic = (key, kind, round) => ({
  key, kind, title: key, title_custom: false, state: '空闲', unseen: true, tone: 'result', round, updated_at: round * 100, latest_job_id: `${key}-${round}`,
});
const snapWith = (t) => ({ synced_at: 's', butler_key: null, projects: [], topics: [t], questions: [] });
const nextTick = () => new Promise((r) => setImmediate(r));
const http503 = () => Object.assign(new Error('Request failed with status code 503'), { response: { status: 503 } });

// 照 Conversation.tsx（话题）和 ProjectPage.tsx（专项负责人）的写法：页面在前台、这一格有焦点、蓝点还在，就问 markSeenSent 再发
const seenPage = (qc, key, sigOf) => () => {
  const shown = PO.overlaySnapshot(qc.getQueryData(['snapshot']), PO.pendingOps.snapshotOps()).topics[0];
  if (!shown.unseen) return;
  if (!CS.markSeenSent(key, sigOf(shown))) return;
  sendQuiet(qc, { op_id: `${key}-${net.posts.length + 1}`, kind: 'seen', topic_key: key, payload: {} });
};

// 假时钟跨用例只往前走：放行记的是时间，倒回去会把上一个用例的放行算进来
let clock = 5_000_000;
for (const c of [
  { kind: 'topic', key: 'seen-storm-topic', sigOf: (t) => seenToken(t) },
  { kind: 'lead', key: 'seen-storm-lead', sigOf: (t) => `${seenToken(t)}:t42:${t.updated_at}` },
]) {
  test(`${c.kind}：同一版结果的已读请求一直 503，自动重发次数有界；恢复联网放行一次，换了新一版结果照常上报`, async () => {
    const realNow = Date.now;
    Date.now = () => clock;
    try {
      const qc = new QueryClient();
      qc.setQueryData(['snapshot'], snapWith(unreadTopic(c.key, c.kind, 3)));
      const page = seenPage(qc, c.key, c.sigOf);
      net.post = () => { throw http503(); };
      // 页面每 100 毫秒重画一次、连续 3 分钟（比真实的重画还密）
      for (let i = 0; i < 1800; i += 1) {
        page();
        await nextTick();
        clock += 100;
      }
      const capped = net.posts.length;
      assert.equal(capped, CS.SEEN_MAX_FAILS, `3 分钟里只发了 ${capped} 次`);
      assert.equal(PO.overlaySnapshot(qc.getQueryData(['snapshot']), PO.pendingOps.snapshotOps()).topics[0].unseen, true, '没发成蓝点照样回来');
      assert.ok(net.posts.every((p) => p.body.kind === 'seen' && p.body.topic_key === c.key));

      // 恢复联网放行一次：还是 503 就又停住
      winListeners.get('online')();
      clock += 1;
      for (let i = 0; i < 50; i += 1) {
        page();
        await nextTick();
        clock += 100;
      }
      assert.equal(net.posts.length, capped + 1, '恢复联网只放行一次');

      // 新一版结果到了，网页服务也好了：照常上报一次，回执办好后不再发
      net.post = (body) => ({ seq: 9, op_id: body.op_id, state: 'new' });
      net.status = (opId) => ({ op_id: opId, kind: 'seen', state: 'done', message: '', created_at: '' });
      qc.setQueryData(['snapshot'], snapWith(unreadTopic(c.key, c.kind, 4)));
      for (let i = 0; i < 20; i += 1) {
        page();
        await nextTick();
        clock += 100;
      }
      assert.equal(net.posts.length, capped + 2, '新一版结果只上报一次');
      const last = net.posts.at(-1).body.op_id;
      // 安静地问回执，第一次要隔 1.5 秒（opTrack.quietGap）：等它办好再收尾，免得跟踪器在用例之后还在问
      for (let i = 0; i < 100 && PO.pendingOps.get(last)?.phase !== 'done'; i += 1) await new Promise((r) => setTimeout(r, 50));
      assert.equal(PO.pendingOps.get(last)?.phase, 'done');
      for (let i = 0; i < 20; i += 1) {
        page();
        await nextTick();
        clock += 100;
      }
      assert.equal(net.posts.length, capped + 2, '办好以后同一版不再发');
    } finally {
      Date.now = realNow;
      for (const op of PO.pendingOps.topicOps(c.key)) PO.pendingOps.remove(op.opId);
    }
  });
}

/* 页面自己记着的单（战报发飞书）刷新、重新进页面后接着等：按原 op_id 问回执，不再 POST */

const dmReq = (opId) => ({ op_id: opId, kind: 'usage_report_dm', payload: { files: [{ id: 'f'.repeat(32), name: 'covey-日报.png', mime: 'image/png', size: 1200 }] } });

test('resumeOp：刷新后接着等原来那单，按原 op_id 问到办好为止，不新发', async () => {
  let asked = 0;
  net.post = () => assert.fail('接着等不该再 POST');
  net.status = (opId) => ({ op_id: opId, kind: 'usage_report_dm', state: (asked += 1) < 3 ? 'new' : 'done', message: '已发到你和机器人的飞书私聊', created_at: '' });
  const res = await resumeOp(new QueryClient(), dmReq('dm-sent-before-refresh'), Date.now() - 5_000);
  assert.equal(res.phase, 'done');
  assert.equal(res.message, '已发到你和机器人的飞书私聊');
  assert.equal(net.posts.length, 0);
  assert.ok(net.gets.length >= 3);
  assert.ok(net.gets.every((g) => g.opId === 'dm-sent-before-refresh'), '问的都是原来那单');
  PO.pendingOps.remove('dm-sent-before-refresh');
});

test('resumeOp：原来那单查无此单（刷新时 POST 还没到）是没送到，可以重发；Covey 拒收照原话；等满了按超时', async () => {
  net.post = () => assert.fail('不该再 POST');
  net.status = () => { throw Object.assign(new Error('Request failed with status code 404'), { response: { status: 404 } }); };
  const lost = await resumeOp(new QueryClient(), dmReq('dm-never-arrived'), Date.now() - 12_000);
  assert.equal(lost.phase, 'unsent');
  assert.equal(lost.status, 404);

  // 别的标签页刚记下、POST 还在路上：先查无此单也不算没送到，接着等，POST 落地后照常等到办好
  let asked = 0;
  net.status = (opId) => {
    asked += 1;
    if (asked === 1) throw Object.assign(new Error('Request failed with status code 404'), { response: { status: 404 } });
    return { op_id: opId, kind: 'usage_report_dm', state: 'done', message: '', created_at: '' };
  };
  const justSent = await resumeOp(new QueryClient(), dmReq('dm-just-sent'), Date.now() - 300);
  assert.equal(justSent.phase, 'done');
  PO.pendingOps.remove('dm-just-sent');

  net.status = (opId) => ({ op_id: opId, kind: 'usage_report_dm', state: 'failed', message: '飞书私聊发不出去', created_at: '' });
  const refused = await resumeOp(new QueryClient(), dmReq('dm-refused'), Date.now() - 2_000);
  assert.deepEqual([refused.phase, refused.message], ['failed', '飞书私聊发不出去']);

  net.gets.length = 0;
  net.status = (opId) => ({ op_id: opId, kind: 'usage_report_dm', state: 'new', message: '', created_at: '' });
  const late = await resumeOp(new QueryClient(), dmReq('dm-long-ago'), Date.now() - 61_000);
  assert.equal(late.phase, 'timeout', '发出超过 1 分钟还没回执：说等确认，不再挂着等');
  assert.equal(net.gets.length, 1, '只查一次');
  assert.equal(net.posts.length, 0);
});
