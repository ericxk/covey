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

// opTrack 的等待用 window.setTimeout；conv-store 在 window、document 上听断网恢复、前进后退、切回前台（放行已读重发），
// 这里记下来好手动触发；history.state 是 React Router 每次切页换的那条记录。document 上另给 sonner 插样式要用的几样
const winListeners = new Map();
const docListeners = new Map();
globalThis.window = { setTimeout, clearTimeout, history: { state: { key: 'nav-0', idx: 0 } }, addEventListener: (type, fn) => winListeners.set(type, fn) };
globalThis.document = {
  visibilityState: 'visible',
  head: { appendChild() {} },
  createElement: () => ({ appendChild() {}, setAttribute() {} }),
  createTextNode: () => ({}),
  addEventListener: (type, fn) => docListeners.set(type, fn),
};
const { AWAITING_RECHECK_MS, SYNC_RECHECK_COOLDOWN_MS, hasRecheckableOps, recheckAwaitingOps, resumeOp, sendOp, sendQuiet, watchAwaitingOps } = await import('../client/src/cv/sendOp.ts');
const PO = await import('../client/src/data/pendingOps.ts');
const CS = await import('../client/src/lib/conv-store.ts');
const { setSyncedAt } = await import('../client/src/lib/syncMeta.ts');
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
/** 页面每 100 毫秒重画一次，连着 n 次（比真实的重画还密）；every 是每次重画前做的事（打字、快照里别的字段变了） */
const redraw = async (page, n, every = () => {}) => {
  for (let i = 0; i < n; i += 1) {
    every(i);
    page();
    await nextTick();
    clock += 100;
  }
};
const postsFor = (key) => net.posts.filter((p) => p.body.topic_key === key).length;
const toggleNet = () => {
  winListeners.get('offline')();
  winListeners.get('online')();
};
const toggleTab = () => {
  document.visibilityState = 'hidden';
  docListeners.get('visibilitychange')();
  document.visibilityState = 'visible';
  docListeners.get('visibilitychange')();
};

for (const c of [
  { kind: 'topic', key: 'seen-storm-topic', sigOf: (t) => seenToken(t) },
  { kind: 'lead', key: 'seen-storm-lead', sigOf: (t) => `${seenToken(t)}:t42:${t.updated_at}` },
]) {
  test(`${c.kind}：同一版结果的已读请求一直 503，自动重发次数有界；打字、无关字段变化、别的话题都不放行，重新进来、真的断网恢复、切回前台各放行一次，换了新一版结果照常上报`, async () => {
    const realNow = Date.now;
    Date.now = () => clock;
    const other = `${c.key}-other`;
    try {
      const qc = new QueryClient();
      const qcOther = new QueryClient();
      qc.setQueryData(['snapshot'], snapWith(unreadTopic(c.key, c.kind, 3)));
      qcOther.setQueryData(['snapshot'], snapWith(unreadTopic(other, c.kind, 3)));
      const page = seenPage(qc, c.key, c.sigOf);
      const otherPage = seenPage(qcOther, other, c.sigOf);
      net.post = () => { throw http503(); };
      assert.equal(winListeners.has('keydown') || winListeners.has('pointerdown'), false, '不在页面上听按键、点按');
      // 连续 3 分钟：一边打字，一边快照推来同一版结果的新标题（话题对象变了、结果版本没变）
      await redraw(page, 1800, (i) => {
        if (i % 7 === 0) qc.setQueryData(['snapshot'], snapWith({ ...unreadTopic(c.key, c.kind, 3), title: `改了标题 ${i}` }));
      });
      const capped = postsFor(c.key);
      assert.equal(capped, CS.SEEN_MAX_FAILS, `3 分钟里只发了 ${capped} 次`);
      assert.equal(PO.overlaySnapshot(qc.getQueryData(['snapshot']), PO.pendingOps.snapshotOps()).topics[0].unseen, true, '没发成蓝点照样回来');
      assert.ok(net.posts.every((p) => p.body.kind === 'seen'));

      // 别的话题在发、在失败：不影响这一个
      await redraw(otherPage, 50);
      await redraw(page, 50);
      assert.equal(postsFor(c.key), capped, '别的话题的动静不放行这一个');

      // 没断过网的 online、没藏到后台过的 visibilitychange：不是真的恢复，不算
      winListeners.get('online')();
      docListeners.get('visibilitychange')();
      await redraw(page, 50);
      assert.equal(postsFor(c.key), capped);

      // 真的断网又连上：放行一次；网络来回抖 20 次也只算这一次，恢复后还是 503 就又停住
      for (let i = 0; i < 20; i += 1) toggleNet();
      await redraw(page, 100);
      assert.equal(postsFor(c.key), capped + 1, '断网恢复只放行一次');
      // 切到后台再切回来（过了合并的时间）：放行一次
      clock += CS.SEEN_ENV_GAP_MS;
      toggleTab();
      toggleTab();
      await redraw(page, 100);
      assert.equal(postsFor(c.key), capped + 2, '切回前台只放行一次');

      // 重新进来（切了页，history.state 换了一条）：放行一次；停在这一页不动不再放
      window.history.state = { key: `${c.key}-back`, idx: 2 };
      await redraw(page, 100);
      assert.equal(postsFor(c.key), capped + 3, '重新进来放行一次');
      // 后退回到失败时的同一条历史记录：也算重新进来
      winListeners.get('popstate')();
      await redraw(page, 100);
      assert.equal(postsFor(c.key), capped + 4, '前进后退放行一次');

      // 新一版结果到了，网页服务也好了：照常上报一次，回执办好后不再发
      net.post = (body) => ({ seq: 9, op_id: body.op_id, state: 'new' });
      net.status = (opId) => ({ op_id: opId, kind: 'seen', state: 'done', message: '', created_at: '' });
      qc.setQueryData(['snapshot'], snapWith(unreadTopic(c.key, c.kind, 4)));
      await redraw(page, 20);
      assert.equal(postsFor(c.key), capped + 5, '新一版结果只上报一次');
      const last = net.posts.at(-1).body.op_id;
      // 安静地问回执，第一次要隔 1.5 秒（opTrack.quietGap）：等它办好再收尾，免得跟踪器在用例之后还在问
      for (let i = 0; i < 100 && PO.pendingOps.get(last)?.phase !== 'done'; i += 1) await new Promise((r) => setTimeout(r, 50));
      assert.equal(PO.pendingOps.get(last)?.phase, 'done');
      await redraw(page, 20);
      assert.equal(postsFor(c.key), capped + 5, '办好以后同一版不再发');
    } finally {
      Date.now = realNow;
      for (const k of [c.key, other]) for (const op of PO.pendingOps.topicOps(k)) PO.pendingOps.remove(op.opId);
    }
  });
}

test('旧版的已读请求回包晚到（新一版还在路上）：不重新登记旧单、不挤掉新一版；旧单晚到的失败也不算到新一版头上', async () => {
  const key = 'seen-late-reply';
  const qc = new QueryClient();
  qc.setQueryData(['snapshot'], snapWith(unreadTopic(key, 'topic', 3)));
  let replyV1;
  let failV1b;
  net.post = (body) => {
    if (body.op_id === `${key}-v1`) return new Promise((r) => { replyV1 = () => r({ seq: 1, op_id: body.op_id, state: 'new' }); });
    if (body.op_id === `${key}-v1b`) return new Promise((_, j) => { failV1b = () => j(http503()); });
    return new Promise(() => {}); // 新一版的 POST 一直在路上
  };
  net.status = (opId) => ({ op_id: opId, kind: 'seen', state: 'failed', message: '旧版不认', created_at: '' });
  try {
    assert.ok(CS.markSeenSent(key, 'v1'));
    sendQuiet(qc, { op_id: `${key}-v1`, kind: 'seen', topic_key: key, payload: {} });
    assert.ok(CS.markSeenSent(key, 'v2'));
    sendQuiet(qc, { op_id: `${key}-v2`, kind: 'seen', topic_key: key, payload: {} });
    assert.equal(PO.pendingOps.get(`${key}-v1`), undefined, '新一版顶掉了旧的');
    replyV1();
    for (let i = 0; i < 5; i += 1) await nextTick();
    assert.equal(PO.pendingOps.get(`${key}-v1`), undefined, '旧单的回包晚到，不重新登记');
    assert.equal(PO.pendingOps.get(`${key}-v2`)?.phase, 'sending', '新一版还在');
    assert.equal(CS.markSeenSent(key, 'v2'), false, '新一版在路上，同一版不再发');

    // 另一条旧请求（同一话题更早发的）POST 晚到报错：只算它自己的，新一版照旧不重发
    assert.ok(CS.markSeenSent(`${key}-b`, 'v1'));
    sendQuiet(qc, { op_id: `${key}-v1b`, kind: 'seen', topic_key: `${key}-b`, payload: {} });
    assert.ok(CS.markSeenSent(`${key}-b`, 'v2'));
    sendQuiet(qc, { op_id: `${key}-v2b`, kind: 'seen', topic_key: `${key}-b`, payload: {} });
    failV1b();
    for (let i = 0; i < 5; i += 1) await nextTick();
    assert.equal(CS.markSeenSent(`${key}-b`, 'v2'), false, '旧请求的失败不放出新一版的重发');
    assert.equal(net.gets.length, 0, '旧单不再去问回执');
  } finally {
    for (const k of [key, `${key}-b`]) for (const op of PO.pendingOps.topicOps(k)) PO.pendingOps.remove(op.opId);
  }
});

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

const http404 = () => Object.assign(new Error('Request failed with status code 404'), { response: { status: 404 } });

test('resumeOp：一直查无此单时按发出时间算满 10 秒才说没送到（不是只看第一次）；一直连不上等满按超时，只查一次也不新发', async () => {
  net.post = () => assert.fail('不该再 POST');
  net.status = () => { throw http404(); };
  const t0 = Date.now();
  const lost = await resumeOp(new QueryClient(), dmReq('dm-404-edge'), t0 - 9_000);
  assert.equal(lost.phase, 'unsent');
  assert.ok(Date.now() - t0 >= 900, '跨过 10 秒以后才判');
  assert.ok(net.gets.length >= 2 && net.gets.length <= 3, `问了 ${net.gets.length} 次`);

  net.gets.length = 0;
  net.status = () => { throw http503(); };
  const late = await resumeOp(new QueryClient(), dmReq('dm-503-late'), Date.now() - 61_000);
  assert.equal(late.phase, 'timeout');
  assert.equal(net.gets.length, 1);
});

test('战报发飞书的第一次 POST 报 503（网页服务其实收下了）：按原 op_id 查回执等到办好，只 POST 一次；明确 4xx 才算没发出去', async () => {
  const { sendUncertain } = await import('../client/src/cv/usageReportDm.ts');
  const qc = new QueryClient();
  const req = dmReq('dm-post-503');
  net.post = () => { throw http503(); };
  net.status = (opId) => ({ op_id: opId, kind: 'usage_report_dm', state: 'done', message: '已发到你和机器人的飞书私聊', created_at: '' });
  const sentAt = Date.now();
  const first = await sendOp(req, qc);
  assert.equal(first.phase, 'unsent');
  assert.equal(sendUncertain(first), true);
  const final = await resumeOp(qc, req, sentAt);
  assert.equal(final.phase, 'done');
  assert.equal(net.posts.length, 1, '只 POST 了一次');
  assert.ok(net.gets.every((g) => g.opId === 'dm-post-503'));
  // 连接断开（没有状态码）也说不准；参数、权限这类 4xx 是明确没收
  assert.equal(sendUncertain({ phase: 'unsent' }), true);
  assert.equal(sendUncertain({ phase: 'unsent', status: 409 }), true);
  assert.equal(sendUncertain({ phase: 'unsent', status: 400 }), false);
  assert.equal(sendUncertain({ phase: 'unsent', status: 413 }), false);
  assert.equal(sendUncertain({ phase: 'failed', status: 500 }), false);
  PO.pendingOps.remove('dm-post-503');
});

test('托管旧单的回执晚到：查的时候同一目标又改了一档（旧单被换掉），旧单查回来是排队、办好、拒收、查不到，都不重新登记、不顶掉新单', async () => {
  const qc = new QueryClient();
  const op = (opId, mode, age) => ({
    opId, kind: 'topic_autonomy', outboxKind: 'topic_autonomy', topicKey: 't-late', phase: 'waiting', message: '',
    createdAt: Date.now() - age, updatedAt: Date.now() - age, settled: false, restored: true, intent: { type: 'topic_autonomy', mode },
  });
  const state = () => PO.pendingOps.topicOps('t-late').map((o) => [o.opId, o.intent.mode, o.phase]);
  try {
    for (const [i, answer] of [
      () => ({ op_id: 'x', state: 'new' }),
      () => ({ op_id: 'x', state: 'done' }),
      () => ({ op_id: 'x', state: 'failed', message: '模拟旧单拒收' }),
      () => { throw http503(); },
      () => { throw http404(); },
    ].entries()) {
      const oldId = `late-old-${i}`;
      const newId = `late-new-${i}`;
      let answerOld;
      net.status = (opId) => (opId === oldId ? new Promise((r, j) => { answerOld = () => { try { r(answer()); } catch (e) { j(e); } }; }) : new Promise(() => {}));
      // 原单发起 76 秒了（过了锁的截止时间，显示待确认，可以改档）：切回前台去查它
      PO.pendingOps.upsert(op(oldId, 'manual', PO.SCOPE_SAVING_MS + 1_000));
      recheckAwaitingOps(qc);
      for (let k = 0; k < 10; k += 1) await nextTick();
      assert.ok(net.gets.some((g) => g.opId === oldId), '去查原单了');
      // 查的时候改成轻度：新单顶掉原单
      PO.pendingOps.upsert(op(newId, 'light', 0));
      assert.deepEqual(state(), [[newId, 'light', 'waiting']]);
      answerOld();
      for (let k = 0; k < 10; k += 1) await nextTick();
      assert.deepEqual(state(), [[newId, 'light', 'waiting']], `旧单回执（第 ${i + 1} 种）晚到后新单还在、还在保存`);
      assert.equal(PO.scopeOpOf(PO.pendingOps.snapshotOps(), 'topic', 't-late', Date.now()).state, 'saving');
      assert.equal(PO.pendingOps.get(oldId), undefined, '旧单没被重新登记');
      PO.pendingOps.remove(newId);
    }
  } finally {
    for (const o of PO.pendingOps.topicOps('t-late')) PO.pendingOps.remove(o.opId);
    net.status = null;
  }
});

test('漏收广播的旧页：旧单查回来（排队、办好、拒收、503、查无此单）时库里已经记着它被换掉了：先补读库，照库里的收掉旧单、补上新单，不照旧单的回执办', async () => {
  const qc = new QueryClient();
  const op = (opId, mode, age, phase) => ({
    opId, kind: 'topic_autonomy', outboxKind: 'topic_autonomy', topicKey: 't-miss', phase, message: '',
    createdAt: Date.now() - age, updatedAt: Date.now() - age, settled: false, restored: true, intent: { type: 'topic_autonomy', mode },
  });
  const state = () => PO.pendingOps.topicOps('t-miss').map((o) => [o.opId, o.intent.mode, o.phase]);
  const realPull = PO.pendingOps.pullShared;
  try {
    for (const [i, answer] of [
      () => ({ op_id: 'x', state: 'new' }),
      () => ({ op_id: 'x', state: 'done' }),
      () => ({ op_id: 'x', state: 'failed', message: '模拟旧单拒收' }),
      () => { throw http503(); },
      () => { throw http404(); },
    ].entries()) {
      const oldId = `miss-old-${i}`;
      const newId = `miss-new-${i}`;
      // 模拟 IndexedDB 里的共享记录：甲改档以前库里只有旧单；改档以后记着旧单被换掉、新单在等回执（补读本身见 autonomy.test.mjs）
      let replacedInDb = false;
      PO.pendingOps.pullShared = async () => {
        if (!replacedInDb) return;
        PO.pendingOps.remove(oldId);
        if (!PO.pendingOps.get(newId)) PO.pendingOps.upsert(op(newId, 'light', 0, 'waiting'));
      };
      let answerOld;
      net.status = (opId) => (opId === oldId ? new Promise((r, j) => { answerOld = () => { try { r(answer()); } catch (e) { j(e); } }; }) : new Promise(() => {}));
      // 旧单 76 秒前发起、已经待确认：乙切回前台去查它
      PO.pendingOps.upsert(op(oldId, 'manual', PO.SCOPE_SAVING_MS + 1_000, 'awaiting_confirm'));
      recheckAwaitingOps(qc);
      for (let k = 0; k < 10; k += 1) await nextTick();
      assert.ok(net.gets.some((g) => g.opId === oldId), '去查旧单了');
      assert.equal(PO.scopeOpOf(PO.pendingOps.snapshotOps(), 'topic', 't-miss', Date.now()).state, 'unconfirmed');
      // 查的时候甲改成了轻度，乙没收到广播
      replacedInDb = true;
      answerOld();
      for (let k = 0; k < 10; k += 1) await nextTick();
      assert.deepEqual(state(), [[newId, 'light', 'waiting']], `旧单回执（第 ${i + 1} 种）回来后，乙照库里的换成了新单`);
      assert.equal(PO.scopeOpOf(PO.pendingOps.snapshotOps(), 'topic', 't-miss', Date.now()).state, 'saving', '乙锁着，标准档点不了');
      assert.equal(net.gets.filter((g) => g.opId === oldId).length, 1, '旧单不再接着跟');
      PO.pendingOps.remove(newId);
    }
  } finally {
    PO.pendingOps.pullShared = realPull;
    for (const o of PO.pendingOps.topicOps('t-miss')) PO.pendingOps.remove(o.opId);
    net.status = null;
  }
});

test('POST 还在路上时同一目标被后发的操作换掉了：POST 回包、回执晚到都不把旧单重新登记回来', async () => {
  const qc = new QueryClient();
  const body = (opId, mode) => ({ op_id: opId, kind: 'topic_autonomy', topic_key: 't-slow', payload: { mode } });
  let release;
  net.post = (b) => (b.op_id === 'slow-old' ? new Promise((r) => { release = () => r({ op_id: 'slow-old', state: 'new' }); }) : new Promise(() => {}));
  net.status = () => new Promise(() => {});
  try {
    const first = sendOp(body('slow-old', 'manual'), qc, undefined, undefined, 50);
    await nextTick();
    // 别的标签页改了另一档，这页收到后换掉了旧单（这里直接登记一条更晚发起的）
    PO.pendingOps.upsert({
      opId: 'slow-new', kind: 'topic_autonomy', outboxKind: 'topic_autonomy', topicKey: 't-slow', phase: 'waiting', message: '',
      createdAt: Date.now() + 1, updatedAt: Date.now() + 1, settled: false, intent: { type: 'topic_autonomy', mode: 'light' },
    });
    assert.equal(PO.pendingOps.removedHere('slow-old'), true);
    release();
    for (let k = 0; k < 10; k += 1) await nextTick();
    assert.deepEqual(PO.pendingOps.topicOps('t-slow').map((o) => o.opId), ['slow-new'], '旧单没回来，新单还在');
    void first;
  } finally {
    for (const o of PO.pendingOps.topicOps('t-slow')) PO.pendingOps.remove(o.opId);
    net.post = null;
    net.status = null;
  }
});

test('别的标签页发起的托管档位：这页切回前台查回执遇到 503、查无此单，不当结束，锁照旧到发起时定下的截止时间；过了截止时间才按超时', async () => {
  const qc = new QueryClient();
  const op = (opId, createdAt) => ({
    opId, kind: 'topic_autonomy', outboxKind: 'topic_autonomy', topicKey: 't-scope', phase: 'waiting', message: '',
    createdAt, updatedAt: createdAt, settled: false, restored: true, intent: { type: 'topic_autonomy', mode: 'manual' },
  });
  const scopeNow = () => PO.scopeOpOf(PO.pendingOps.snapshotOps(), 'topic', 't-scope', Date.now());
  try {
    PO.pendingOps.upsert(op('scope-recheck', Date.now() - 1_000));
    net.status = () => { throw http503(); };
    recheckAwaitingOps(qc);
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(PO.pendingOps.get('scope-recheck').phase, 'waiting', '查不到不改成等确认');
    assert.equal(scopeNow().state, 'saving', '照旧锁着');
    net.status = () => { throw http404(); };
    recheckAwaitingOps(qc);
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(PO.pendingOps.get('scope-recheck').phase, 'waiting', '查无此单也不算没送到（发起页的 POST 可能还在路上）');
    PO.pendingOps.remove('scope-recheck');

    // 过了截止时间：查不到就按超时，写待确认（不是已生效）
    PO.pendingOps.upsert(op('scope-old', Date.now() - PO.SCOPE_SAVING_MS - 1_000));
    net.status = () => { throw http503(); };
    recheckAwaitingOps(qc);
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(PO.pendingOps.get('scope-old').phase, 'awaiting_confirm');
    assert.equal(scopeNow().state, 'unconfirmed');
  } finally {
    for (const o of PO.pendingOps.topicOps('t-scope')) PO.pendingOps.remove(o.opId);
  }
});

test('前台常驻时“等 Covey 确认”随 synced_at 前进自动复查：Covey 仍未办时保持 awaiting_confirm 不闪回，确认 done 后不靠切标签或刷新即可自动收敛', async () => {
  const realNow = Date.now;
  let now = 9_000_000;
  Date.now = () => now;
  const qc = new QueryClient();
  const opId = 'say-awaiting-foreground';
  const stop = watchAwaitingOps(qc);
  try {
    PO.pendingOps.upsert({
      opId,
      kind: 'say',
      outboxKind: 'say',
      topicKey: 't-fg',
      viewKey: 't-fg',
      phase: 'awaiting_confirm',
      message: '',
      createdAt: now - 70_000,
      updatedAt: now - 10_000,
      settled: false,
      intent: { type: 'say', text: '把何启琦简历也发我看看', baseSeq: 2, targetTopicKey: 't-fg' },
    });
    assert.equal(hasRecheckableOps(), true);

    // 第一次同步推进时服务端仍为 new：保持 awaiting_confirm 不闪回 waiting，且不另开 60 秒轮询
    net.status = (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });
    setSyncedAt('2026-12-20T11:22:30.000Z');
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 1);
    assert.equal(PO.pendingOps.get(opId)?.phase, 'awaiting_confirm', '仍为 new 时保持等 Covey 确认，不闪回已发出');

    // 冷却期内再次推进 synced_at 不重复轰炸 /api/outbox/:opId
    now += SYNC_RECHECK_COOLDOWN_MS - 500;
    setSyncedAt('2026-12-20T11:22:32.000Z');
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 1);

    // 冷却后 Bridge 回执 done 并推新 synced_at：无需切后台/刷新即自动收敛到 done
    now += 1_000;
    net.status = (id) => ({ op_id: id, kind: 'say', state: 'done', message: '已开下一轮', created_at: '' });
    setSyncedAt('2026-12-20T11:23:25.000Z');
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(net.gets.filter((g) => g.opId === opId).length, 2);
    const updated = PO.pendingOps.get(opId);
    assert.equal(updated?.phase, 'done');
    assert.equal(updated?.message, '已开下一轮');
    assert.equal(typeof updated?.doneAt, 'number');
    assert.equal(hasRecheckableOps(), false, '收敛后不再残留待复查条目');

    // 失联的 waiting 条目（无 activeTracks 且超时）同样被 recheckAwaitingOps 接管
    const orphanId = 'say-orphan-waiting';
    PO.pendingOps.upsert({
      opId: orphanId,
      kind: 'say',
      outboxKind: 'say',
      topicKey: 't-fg',
      viewKey: 't-fg',
      phase: 'waiting',
      message: '',
      createdAt: now - 70_000,
      updatedAt: now - 70_000,
      settled: false,
      intent: { type: 'say', text: '补问一句', baseSeq: 3, targetTopicKey: 't-fg' },
    });
    assert.equal(hasRecheckableOps(), true);
    net.status = (id) => ({ op_id: id, kind: 'say', state: 'new', message: '', created_at: '' });
    recheckAwaitingOps(qc);
    for (let i = 0; i < 10; i += 1) await nextTick();
    assert.equal(PO.pendingOps.get(orphanId)?.phase, 'awaiting_confirm');
    assert.ok(AWAITING_RECHECK_MS > 0);
  } finally {
    stop();
    Date.now = realNow;
    for (const o of PO.pendingOps.topicOps('t-fg')) PO.pendingOps.remove(o.opId);
  }
});

test('shouldDropPendingBubble：即使已被挤出话题最新 20 条 outbox（rowState 缺失），已带 doneAt 的气泡在宽限期满后仍能干净回收', () => {
  const t0 = 1_700_000_000_000;
  const doneAt = t0 + 10_000;
  const p = { at: t0, doneAt, kind: 'say' };
  assert.equal(PO.shouldDropPendingBubble(p, undefined, doneAt + PO.ECHO_GRACE_MS - 1_000), false, '宽限期内保留等回显');
  assert.equal(PO.shouldDropPendingBubble(p, undefined, doneAt + PO.ECHO_GRACE_MS + 500), true, '宽限期满后即使缺少 outbox 行也回收');
  assert.equal(PO.shouldDropPendingBubble({ at: t0, kind: 'say' }, undefined, t0 + PO.ECHO_GRACE_MS + 500), false, '未确认 done 不提前回收');
});
