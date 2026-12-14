// 对话向上翻页优化单测：分态提前静默预载距离、高折叠动态自适应补拉与本地跨折叠扩窗、多页原子合并、FeedAnchor 多候选防丢锚。
// 跑：npm run test:older-scroll
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import * as TS from '../client/src/cv/topicSlot.ts';
import * as FR from '../client/src/cv/feedRows.ts';
import * as C from '../client/src/cv/collab.ts';
import * as R from '../client/src/cv/room.ts';
import * as FW from '../client/src/cv/feedWindow.ts';
import * as P from '../client/src/data/feedPage.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '../client/src');
const readSrc = (rel) => fs.readFileSync(path.join(SRC, rel), 'utf8');

function loadTsModule(rel, stubs = {}) {
  const src = readSrc(rel);
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    return new Proxy({}, {
      get(_t, prop) {
        if (prop === '__esModule') return true;
        return () => null;
      },
    });
  };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(fakeRequire, mod, mod.exports);
  return mod.exports;
}

const B = 'butler-1';
const L = 'lead-1';
const PROJ = 'proj-1';
const SUB = 'sub-1';
const SNAP = {
  butler_key: B,
  projects: [{ key: PROJ, title: '产品优化', status: '在做', lead_topic_key: L, started_at: 1_760_000_000, updated_at: 1_765_000_000 }],
  topics: [
    { key: B, kind: 'butler', title: '管家', state: '空闲', updated_at: 1_765_000_000 },
    { key: L, kind: 'lead', project_key: PROJ, title: '负责人', state: '空闲', updated_at: 1_765_000_000 },
    { key: SUB, kind: 'topic', project_key: PROJ, number: 120, title: '子话题', state: '做完', updated_at: 1_765_000_000 },
  ],
  questions: [],
};

const mkTurn = (topicKey, seq, role, at, extra = {}) => ({
  key: `${topicKey}:${seq}`,
  topic_key: topicKey,
  seq,
  role,
  status: 'done',
  body: extra.body ?? `${role}-${seq}`,
  started_at: at,
  ended_at: at,
  room_at: at,
  artifacts: [],
  ...extra,
});

test('顶部预载距离 autoLoadTopPx：贴底保持 280px 守首屏与回底裁剪，主动上翻桌面约 1 屏、手机约 0.55 屏且严格低于裁剪安全底线', () => {
  // 贴底态与未传 follow 时保持 280px
  assert.equal(TS.autoLoadTopPx(900, { desktop: true, follow: true }), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(700, { desktop: false, follow: true }), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(900), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(0, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_PX);

  // 主动上翻：桌面按 ~1 屏（720..1200），手机按 ~0.55 屏（320..500）
  assert.equal(TS.autoLoadTopPx(900, { desktop: true, follow: false }), 900);
  assert.equal(TS.autoLoadTopPx(1400, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_MAX_DESKTOP);
  assert.equal(TS.autoLoadTopPx(680, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_MIN_DESKTOP);
  assert.equal(TS.autoLoadTopPx(685, { desktop: false, follow: false }), 377);
  assert.equal(TS.autoLoadTopPx(844, { desktop: false, follow: false }), 464);
  assert.equal(TS.autoLoadTopPx(460, { desktop: false, follow: false }), TS.AUTO_LOAD_TOP_MIN_PHONE);
  assert.equal(TS.autoLoadTopPx(1100, { desktop: false, follow: false }), TS.AUTO_LOAD_TOP_MAX_PHONE);

  // 任意正常视口下，翻阅态预载距离都严格低于回底裁剪后停底的最小 scrollTop（client + AUTO_LOAD_TOP_PX），留出 >= 120px 离底缓冲
  for (const vh of [460, 520, 685, 720, 844, 900, 1080, 1440]) {
    const minTrimScrollTop = vh + TS.AUTO_LOAD_TOP_PX;
    for (const desktop of [true, false]) {
      const triggerPx = TS.autoLoadTopPx(vh, { desktop, follow: false });
      assert.ok(triggerPx <= minTrimScrollTop - 120, `vh=${vh} desktop=${desktop}: trigger=${triggerPx} 须比回底最小 scrollTop(${minTrimScrollTop}) 至少低 120px`);
    }
  }
});

test('高折叠动态房间的高度估算与达标判定：60 条同天折叠动态折成 1 行仅 42px 不达标，含真实对话的页一次达标', () => {
  const ctx = { mode: 'chat', room: { lead: { key: L, project: PROJ } }, topicKey: L, butlerKey: B, snap: SNAP };
  const baseAt = 1_765_000_000;
  // 60 条同天子话题交回与调度，全折成 1 个 ClusterRow
  const denseEvents = Array.from({ length: 60 }, (_, i) => (
    i % 2 === 0
      ? mkTurn(L, i + 1, 'event', baseAt + i * 30, { event: 'wake', wake: { kind: 'auto' }, body: `调度 ${i}` })
      : mkTurn(SUB, i + 1, 'agent', baseAt + i * 30, { relayed_at: baseAt + i * 30, body: `交回 ${i}` })
  ));
  const eventRows = FR.buildFeedRows(C.groupTurns(denseEvents), ctx);
  assert.equal(eventRows.length, 1);
  assert.equal(eventRows[0].kind, 'cluster');
  const eventGain = FR.estimateFeedGain(eventRows, true);
  assert.equal(eventGain.rows, 1);
  assert.equal(eventGain.dialogs, 0);
  assert.equal(eventGain.height, 42);
  assert.equal(FR.isOlderGainEnough(eventGain, { desktop: true, clientHeight: 900 }), false);

  // 10 轮真实对话：估算高度远超 1.8 屏，一次达标无需额外补拉
  const dialogs = [];
  for (let i = 0; i < 10; i += 1) {
    const at = baseAt + i * 600;
    dialogs.push(mkTurn(L, i * 2 + 1, 'owner', at, { body: `用户真实问题 ${i}：${'说明细节。'.repeat(8)}` }));
    dialogs.push(mkTurn(L, i * 2 + 2, 'agent', at + 30, { body: `负责人详细回复 ${i}：\n- 核查一\n- 核查二\n${'完整解释。'.repeat(18)}` }));
  }
  const dialogRows = FR.buildFeedRows(C.groupTurns(dialogs), ctx);
  const dialogGain = FR.estimateFeedGain(dialogRows, true);
  assert.equal(dialogGain.dialogs, 10);
  assert.ok(dialogGain.height >= 2400, `10 轮真实对话估算高度应 >= 2400px，实际 ${dialogGain.height}`);
  assert.equal(FR.isOlderGainEnough(dialogGain, { desktop: true, clientHeight: 900 }), true);
});

test('computeLocalEarlierStep：手机端遇到大段折叠动态一次跨过不原地停顿，遇到密集重型对话则限制单次 dialog 数保流畅', () => {
  const ctx = { mode: 'chat', room: { lead: { key: L, project: PROJ } }, topicKey: L, butlerKey: B, snap: SNAP };
  const baseAt = 1_765_000_000;

  // 场景 1：前面 10 轮对话 + 中间 70 条同天折叠动态 + 末尾 8 组当前窗口
  const rawFolded = [];
  for (let i = 0; i < 8; i += 1) {
    const at = baseAt + i * 120;
    rawFolded.push(mkTurn(L, i * 2 + 1, 'owner', at, { body: `早期提问 ${i}` }));
    rawFolded.push(mkTurn(L, i * 2 + 2, 'agent', at + 20, { body: `早期详细回复 ${i}：${'内容展开。'.repeat(12)}` }));
  }
  for (let i = 0; i < 70; i += 1) {
    rawFolded.push(mkTurn(SUB, 100 + i, 'agent', baseAt + 2000 + i * 20, { relayed_at: baseAt + 2000 + i * 20, body: `交回 ${i}` }));
  }
  for (let i = 0; i < 8; i += 1) {
    rawFolded.push(mkTurn(L, 500 + i, 'agent', baseAt + 10000 + i * 60, { body: `末尾汇报 ${i}` }));
  }
  const foldedGroups = C.groupTurns(rawFolded);
  const start = foldedGroups.length - 8;
  const stepPhone = FR.computeLocalEarlierStep({
    groups: foldedGroups,
    start,
    desktop: false,
    clientHeight: 700,
    baseStep: 24,
    ctx,
  });
  assert.ok(stepPhone.step > 70, `手机端本地扩窗须一次跨过 70 条折叠动态，实际 step=${stepPhone.step}`);
  assert.ok(stepPhone.gain.dialogs >= 3 && stepPhone.gain.height >= 900, `跨过折叠动态后应带出足够高度，实际 ${JSON.stringify(stepPhone.gain)}`);

  // 场景 2：100 组全是重型对话，手机端应守住单次最多 15 个 dialog 块（但不低于 baseStep）
  const rawHeavy = [];
  for (let i = 0; i < 60; i += 1) {
    const at = baseAt + i * 120;
    rawHeavy.push(mkTurn(L, i * 2 + 1, 'owner', at, { body: `问题 ${i}` }));
    rawHeavy.push(mkTurn(L, i * 2 + 2, 'agent', at + 30, { body: `回答 ${i}` }));
  }
  const heavyGroups = C.groupTurns(rawHeavy);
  const heavyPhone = FR.computeLocalEarlierStep({
    groups: heavyGroups,
    start: heavyGroups.length - 8,
    desktop: false,
    clientHeight: 700,
    baseStep: 24,
    ctx,
  });
  assert.equal(heavyPhone.step, 24, '密集对话页手机端保持基础轻量步长，不盲目放大');
  assert.equal(heavyPhone.reachesStart, false);

  // 场景 3：桌面密集纯对话页，FEED_STEP=40 且受 DESKTOP_LOCAL_MAX_DIALOGS=40 上限约束，单帧不挂载 150+ 重型对话块
  const rawDenseDesktop = [];
  for (let i = 0; i < 120; i += 1) {
    const at = baseAt + i * 120;
    rawDenseDesktop.push(mkTurn(L, i * 2 + 1, 'owner', at, { body: `桌面问题 ${i}` }));
    rawDenseDesktop.push(mkTurn(L, i * 2 + 2, 'agent', at + 30, { body: `桌面回答 ${i}：${'细节说明。'.repeat(10)}` }));
  }
  const denseDesktopGroups = C.groupTurns(rawDenseDesktop);
  const denseDesktop = FR.computeLocalEarlierStep({
    groups: denseDesktopGroups,
    start: denseDesktopGroups.length - 24,
    desktop: true,
    clientHeight: 900,
    baseStep: 40,
    ctx,
  });
  assert.equal(denseDesktop.step, 40, '桌面密集对话本地扩窗守住基础步长 40，单帧不盲目扩到 200');
  assert.ok(denseDesktop.gain.dialogs <= FR.DESKTOP_LOCAL_MAX_DIALOGS, `桌面单帧对话块上限 <= ${FR.DESKTOP_LOCAL_MAX_DIALOGS}，实际 ${denseDesktop.gain.dialogs}`);
  assert.equal(denseDesktop.reachesStart, false);

  // 场景 4：桌面高折叠动态房间（160 条同天折叠动态 + 前置 8 轮对话），从 baseStep=40 起按块累加仍一次跨过整段折叠带
  const rawDesktopFolded = [];
  for (let i = 0; i < 8; i += 1) {
    const at = baseAt + i * 120;
    rawDesktopFolded.push(mkTurn(L, i * 2 + 1, 'owner', at, { body: `早期提问 ${i}` }));
    rawDesktopFolded.push(mkTurn(L, i * 2 + 2, 'agent', at + 20, { body: `早期详细回复 ${i}：${'展开分析。'.repeat(16)}` }));
  }
  for (let i = 0; i < 160; i += 1) {
    rawDesktopFolded.push(mkTurn(SUB, 1000 + i, 'agent', baseAt + 3000 + i * 15, { relayed_at: baseAt + 3000 + i * 15, body: `子话题交回 ${i}` }));
  }
  for (let i = 0; i < 24; i += 1) {
    rawDesktopFolded.push(mkTurn(L, 2000 + i, 'agent', baseAt + 20000 + i * 60, { body: `末尾汇报 ${i}` }));
  }
  const desktopFoldedGroups = C.groupTurns(rawDesktopFolded);
  const stepDesktopFold = FR.computeLocalEarlierStep({
    groups: desktopFoldedGroups,
    start: desktopFoldedGroups.length - 24,
    desktop: true,
    clientHeight: 900,
    baseStep: 40,
    ctx,
  });
  assert.ok(stepDesktopFold.step > 160, `桌面高折叠动态须按块累加一次跨过 160 条折叠动态，实际 step=${stepDesktopFold.step}`);
  assert.ok(stepDesktopFold.gain.dialogs >= 5 && stepDesktopFold.gain.height >= 1400);
});

test('loadOlderRoom 与 loadOlderTurns 自适应多页补拉：达标即停、一次性原子并入不丢并发新消息、安全上限与半途出错保护', async () => {
  const roomCalls = [];
  const turnCalls = [];
  let roomHandler = async () => ({ butler_key: B, turns: [], outbox: [], cursor: null, has_more: false });
  let turnsHandler = async () => ({ topic: SNAP.topics[2], turns: [], question: null, outbox: [], has_more: false });

  const turnsMod = loadTsModule('hooks/use-turns.ts', {
    react: { useCallback: (f) => f, useEffect: () => {}, useMemo: (f) => f() },
    '@tanstack/react-query': { replaceEqualDeep: (_a, b) => b, useQuery: () => ({}), useQueryClient: () => ({}) },
    '@client/src/api/workbench': {
      fetchRoom: async (_after, opts) => {
        roomCalls.push(opts);
        return roomHandler(opts);
      },
      fetchTurns: async (key, _after, _since, opts) => {
        turnCalls.push({ key, ...opts });
        return turnsHandler(opts);
      },
      ROOM_FIRST: 40,
      ROOM_FIRST_PHONE: 40,
      ROOM_PAGE: 200,
      TURNS_FIRST: 60,
      TURNS_FIRST_PHONE: 30,
      TURNS_PAGE: 140,
    },
    '@client/src/data/snapCache': { bootRoom: () => undefined, rememberRoom: () => {} },
    '@client/src/data/feedPage': P,
    '@client/src/data/pendingOps': { overlayTurns: (d) => d, pendingOps: { reconcileTurns: () => {}, reconcileRoom: () => {} } },
    '@client/src/lib/keepAlive': { useFrozenExternalStore: () => [], usePaneActive: () => true, usePaneTier: () => 'focused' },
    '@client/src/data/snapshotMerge': { panePollInterval: () => 2000, trackFocusedQueryKey: () => () => {}, UNFOCUSED_POLL_MS: 5000 },
    '@client/src/cv/lib': { isRunningTurn: () => false },
    './use-breakpoint': { useIsDesktop: () => true },
    './query-shared': {
      POLL_MS: 1000,
      SLOW_POLL_MS: 2000,
      KEEP_MS: 60000,
      SNAPSHOT_KEY: ['snapshot'],
      quietWhenHidden: () => ({}),
      turnsKey: (k) => ['turns', k],
      roomKey: (s) => ['room', s.scope, s.project ?? ''],
    },
  });

  const makeQc = (initialEntries) => {
    const store = new Map(initialEntries.map(([k, v]) => [JSON.stringify(k), v]));
    let setCalls = 0;
    return {
      get setCalls() { return setCalls; },
      resetCount() { setCalls = 0; },
      getQueryData: (k) => store.get(JSON.stringify(k)),
      setQueryData: (k, updater) => {
        setCalls += 1;
        const sk = JSON.stringify(k);
        const cur = store.get(sk);
        store.set(sk, typeof updater === 'function' ? updater(cur) : updater);
      },
    };
  };

  // 1) 高折叠房间连续补拉 3 页直到达标：仅写 1 次缓存，且保留拉取期间并发轮询进来的新轮次
  const rKey = ['room', 'lead', PROJ];
  const qc = makeQc([[rKey, {
    butler_key: B,
    turns: [mkTurn(L, 100, 'agent', 10000)],
    outbox: [],
    cursor: null,
    has_more: true,
    floor: 10000,
  }]]);
  let pageNo = 0;
  roomHandler = async ({ before }) => {
    pageNo += 1;
    if (pageNo === 2) {
      // 模拟补拉途中轮询写进一条最新轮次 seq=101
      qc.setQueryData(rKey, (cur) => P.mergeRoomInc(cur, {
        butler_key: B,
        turns: [mkTurn(L, 101, 'agent', 10500, { body: '拉取期间新来消息' })],
        outbox: [],
        cursor: 'c-live',
      }));
    }
    const base = before - 100;
    return {
      butler_key: B,
      turns: [mkTurn(L, 100 - pageNo * 2, 'agent', base + 10), mkTurn(L, 100 - pageNo * 2 - 1, 'owner', base)],
      outbox: [],
      cursor: null,
      has_more: pageNo < 4,
      floor: base,
    };
  };
  qc.resetCount();
  const seenCounts = [];
  const status1 = await turnsMod.loadOlderRoom(qc, { scope: 'lead', project: PROJ }, undefined, {
    limit: 200,
    maxPages: 4,
    shouldContinue: (added, pages) => {
      seenCounts.push([pages, added.length]);
      return added.length < 6;
    },
  });
  assert.equal(status1, 'loaded');
  assert.equal(roomCalls.length, 3, '累计 6 条时第 3 页达标即停，不再拉第 4 页');
  assert.deepEqual(seenCounts, [[1, 2], [2, 4], [3, 6]]);
  // setCalls 包含并发模拟的那 1 次 + 最终原子合并的 1 次 = 2 次（不是每页 1 次）
  assert.equal(qc.setCalls, 2, '多页补拉结束后一次性原子并入最新缓存');
  const afterRoom = qc.getQueryData(rKey);
  assert.ok(afterRoom.turns.some((t) => t.seq === 101), '拉取期间并发轮询进来的新轮次不得丢失');
  assert.equal(afterRoom.turns.length, 8);
  assert.equal(P.olderRoomBefore(afterRoom), 9700);

  // 2) 第 1 页成功、第 2 页抛错：保留第 1 页成果并返回 loaded，不误丢数据
  roomCalls.length = 0;
  let errStep = 0;
  roomHandler = async ({ before }) => {
    errStep += 1;
    if (errStep === 2) throw new Error('network timeout');
    return {
      butler_key: B,
      turns: [mkTurn(L, 50, 'agent', before - 100)],
      outbox: [],
      cursor: null,
      has_more: true,
      floor: before - 100,
    };
  };
  const statusPartial = await turnsMod.loadOlderRoom(qc, { scope: 'lead', project: PROJ }, undefined, {
    limit: 200,
    maxPages: 3,
    shouldContinue: () => true,
  });
  assert.equal(statusPartial, 'loaded', '第 2 页失败时保留第 1 页成果');
  assert.ok(qc.getQueryData(rKey).turns.some((t) => t.seq === 50));

  // 3) 异常同 before 防死循环 + 安全上限保护
  roomCalls.length = 0;
  roomHandler = async ({ before }) => ({
    butler_key: B,
    turns: [mkTurn(L, 49, 'agent', before)],
    outbox: [],
    cursor: null,
    has_more: true,
    floor: before,
  });
  const statusStuck = await turnsMod.loadOlderRoom(qc, { scope: 'lead', project: PROJ }, undefined, {
    limit: 200,
    maxPages: 4,
    shouldContinue: () => true,
  });
  assert.equal(statusStuck, 'loaded');
  assert.equal(roomCalls.length, 1, 'before 未往前推进时第 2 轮立即止步防死循环');

  // 4) 单话题 loadOlderTurns 同样支持自适应多页补拉且最后一页到头仍回调 shouldContinue
  const tKey = ['turns', SUB];
  const qcT = makeQc([[tKey, {
    topic: SNAP.topics[2],
    turns: [mkTurn(SUB, 50, 'agent', 5000)],
    question: null,
    outbox: [],
    has_more: true,
  }]]);
  let tPage = 0;
  turnsHandler = async ({ before }) => {
    tPage += 1;
    return {
      topic: SNAP.topics[2],
      turns: [mkTurn(SUB, before - 2, 'owner', 4000 - tPage * 20), mkTurn(SUB, before - 1, 'agent', 4005 - tPage * 20)],
      question: null,
      outbox: [],
      has_more: tPage < 2,
    };
  };
  let lastTurnBatch = 0;
  const tStatus = await turnsMod.loadOlderTurns(qcT, SUB, undefined, {
    limit: 140,
    maxPages: 3,
    shouldContinue: (added) => {
      lastTurnBatch = added.length;
      return true;
    },
  });
  assert.equal(tStatus, 'loaded');
  assert.equal(turnCalls.length, 2, '第 2 页 has_more=false 时自动停止');
  assert.equal(lastTurnBatch, 4, '最后一页到头时仍回调 shouldContinue 同步累计条数');
  assert.deepEqual(qcT.getQueryData(tKey).turns.map((t) => t.seq), [46, 47, 48, 49, 50]);

  // 5) shouldContinue 抛异常时安全停拉并照常合并已取回页，不整批失败
  const prevErr = console.error;
  const errors = [];
  console.error = (...args) => errors.push(args);
  try {
    roomCalls.length = 0;
    let rThrowStep = 0;
    roomHandler = async ({ before }) => {
      rThrowStep += 1;
      return {
        butler_key: B,
        turns: [mkTurn(L, 40 - rThrowStep, 'agent', before - 100)],
        outbox: [],
        cursor: null,
        has_more: true,
        floor: before - 100,
      };
    };
    const rThrowStatus = await turnsMod.loadOlderRoom(qc, { scope: 'lead', project: PROJ }, undefined, {
      limit: 200,
      maxPages: 4,
      shouldContinue: (_added, pages) => {
        if (pages === 2) throw new Error('estimate boom');
        return true;
      },
    });
    assert.equal(rThrowStatus, 'loaded', 'loadOlderRoom 在 shouldContinue 抛错时须保留已取回页并返回 loaded');
    assert.equal(roomCalls.length, 2, '第 2 页估算异常后立刻停拉，不再拉第 3 页');
    assert.ok(qc.getQueryData(rKey).turns.some((t) => t.seq === 38), '已取回的第 2 页也照常并入缓存');

    turnCalls.length = 0;
    const qcT2 = makeQc([[tKey, {
      topic: SNAP.topics[2],
      turns: [mkTurn(SUB, 40, 'agent', 4000)],
      question: null,
      outbox: [],
      has_more: true,
    }]]);
    turnsHandler = async ({ before }) => ({
      topic: SNAP.topics[2],
      turns: [mkTurn(SUB, before - 1, 'agent', 3900)],
      question: null,
      outbox: [],
      has_more: true,
    });
    const tThrowStatus = await turnsMod.loadOlderTurns(qcT2, SUB, undefined, {
      limit: 140,
      maxPages: 3,
      shouldContinue: () => {
        throw new Error('turn estimate boom');
      },
    });
    assert.equal(tThrowStatus, 'loaded', 'loadOlderTurns 在 shouldContinue 抛错时照常合并已取回页');
    assert.equal(turnCalls.length, 1);
    assert.deepEqual(qcT2.getQueryData(tKey).turns.map((t) => t.seq), [39, 40]);
    assert.ok(errors.length >= 2, '估算异常须打印错误日志，不静默吞错');
  } finally {
    console.error = prevErr;
  }

  // 6) 补拉期间若缓存被整份替换为更新下界（或切换了管家），丢弃旧批防历史断层
  const rKeyReplace = ['room', 'butler', ''];
  const qcRep = makeQc([[rKeyReplace, {
    butler_key: B,
    turns: [mkTurn(B, 100, 'agent', 10000)],
    outbox: [],
    cursor: null,
    has_more: true,
    floor: 10000,
  }]]);
  roomHandler = async () => {
    // 模拟冷启首屏整份替换为更新窗口（floor 从 10000 跳到 20000）
    qcRep.setQueryData(rKeyReplace, {
      butler_key: B,
      turns: [mkTurn(B, 200, 'agent', 20000)],
      outbox: [],
      cursor: 'c-new',
      has_more: true,
      floor: 20000,
    });
    return {
      butler_key: B,
      turns: [mkTurn(B, 90, 'agent', 9000)],
      outbox: [],
      cursor: null,
      has_more: true,
      floor: 9000,
    };
  };
  const repRoomStatus = await turnsMod.loadOlderRoom(qcRep, { scope: 'butler' }, undefined, { limit: 200, maxPages: 2 });
  assert.equal(repRoomStatus, 'empty', '房间缓存下界更新后须丢弃旧批并返回 empty');
  assert.deepEqual(qcRep.getQueryData(rKeyReplace).turns.map((t) => t.seq), [200], '不得把旧批 seq=90 拼到 seq=200 形成断层');

  // 切换管家同样丢弃旧批
  const qcButler = makeQc([[rKeyReplace, {
    butler_key: B,
    turns: [mkTurn(B, 100, 'agent', 10000)],
    outbox: [],
    cursor: null,
    has_more: true,
    floor: 10000,
  }]]);
  roomHandler = async () => {
    qcButler.setQueryData(rKeyReplace, {
      butler_key: 'butler-2',
      turns: [mkTurn('butler-2', 1, 'agent', 9500)],
      outbox: [],
      cursor: 'c-b2',
      has_more: false,
      floor: 9500,
    });
    return {
      butler_key: B,
      turns: [mkTurn(B, 90, 'agent', 9000)],
      outbox: [],
      cursor: null,
      has_more: true,
      floor: 9000,
    };
  };
  const butlerSwapStatus = await turnsMod.loadOlderRoom(qcButler, { scope: 'butler' }, undefined, { limit: 200, maxPages: 1 });
  assert.equal(butlerSwapStatus, 'empty', '补拉期间切换管家须丢弃旧管家历史批');
  assert.equal(qcButler.getQueryData(rKeyReplace).butler_key, 'butler-2');
  assert.equal(qcButler.getQueryData(rKeyReplace).turns.length, 1);

  // 单话题 loadOlderTurns 同理：latest 下界 seq 变大时丢弃旧批
  const qcTRep = makeQc([[tKey, {
    topic: SNAP.topics[2],
    turns: [mkTurn(SUB, 50, 'agent', 5000)],
    question: null,
    outbox: [],
    has_more: true,
  }]]);
  turnsHandler = async () => {
    qcTRep.setQueryData(tKey, {
      topic: SNAP.topics[2],
      turns: [mkTurn(SUB, 120, 'agent', 12000)],
      question: null,
      outbox: [],
      has_more: true,
    });
    return {
      topic: SNAP.topics[2],
      turns: [mkTurn(SUB, 40, 'agent', 4000)],
      question: null,
      outbox: [],
      has_more: true,
    };
  };
  const repTurnStatus = await turnsMod.loadOlderTurns(qcTRep, SUB, undefined, { limit: 140, maxPages: 1 });
  assert.equal(repTurnStatus, 'empty', '单话题缓存整份替换为更新窗口时丢弃旧批防断层');
  assert.deepEqual(qcTRep.getQueryData(tKey).turns.map((t) => t.seq), [120]);
});

test('自动连拉总条数预算：单次停在顶部区内超预算（桌面 1600 / 手机 640）即封顶防稀疏筛选静默拉取数千条', () => {
  const base = {
    paneActive: true,
    hold: false,
    loaded: true,
    restored: true,
    canEarlier: true,
    fetchingOlder: false,
    olderError: false,
    scrollTop: 100,
    clientHeight: 900,
    autoChain: 2,
    hasPendingJump: false,
    desktop: true,
    follow: false,
  };
  assert.equal(TS.shouldAutoLoadOlder({ ...base, autoTurns: 1200 }), true);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, autoTurns: TS.AUTO_CHAIN_MAX_TURNS_DESKTOP }), false, '桌面达到 1600 条预算即封顶');
  assert.equal(TS.isAutoLoadCapped(2, TS.AUTO_CHAIN_MAX_TURNS_DESKTOP, true), true);

  assert.equal(TS.shouldAutoLoadOlder({ ...base, desktop: false, autoTurns: 480 }), true);
  assert.equal(TS.shouldAutoLoadOlder({ ...base, desktop: false, autoTurns: TS.AUTO_CHAIN_MAX_TURNS_PHONE }), false, '手机达到 640 条预算即封顶');
  assert.equal(TS.isAutoLoadCapped(2, TS.AUTO_CHAIN_MAX_TURNS_PHONE, false), true);
});

test('头插与尾加区分、分段上屏步长与全部动态筛选切换竞态隔离', async () => {
  // 1) nextWin groups 事件区分 prepended（头插）与 tail（尾加）
  assert.equal(FW.nextWin(24, { t: 'groups', lenWas: 30, len: 100, follow: false, lineIdx: -1, prepended: 70 }), 24, '纯头插 70 组不盲目扩窗');
  assert.equal(FW.nextWin(24, { t: 'groups', lenWas: 30, len: 102, follow: false, lineIdx: -1, prepended: 70 }), 26, '同时头插 70 组 + 尾加 2 组只为尾加的 2 组扩窗');
  assert.equal(FW.nextWin(24, { t: 'groups', lenWas: 30, len: 35, follow: false, lineIdx: -1, prepended: 0 }), 29, '纯尾加 5 组照旧保住原起点');

  // 2) 加载 useFeedWindow 纯函数核对 countPrependedGroups / feedViewScopeId / computeFetchedExpandStep
  const fwMod = loadTsModule('cv/useFeedWindow.ts', {
    react: {
      default: {},
      useCallback: (f) => f,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useMemo: (f) => f(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
    './feedRows': FR,
    './feedWindow': FW,
    './topicSlot': TS,
    './collab': C,
    './room': R,
  });

  assert.equal(fwMod.FEED_STEP, 40);
  assert.equal(fwMod.FEED_STEP_PHONE, 15);

  const gOf = (id) => ({ owner: [mkTurn(SUB, id, 'owner', id * 10)], agent: mkTurn(SUB, id + 1000, 'agent', id * 10 + 1), n: 1 });
  const oldGroups = [gOf(10), gOf(11), gOf(12)];
  const snap = { len: oldGroups.length, head0: fwMod.groupKey(oldGroups[0]), head1: fwMod.groupKey(oldGroups[1]) };
  assert.equal(fwMod.countPrependedGroups(snap, [...oldGroups, gOf(13), gOf(14)]), 0, '尾加 2 组 -> prepended=0');
  assert.equal(fwMod.countPrependedGroups(snap, [gOf(7), gOf(8), gOf(9), ...oldGroups]), 3, '头插 3 组 -> prepended=3');
  assert.equal(fwMod.countPrependedGroups(snap, [gOf(8), gOf(9), ...oldGroups, gOf(13)]), 2, '头插 2 组 + 尾加 1 组 -> prepended=2');
  // 孤儿 agent 首组与旧页 owner 合并后 head0 变键，靠 head1 仍精确识别头插数
  const mergedHead0 = { owner: [mkTurn(SUB, 9, 'owner', 90)], agent: oldGroups[0].agent, n: 1 };
  assert.equal(fwMod.countPrependedGroups(snap, [gOf(7), gOf(8), mergedHead0, oldGroups[1], oldGroups[2]]), 2, '首组合并改键时靠 head1 仍精确识别头插数');

  // 3) computeFetchedExpandStep：密集纯对话按单帧上限分段挂载，高折叠动态整批跨过
  const ctx = { mode: 'topic', topicKey: SUB, snap: SNAP };
  const heavyTurns = [];
  for (let i = 0; i < 70; i += 1) {
    heavyTurns.push(mkTurn(SUB, i * 2 + 1, 'owner', 1000 + i * 60, { body: `提问 ${i}` }));
    heavyTurns.push(mkTurn(SUB, i * 2 + 2, 'agent', 1020 + i * 60, { body: `详细回答 ${i}：${'内容。'.repeat(20)}` }));
  }
  const heavyGrouped = C.groupTurns(heavyTurns);
  const heavyBatchDesktop = { groups: heavyGrouped, gain: FR.estimateFeedGain(FR.buildFeedRows(heavyGrouped, ctx), true) };
  assert.equal(
    fwMod.computeFetchedExpandStep({ batch: heavyBatchDesktop, desktop: true, clientHeight: 900, baseStep: fwMod.FEED_STEP, ctx }),
    40,
    '桌面拉回 70 组密集对话时本帧仅挂载 40 组，余量留本地缓存',
  );
  const heavyPhoneGrouped = heavyGrouped.slice(0, 30);
  const heavyBatchPhone = { groups: heavyPhoneGrouped, gain: FR.estimateFeedGain(FR.buildFeedRows(heavyPhoneGrouped, ctx), false) };
  assert.equal(
    fwMod.computeFetchedExpandStep({ batch: heavyBatchPhone, desktop: false, clientHeight: 700, baseStep: fwMod.FEED_STEP_PHONE, ctx }),
    15,
    '手机拉回 30 组密集对话时本帧仅挂载 15 组，整分一页消除碎尾巴与整批上屏卡顿',
  );

  // 高折叠房间拉回 200 条（仅 4 个对话块）-> 一次整批跨过
  const roomCtx = { mode: 'chat', room: { lead: { key: L, project: PROJ } }, topicKey: L, butlerKey: B, snap: SNAP };
  const foldedBatchTurns = [];
  for (let i = 0; i < 180; i += 1) {
    foldedBatchTurns.push(mkTurn(SUB, 500 + i, 'agent', 20000 + i * 15, { relayed_at: 20000 + i * 15, body: `交回 ${i}` }));
  }
  for (let i = 0; i < 4; i += 1) {
    foldedBatchTurns.push(mkTurn(L, 500 + i * 2, 'owner', 30000 + i * 60, { body: `问题 ${i}` }));
    foldedBatchTurns.push(mkTurn(L, 501 + i * 2, 'agent', 30020 + i * 60, { body: `回答 ${i}` }));
  }
  const foldedGrouped = C.groupTurns(foldedBatchTurns);
  const foldedBatchPhone = { groups: foldedGrouped, gain: FR.estimateFeedGain(FR.buildFeedRows(foldedGrouped, roomCtx), false) };
  assert.equal(
    fwMod.computeFetchedExpandStep({ batch: foldedBatchPhone, desktop: false, clientHeight: 700, baseStep: fwMod.FEED_STEP_PHONE, ctx: roomCtx }),
    foldedGrouped.length,
    '高折叠动态批次（dialog <= 15）一次整批跨过不残留未挂动态',
  );

  // 4) feedViewScopeId：全部动态固定 topicKey='activity' 下切成员、角色或未读筛选均产生不同作用域 ID
  const idAll = fwMod.feedViewScopeId({ topicKey: 'activity', roomSpec: { scope: 'activity', role: 'all', unreadOnly: false }, memberKey: null });
  const idUnread = fwMod.feedViewScopeId({ topicKey: 'activity', roomSpec: { scope: 'activity', role: 'all', unreadOnly: true }, memberKey: null });
  const idButler = fwMod.feedViewScopeId({ topicKey: 'activity', roomSpec: { scope: 'activity', role: 'butler', unreadOnly: false }, memberKey: B });
  const idLead = fwMod.feedViewScopeId({ topicKey: 'activity', roomSpec: { scope: 'activity', role: 'lead', unreadOnly: false }, memberKey: L });
  assert.equal(new Set([idAll, idUnread, idButler, idLead]).size, 4, '切换全部动态角色/成员/未读筛选须区分 viewScopeId');

  // 5) 真实异步竞态验证：全部动态页在途拉取期间切换成员筛选，旧请求回调不得污染新视图窗口与加载态
  const pendingRoomReqs = [];
  const slots = [];
  const effects = [];
  let cursor = 0;
  const depsChanged = (a, b) => !a || !b || a.length !== b.length || a.some((v, i) => !Object.is(v, b[i]));
  const fakeReact = {
    default: {},
    useState(init) {
      const idx = cursor++;
      if (idx >= slots.length) slots.push(typeof init === 'function' ? init() : init);
      return [slots[idx], (v) => { slots[idx] = typeof v === 'function' ? v(slots[idx]) : v; }];
    },
    useRef(init) {
      const idx = cursor++;
      if (idx >= slots.length) slots.push({ current: init });
      return slots[idx];
    },
    useCallback(fn, deps) {
      const idx = cursor++;
      if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { fn, deps };
      return slots[idx].fn;
    },
    useMemo(fn, deps) {
      const idx = cursor++;
      if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { val: fn(), deps };
      return slots[idx].val;
    },
    useEffect(fn, deps) {
      const idx = cursor++;
      const prev = slots[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        slots[idx] = { deps, cleanup: prev?.cleanup };
        effects.push({ idx, fn });
      }
    },
    useLayoutEffect() {},
  };
  const prevWin = globalThis.window;
  globalThis.window = {
    setTimeout: () => 1,
    clearTimeout: () => {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
  };
  try {
    const raceMod = loadTsModule('cv/useFeedWindow.ts', {
      react: fakeReact,
      '@client/src/api/workbench': { ROOM_PAGE: 200, ROOM_PAGE_PHONE: 80, TURNS_PAGE: 140, TURNS_PAGE_PHONE: 60 },
      '@client/src/hooks/use-workbench': {
        loadOlderRoom: (_qc, spec, _until, opts) => new Promise((resolve) => {
          pendingRoomReqs.push({ spec, opts, resolve });
        }),
        loadOlderTurns: async () => 'empty',
        turnsKey: (k) => ['turns', k],
      },
      '@client/src/lib/conv-store': { getFeedWin: () => undefined, getScroll: () => undefined, setFeedWin: () => {} },
      './PaneContext': { usePaneNavigate: () => () => {} },
      './scrollFollow': { NEAR_BOTTOM: 80, distance: () => 0, unfollow: (x) => x },
      './feedWindow': FW,
      './unread': { lineBefore: () => -1 },
      './room': R,
      './feedRows': FR,
      './topicSlot': TS,
      './collab': C,
    });

    const baseGroups = Array.from({ length: 40 }, (_, i) => gOf(i + 1));
    const renderHook = (props) => {
      cursor = 0;
      effects.length = 0;
      const out = raceMod.useFeedWindow(props);
      for (const eff of effects.splice(0)) {
        if (typeof slots[eff.idx].cleanup === 'function') slots[eff.idx].cleanup();
        slots[eff.idx].cleanup = eff.fn();
      }
      return out;
    };
    const commonProps = {
      topicKey: 'activity',
      desktop: true,
      groups: baseGroups,
      hall: false,
      anchor: null,
      roomTurns: [],
      room: {},
      roomProject: null,
      older: true,
      qc: {},
      box: { current: null },
      fs: { current: { follow: false, homing: false, ownTop: null, lastTop: 0 } },
      scrollCause: { current: 'user' },
      touching: { current: false },
      quietFor: () => 0,
      restored: { current: true },
      hold: false,
      loaded: true,
      paneActive: true,
      turns: [],
      location: { key: 'k1', pathname: '/activity', search: '', hash: '' },
      syncLatest: () => {},
      setHl: () => {},
    };

    const propsAll = {
      ...commonProps,
      roomSpec: { scope: 'activity', role: 'all', unreadOnly: false },
      roomProjection: { isActivityRoom: true, role: 'all', memberKey: null, unreadOnly: false, butlerKey: B, snap: SNAP },
      feedRowCtx: { mode: 'chat', room: { scope: 'activity' }, topicKey: 'activity', butlerKey: B, snap: SNAP },
    };
    // 1) 在「全部成员」视图发起一次加载（groups 仅 6 组 <= 首帧 8 组，start=0 直接发起网络请求）
    const shortGroups = baseGroups.slice(0, 6);
    let r = renderHook({ ...propsAll, groups: shortGroups });
    r.retryOlder();
    assert.equal(pendingRoomReqs.length, 1, '全部成员视图应发起 1 次 loadOlderRoom');
    r = renderHook({ ...propsAll, groups: shortGroups });
    assert.equal(r.fetchingOlder, true);

    // 2) 请求仍在途时切换到「只看负责人」成员筛选（固定 topicKey='activity' 不重挂）
    const propsLead = {
      ...commonProps,
      groups: baseGroups,
      roomSpec: { scope: 'activity', role: 'lead', unreadOnly: false },
      roomProjection: { isActivityRoom: true, role: 'lead', memberKey: L, unreadOnly: false, butlerKey: B, snap: SNAP },
      feedRowCtx: { mode: 'chat', room: { scope: 'activity' }, topicKey: 'activity', butlerKey: B, snap: SNAP },
    };
    r = renderHook(propsLead);
    r = renderHook(propsLead);
    assert.equal(r.fetchingOlder, false, '切筛选后立即解除旧请求的加载中锁死态');
    assert.equal(r.start, 40 - raceMod.FEED_WINDOW, '切筛选后窗口重置为基线窗口');

    // 3) 新视图发起自己的加载请求，随后旧请求回调触发 shouldContinue + resolve('loaded')
    const leadShort = baseGroups.slice(0, 6);
    r = renderHook({ ...propsLead, groups: leadShort });
    r.retryOlder();
    assert.equal(pendingRoomReqs.length, 2, '新视图可立即发起自己的加载请求');

    const stale = pendingRoomReqs[0];
    assert.equal(stale.opts.shouldContinue([mkTurn(L, 1, 'agent', 100)], 1), false, '旧视图的 shouldContinue 检测到代际变化后立即停拉');
    stale.resolve('loaded');
    await Promise.resolve();
    await Promise.resolve();

    r = renderHook({ ...propsLead, groups: baseGroups });
    assert.equal(r.fetchingOlder, true, '旧请求的 finally 不得清掉新视图正在跑的 fetchingOlder');
    assert.equal(r.start, 40 - raceMod.FEED_WINDOW, '旧请求的 then 不得扩大新视图的窗口');

    // 4) 新视图请求落定后恢复正常
    pendingRoomReqs[1].resolve('loaded');
    await Promise.resolve();
    await Promise.resolve();
    r = renderHook({ ...propsLead, groups: baseGroups });
    assert.equal(r.fetchingOlder, false);
  } finally {
    globalThis.window = prevWin;
  }
});

test('FeedAnchor 三候选锚点与 .act-wrap 选择器：协作块/回执可当锚点，顶端动作行并组卸载时自动改用下一行零偏移锚定', () => {
  class FakeComponent {
    constructor(props) { this.props = props; }
  }
  const faMod = loadTsModule('cv/FeedAnchor.tsx', {
    react: { default: { Component: FakeComponent }, Component: FakeComponent },
  });

  class FakeElement {
    constructor(cls, top, height, attrs = {}) {
      this.cls = cls;
      this.top = top;
      this.height = height;
      this.attrs = attrs;
      this.isConnected = true;
    }
    matches(selector) {
      const classes = this.cls.split(/\s+/u).filter(Boolean);
      return selector.split(',').map((s) => s.trim()).some((part) => {
        if (part.startsWith('.')) return classes.includes(part.slice(1));
        if (part === '[data-seq]') return 'data-seq' in this.attrs;
        return false;
      });
    }
    getBoundingClientRect() { return { top: this.top, bottom: this.top + this.height }; }
  }
  const prevHTMLElement = globalThis.HTMLElement;
  globalThis.HTMLElement = FakeElement;
  try {
    const daySep = new FakeElement('daysep', 80, 20);
    const collabWrap = new FakeElement('act-wrap', 100, 44); // 协作块/回执无 data-seq，靠 .act-wrap 命中
    const row2 = new FakeElement('msg', 144, 240, { 'data-seq': '12' });
    const col = { children: [daySep, collabWrap, row2] };
    const feed = {
      firstElementChild: col,
      scrollTop: 0,
      getBoundingClientRect: () => ({ top: 100 }),
    };
    const fs = { current: { follow: false, ownTop: null, lastTop: 0 } };
    const anchor = new faMod.FeedAnchor({
      box: { current: feed },
      fs,
      steady: () => true,
      rows: [],
    });

    const snaps = anchor.getSnapshotBeforeUpdate();
    assert.equal(snaps.length, 2, '跳过非候选 .daysep，采集 .act-wrap 与 [data-seq] 两条候选');
    assert.equal(snaps[0].el, collabWrap, '协作块 .act-wrap 命中为第一候选锚点');

    // 1) 协作块仍在 DOM 中且被上方插入推下 500px 时，直接以协作块补位
    collabWrap.top += 500;
    row2.top += 500;
    anchor.componentDidUpdate(anchor.props, null, snaps);
    assert.equal(feed.scrollTop, 500, '视口顶只有协作块时仍可零偏移锚定');

    // 2) 模拟上方再次插入 1600px，且顶端候选被并组卸载，自动退回下一条仍连接的 row2 精确补齐
    feed.scrollTop = 0;
    collabWrap.top = 100;
    row2.top = 144;
    const snaps2 = anchor.getSnapshotBeforeUpdate();
    collabWrap.isConnected = false;
    row2.top += 1600;
    anchor.componentDidUpdate(anchor.props, null, snaps2);
    assert.equal(feed.scrollTop, 1600, '首候选卸载后由 row2 精确补齐 1600px，零偏移不跳顶');
    assert.equal(fs.current.ownTop, 1600);

    // 源码守卫：不再保留不存在的 .act-row
    const faSrc = readSrc('cv/FeedAnchor.tsx');
    assert.match(faSrc, /const ROW = '\[data-seq\], \.act-wrap, \.act-cl';/u);
    assert.doesNotMatch(faSrc, /\.act-row/u);
  } finally {
    globalThis.HTMLElement = prevHTMLElement;
  }
});

test('mountEarlier 延后、分帧步长队列、按钮直挂与手机首窗高度自适应', async () => {
  const fwPure = loadTsModule('cv/useFeedWindow.ts', {
    react: {
      default: {},
      useCallback: (f) => f,
      useEffect: () => {},
      useLayoutEffect: () => {},
      useMemo: (f) => f(),
      useRef: (v) => ({ current: v }),
      useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
    },
    './feedRows': FR,
    './feedWindow': FW,
    './topicSlot': TS,
    './collab': C,
    './room': R,
  });

  // 1) mountDeferMs 纯函数：支持原生锚定只避开手指按着与回弹，老 WebKit 叠加等惯性停稳 220ms
  assert.equal(fwPure.MOUNT_RETRY_MS, 60);
  assert.equal(fwPure.MOUNT_SETTLE_MS, 220);
  assert.equal(fwPure.mountDeferMs({ touching: true, scrollTop: 200, quietMs: 0, nativeAnchor: true }), 60);
  assert.equal(fwPure.mountDeferMs({ touching: false, scrollTop: -12, quietMs: 500, nativeAnchor: true }), 60);
  assert.equal(fwPure.mountDeferMs({ touching: false, scrollTop: 120, quietMs: 5, nativeAnchor: true }), 0, '支持原生锚定时惯性中照常挂');
  assert.equal(fwPure.mountDeferMs({ touching: false, scrollTop: 120, quietMs: 50, nativeAnchor: false }), 170, '老 WebKit 惯性未满 220ms 须等待余量');
  assert.equal(fwPure.mountDeferMs({ touching: false, scrollTop: 120, quietMs: 215, nativeAnchor: false }), 16, '老 WebKit 剩余不足 16ms 按单帧下限 16ms 等');
  assert.equal(fwPure.mountDeferMs({ touching: false, scrollTop: 120, quietMs: 220, nativeAnchor: false }), 0, '老 WebKit 停稳满 220ms 放行');

  // 2) computePhoneInitialWindow：短对话按约 4 屏扩到本地已取组，长对话保持 8 组，高折叠动态上限守住 15 对话 / 40 组
  const topicCtx = { mode: 'topic', topicKey: SUB, snap: SNAP };
  const baseAt = 1_765_000_000;
  const shortTurns = [];
  for (let i = 0; i < 15; i += 1) {
    shortTurns.push(mkTurn(SUB, i * 2 + 1, 'owner', baseAt + i * 3600, { body: `第 ${i + 1} 件事：看下这个` }));
    shortTurns.push(mkTurn(SUB, i * 2 + 2, 'agent', baseAt + i * 3600 + 20, { body: `好的，第 ${i + 1} 件事已处理完。` }));
  }
  const shortGroups = C.groupTurns(shortTurns);
  const shortWin = FR.computePhoneInitialWindow({ groups: shortGroups, baseWin: 8, clientHeight: 685, ctx: topicCtx });
  assert.ok(shortWin >= 12 && shortWin <= 15, `短对话手机首窗应利用本地已取组扩至约 4 屏，实际 ${shortWin}`);

  const longTurns = [];
  for (let i = 0; i < 15; i += 1) {
    longTurns.push(mkTurn(SUB, i * 2 + 1, 'owner', baseAt + i * 3600, { body: `第 ${i + 1} 件事：${'背景补充说明。'.repeat(10)}` }));
    longTurns.push(mkTurn(SUB, i * 2 + 2, 'agent', baseAt + i * 3600 + 20, { body: `详细回复：${'分点核查结果与上下文。'.repeat(30)}` }));
  }
  const longGroups = C.groupTurns(longTurns);
  assert.equal(FR.computePhoneInitialWindow({ groups: longGroups, baseWin: 8, clientHeight: 685, ctx: topicCtx }), 8, '长对话 8 组已超 4 屏，保持 8 组不加重首屏渲染');

  const leadCtx = { mode: 'chat', room: { lead: { key: L, project: PROJ } }, topicKey: L, butlerKey: B, snap: SNAP };
  const roomShortTurns = [];
  for (let i = 0; i < 20; i += 1) {
    roomShortTurns.push(mkTurn(L, i * 2 + 1, 'owner', baseAt + i * 1800, { body: `问 ${i}` }));
    roomShortTurns.push(mkTurn(L, i * 2 + 2, 'agent', baseAt + i * 1800 + 10, { body: `答 ${i}` }));
  }
  const roomShortWin = FR.computePhoneInitialWindow({ groups: C.groupTurns(roomShortTurns), baseWin: 8, clientHeight: 685, ctx: leadCtx });
  assert.ok(roomShortWin <= FR.PHONE_INIT_MAX_DIALOGS, `手机首窗对话块不得超过 ${FR.PHONE_INIT_MAX_DIALOGS}，实际 ${roomShortWin}`);

  // 3) 真实 useFeedWindow Hook 驱动：验证触摸/回弹延后、老 WebKit 停稳、多步分帧（单帧一步）、队列非空不重发、按钮直挂与切视图清空
  const createHookEnv = ({ nativeAnchor, feedWins = null, distanceFn = null }) => {
    let now = 0;
    let timerSeq = 0;
    let rafSeq = 0;
    const timers = new Map();
    const rafs = new Map();
    const pendingTurns = [];
    const slots = [];
    const effects = [];
    const layoutEffects = [];
    let cursor = 0;
    const depsChanged = (a, b) => !a || !b || a.length !== b.length || a.some((v, i) => !Object.is(v, b[i]));
    const fakeReact = {
      default: {},
      useState(init) {
        const idx = cursor++;
        if (idx >= slots.length) slots.push(typeof init === 'function' ? init() : init);
        return [slots[idx], (v) => { slots[idx] = typeof v === 'function' ? v(slots[idx]) : v; }];
      },
      useRef(init) {
        const idx = cursor++;
        if (idx >= slots.length) slots.push({ current: init });
        return slots[idx];
      },
      useCallback(fn, deps) {
        const idx = cursor++;
        if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { fn, deps };
        return slots[idx].fn;
      },
      useMemo(fn, deps) {
        const idx = cursor++;
        if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { val: fn(), deps };
        return slots[idx].val;
      },
      useEffect(fn, deps) {
        const idx = cursor++;
        const prev = slots[idx];
        if (!prev || depsChanged(prev.deps, deps)) {
          slots[idx] = { deps, cleanup: prev?.cleanup };
          effects.push({ idx, fn });
        }
      },
      useLayoutEffect(fn, deps) {
        const idx = cursor++;
        const prev = slots[idx];
        if (!prev || depsChanged(prev.deps, deps)) {
          slots[idx] = { deps, cleanup: prev?.cleanup };
          layoutEffects.push({ idx, fn });
        }
      },
    };
    const prevWin = globalThis.window;
    const prevCss = globalThis.CSS;
    globalThis.CSS = { supports: () => nativeAnchor };
    globalThis.window = {
      setTimeout: (fn, ms = 0) => {
        const id = ++timerSeq;
        timers.set(id, { at: now + ms, fn });
        return id;
      },
      clearTimeout: (id) => { timers.delete(id); },
      requestAnimationFrame: (fn) => {
        const id = ++rafSeq;
        rafs.set(id, fn);
        return id;
      },
      cancelAnimationFrame: (id) => { rafs.delete(id); },
    };
    const mod = loadTsModule('cv/useFeedWindow.ts', {
      react: fakeReact,
      '@client/src/api/workbench': { ROOM_PAGE: 200, ROOM_PAGE_PHONE: 80, TURNS_PAGE: 140, TURNS_PAGE_PHONE: 60 },
      '@client/src/hooks/use-workbench': {
        loadOlderRoom: async () => 'empty',
        loadOlderTurns: (_qc, _k, _until, opts) => new Promise((resolve) => {
          pendingTurns.push({ opts, resolve });
        }),
        turnsKey: (k) => ['turns', k],
      },
      '@client/src/lib/conv-store': feedWins
        ? { getFeedWin: (k) => feedWins.get(k), getScroll: () => undefined, setFeedWin: (k, n) => { feedWins.set(k, n); } }
        : { getFeedWin: () => 8, getScroll: () => undefined, setFeedWin: () => {} },
      './PaneContext': { usePaneNavigate: () => () => {} },
      './scrollFollow': { NEAR_BOTTOM: 80, distance: distanceFn ?? (() => 500), unfollow: (x) => x },
      './feedWindow': FW,
      './unread': { lineBefore: () => -1 },
      './room': R,
      './feedRows': FR,
      './topicSlot': TS,
      './collab': C,
    });
    const render = (props) => {
      cursor = 0;
      effects.length = 0;
      layoutEffects.length = 0;
      const out = mod.useFeedWindow(props);
      for (const eff of layoutEffects.splice(0)) {
        if (typeof slots[eff.idx].cleanup === 'function') slots[eff.idx].cleanup();
        slots[eff.idx].cleanup = eff.fn();
      }
      for (const eff of effects.splice(0)) {
        if (typeof slots[eff.idx].cleanup === 'function') slots[eff.idx].cleanup();
        slots[eff.idx].cleanup = eff.fn();
      }
      return out;
    };
    const unmount = () => {
      for (const s of slots) {
        if (s && typeof s.cleanup === 'function') s.cleanup();
      }
    };
    const tickTimers = (delta) => {
      const end = now + delta;
      for (;;) {
        const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at || a[0] - b[0]);
        if (!due.length) break;
        const [id, entry] = due[0];
        timers.delete(id);
        now = entry.at;
        entry.fn();
      }
      now = end;
    };
    const flushOneFrame = () => {
      const batch = [...rafs.entries()];
      rafs.clear();
      for (const [, fn] of batch) fn();
    };
    const cleanup = () => {
      unmount();
      globalThis.window = prevWin;
      if (prevCss === undefined) delete globalThis.CSS;
      else globalThis.CSS = prevCss;
    };
    return { mod, render, unmount, tickTimers, flushOneFrame, timers, rafs, pendingTurns, cleanup };
  };

  const gOf = (id, short = false) => ({
    owner: [mkTurn(SUB, id * 2 + 1, 'owner', 1000 + id * 60, { body: short ? `问${id}` : `问题 ${id}` })],
    agent: mkTurn(SUB, id * 2 + 2, 'agent', 1020 + id * 60, { body: short ? `答${id}` : `回答 ${id}：${'展开说明。'.repeat(18)}` }),
    n: 1,
  });

  // 3a) 支持原生锚定：手指按着 & 回弹延后，松手后惯性里立刻挂；队列非空时不重复起续载
  {
    const env = createHookEnv({ nativeAnchor: true });
    try {
      const groups = Array.from({ length: 40 }, (_, i) => gOf(i));
      const box = { current: { scrollTop: 100, scrollHeight: 4000, clientHeight: 685, closest: () => null } };
      const touching = { current: true };
      let quietMs = 0;
      const props = {
        topicKey: SUB,
        desktop: false,
        groups,
        hall: false,
        anchor: null,
        roomTurns: [],
        room: undefined,
        roomProject: null,
        feedRowCtx: topicCtx,
        older: true,
        qc: {},
        box,
        fs: { current: { follow: false, homing: false, ownTop: null, lastTop: 100 } },
        scrollCause: { current: 'user' },
        touching,
        quietFor: () => quietMs,
        restored: { current: true },
        hold: false,
        loaded: true,
        paneActive: true,
        turns: [],
        location: { key: 'k1', pathname: `/topics/${SUB}`, search: '', hash: '' },
        syncLatest: () => {},
        setHl: () => {},
      };
      let r = env.render(props);
      assert.equal(r.start, 32, '初始 40 组显示末尾 8 组');

      // 手指按着滚进预载区 -> 延后挂载，窗口不动
      r.onFeedScroll();
      r = env.render(props);
      assert.equal(r.start, 32, '手指按着期间不得立即挂载');
      // 队列非空时再次触发 onFeedScroll 不重复入队
      r.onFeedScroll();
      env.tickTimers(120);
      r = env.render(props);
      assert.equal(r.start, 32, '手指仍按着，经过 2 次 60ms 复查仍不挂');

      // 松手但处于顶部回弹（scrollTop < 0）：继续延后
      touching.current = false;
      quietMs = 10;
      box.current.scrollTop = -15;
      env.tickTimers(60);
      r = env.render(props);
      assert.equal(r.start, 32, 'scrollTop < 0 回弹期不得挂载');

      // 回弹结束（scrollTop >= 0），即便惯性还在走（quietMs=10）也立即挂出 1 步（15 组）
      box.current.scrollTop = 20;
      env.tickTimers(60);
      r = env.render(props);
      assert.equal(r.start, 17, '支持原生锚定时松手且结束回弹即挂出 15 组（32 -> 17），无需等惯性 220ms');
      // 模拟 FeedAnchor 补位后 scrollTop 离开预载区，再推进下一帧：确认之前二次 onFeedScroll 未把第二步压进队列
      box.current.scrollTop = 1800;
      env.flushOneFrame();
      r = env.render(props);
      assert.equal(r.start, 17, '队列非空拦住重复续载，不会多挂第二步');
    } finally {
      env.cleanup();
    }
  }

  // 3b) 不支持原生锚定的老 WebKit：松手后惯性未停满 220ms 须继续延后，停稳满 220ms 才挂
  {
    const env = createHookEnv({ nativeAnchor: false });
    try {
      const groups = Array.from({ length: 40 }, (_, i) => gOf(i));
      const box = { current: { scrollTop: 80, scrollHeight: 4000, clientHeight: 685, closest: () => null } };
      const touching = { current: false };
      let quietMs = 40;
      const props = {
        topicKey: SUB,
        desktop: false,
        groups,
        hall: false,
        anchor: null,
        roomTurns: [],
        room: undefined,
        roomProject: null,
        feedRowCtx: topicCtx,
        older: true,
        qc: {},
        box,
        fs: { current: { follow: false, homing: false, ownTop: null, lastTop: 80 } },
        scrollCause: { current: 'user' },
        touching,
        quietFor: () => quietMs,
        restored: { current: true },
        hold: false,
        loaded: true,
        paneActive: true,
        turns: [],
        location: { key: 'k2', pathname: `/topics/${SUB}`, search: '', hash: '' },
        syncLatest: () => {},
        setHl: () => {},
      };
      let r = env.render(props);
      r.onFeedScroll();
      r = env.render(props);
      assert.equal(r.start, 32, '老 WebKit 惯性仅静默 40ms 时延后挂载');

      // 180ms 后若仍刚滚过（quietMs=100 < 220），继续延后
      quietMs = 100;
      env.tickTimers(180);
      r = env.render(props);
      assert.equal(r.start, 32, '老 WebKit 惯性未满 220ms 继续等待');

      // 惯性彻底停稳（quietMs >= 220），下一轮定时器触发挂载
      quietMs = 240;
      env.tickTimers(120);
      r = env.render(props);
      assert.equal(r.start, 17, '老 WebKit 停稳满 220ms 后挂载 15 组');
    } finally {
      env.cleanup();
    }
  }

  // 3c) 攒下两步分帧挂（单帧最多一步）+ 点按钮立即挂 + 切视图清空队列
  {
    const env = createHookEnv({ nativeAnchor: true });
    try {
      // 本地仅剩 2 组极短尾巴（start=2，localEnough=false）-> 触发本地扩 2 组并直通网络请求
      let groups = Array.from({ length: 10 }, (_, i) => gOf(i + 50, true));
      const box = { current: { scrollTop: 50, scrollHeight: 1600, clientHeight: 685, closest: () => null } };
      const touching = { current: true };
      const makeProps = (topicKey, curGroups) => ({
        topicKey,
        desktop: false,
        groups: curGroups,
        hall: false,
        anchor: null,
        roomTurns: [],
        room: undefined,
        roomProject: null,
        feedRowCtx: topicCtx,
        older: true,
        qc: {},
        box,
        fs: { current: { follow: false, homing: false, ownTop: null, lastTop: 50 } },
        scrollCause: { current: 'user' },
        touching,
        quietFor: () => (touching.current ? 0 : 100),
        restored: { current: true },
        hold: false,
        loaded: true,
        paneActive: true,
        turns: [],
        location: { key: 'k3', pathname: `/topics/${topicKey}`, search: '', hash: '' },
        syncLatest: () => {},
        setHl: () => {},
      });
      let r = env.render(makeProps(SUB, groups));
      assert.equal(r.start, 2);

      // 手指按着时触发：本地 2 组入队，且网络请求仍提前发出
      r.onFeedScroll();
      assert.equal(env.pendingTurns.length, 1, '手指按着延后挂载时，网络请求仍照常提前发出');

      // 网络返回 30 组重型对话（单帧上限 15 组）：此时队列攒下 [2, 15] 两步
      const fetchedTurns = [];
      for (let i = 0; i < 30; i += 1) {
        fetchedTurns.push(mkTurn(SUB, i * 2 + 1, 'owner', 100 + i * 60, { body: `旧问 ${i}` }));
        fetchedTurns.push(mkTurn(SUB, i * 2 + 2, 'agent', 120 + i * 60, { body: `旧答 ${i}：${'详述。'.repeat(20)}` }));
      }
      const prepended = C.groupTurns(fetchedTurns);
      groups = [...prepended, ...groups];
      env.pendingTurns[0].opts.shouldContinue(fetchedTurns, 1);
      r = env.render(makeProps(SUB, groups)); // groups 从 10 变 40，纯头插 30 组 -> start=32
      assert.equal(r.start, 32);
      env.pendingTurns[0].resolve('loaded');
      await Promise.resolve();
      await Promise.resolve();
      r = env.render(makeProps(SUB, groups));
      assert.equal(r.start, 32, '网络回填时手指仍按着，两步均暂存队列不挂载');

      // 松手：第 1 帧只挂第一步（+2 组，start 32 -> 30），绝不把两步合并成 +17 同帧挂
      touching.current = false;
      env.tickTimers(60);
      r = env.render(makeProps(SUB, groups));
      assert.equal(r.start, 30, '松手后第 1 帧只挂第一步（2 组），守住单帧上限');

      // 第 2 帧（rAF）：再挂第二步（+15 组，start 30 -> 15）
      env.flushOneFrame();
      r = env.render(makeProps(SUB, groups));
      assert.equal(r.start, 15, '下一帧再挂队列第二步（15 组）');

      // 点手动按钮（retryOlder）：即便手指按着且处于回弹（scrollTop < 0），立即挂载不等定时器
      touching.current = true;
      box.current.scrollTop = -20;
      env.flushOneFrame(); // 释放上一帧的 mountRaf
      r.retryOlder();
      r = env.render(makeProps(SUB, groups));
      assert.equal(r.start, 0, '手动点按钮立即挂载，不受触摸或回弹延后阻塞');

      // 切视图时清空未消费的挂载队列与定时器
      const otherGroups = Array.from({ length: 40 }, (_, i) => gOf(i + 200));
      box.current.scrollTop = 50;
      r = env.render(makeProps('sub-a', otherGroups));
      r = env.render(makeProps('sub-a', otherGroups));
      assert.equal(r.start, 32);
      r.onFeedScroll(); // 手指按着，入队并起定时器
      assert.ok(env.timers.size > 0, '切视图前存在延后挂载定时器');
      r = env.render(makeProps('sub-b', otherGroups));
      r = env.render(makeProps('sub-b', otherGroups));
      assert.equal(env.timers.size, 0, '切视图后立刻清空挂起定时器与队列');
      touching.current = false;
      box.current.scrollTop = 1800;
      env.tickTimers(300);
      env.flushOneFrame();
      r = env.render(makeProps('sub-b', otherGroups));
      assert.equal(r.start, 32, '旧视图队列不得污染新视图窗口');

      // 卸载时清空挂起定时器
      touching.current = true;
      box.current.scrollTop = 50;
      r.onFeedScroll();
      assert.ok(env.timers.size > 0, '卸载前存在延后挂载定时器');
      env.unmount();
      assert.equal(env.timers.size, 0, '卸载后立刻清空延后挂载定时器');
    } finally {
      env.cleanup();
    }
  }

  // 3d) 手机首窗按高度扩开记进窗口记忆（防刷新偏位）、扩开避开触摸与回弹、超过 16 组时停底 4 秒不被回底裁剪
  {
    const feedWins = new Map();
    const env = createHookEnv({
      nativeAnchor: true,
      feedWins,
      distanceFn: (m) => Math.max(0, m.height - m.top - m.client),
    });
    try {
      // 3d-1) 短对话首窗扩开到 15 组：触摸中延后，松手后扩开并写入 getFeedWin(topicKey) === 15
      const touching = { current: true };
      const box = {
        current: {
          scrollTop: 2200,
          scrollHeight: 3000,
          clientHeight: 685,
          closest: () => null,
          getBoundingClientRect: () => ({ top: 0 }),
          querySelectorAll: () => [],
        },
      };
      const basePhoneProps = (topicKey, curGroups) => ({
        topicKey,
        desktop: false,
        groups: curGroups,
        hall: false,
        anchor: null,
        roomTurns: [],
        room: undefined,
        roomProject: null,
        feedRowCtx: { mode: 'topic', topicKey, snap: SNAP },
        older: true,
        qc: {},
        box,
        fs: { current: { follow: true, homing: false, ownTop: null, lastTop: 2200 } },
        scrollCause: { current: 'other' },
        touching,
        quietFor: () => (touching.current ? 0 : 2000),
        restored: { current: true },
        hold: false,
        loaded: true,
        paneActive: true,
        turns: [],
        location: { key: 'k4', pathname: `/topics/${topicKey}`, search: '', hash: '' },
        syncLatest: () => {},
        setHl: () => {},
      });
      let r = env.render(basePhoneProps('short-topic', shortGroups));
      assert.equal(r.start, 11, '首帧轻绘仅画 4 组（15 - 4 = 11）');
      env.flushOneFrame(); // 此时手指仍按着，首窗扩开须延后
      r = env.render(basePhoneProps('short-topic', shortGroups));
      assert.equal(r.start, 11, '手指按着期间首窗不得立即扩开');
      assert.equal(feedWins.get('short-topic'), undefined, '未扩开前不写窗口记忆');

      // 顶部回弹（scrollTop < 0）继续延后
      touching.current = false;
      box.current.scrollTop = -10;
      env.tickTimers(60);
      r = env.render(basePhoneProps('short-topic', shortGroups));
      assert.equal(r.start, 11, '顶部回弹期首窗扩开继续延后');

      // 回弹结束后松手：扩到 15 组并写入窗口记忆
      box.current.scrollTop = 2200;
      env.tickTimers(60);
      r = env.render(basePhoneProps('short-topic', shortGroups));
      assert.equal(r.start, 0, '松手且结束回弹后首窗扩开至全部 15 组');
      assert.equal(feedWins.get('short-topic'), shortWin, '手机首窗扩开大于基线 8 时须写入窗口记忆 getFeedWin(topicKey)');

      // 3d-2) 短对话夹系统事件首窗 20 组（> 16）：停在底部 4 秒不被回底裁剪收回
      const mixedTurns = [];
      for (let i = 0; i < 10; i += 1) {
        const at = baseAt + i * 3600;
        mixedTurns.push(mkTurn('mixed-topic', i * 3 + 1, 'owner', at, { body: `第 ${i + 1} 件事：看下` }));
        mixedTurns.push(mkTurn('mixed-topic', i * 3 + 2, 'agent', at + 20, { body: '好的，处理完了。' }));
        mixedTurns.push(mkTurn('mixed-topic', i * 3 + 3, 'event', at + 120, { body: `系统动态 ${i + 1}` }));
      }
      const mixedGroups = C.groupTurns(mixedTurns);
      assert.equal(mixedGroups.length, 20);
      const mixedProps = basePhoneProps('mixed-topic', mixedGroups);
      box.current.scrollTop = 2315;
      box.current.scrollHeight = 3000;
      r = env.render(mixedProps);
      r = env.render(mixedProps);
      env.flushOneFrame();
      r = env.render(mixedProps);
      assert.equal(r.start, 0, '短对话夹系统事件首窗扩开到 20 组');
      assert.equal(feedWins.get('mixed-topic'), 20, '20 组首窗写入窗口记忆');
      r.onFeedScroll(); // 停在底部触发回底裁剪检查
      env.tickTimers(4000);
      r = env.render(mixedProps);
      assert.equal(r.start, 0, '首窗 20 组对齐裁剪基线后，停底 4 秒不被回底裁剪收回');
    } finally {
      env.cleanup();
    }
  }

  // 3e) 长对话手机首窗仅扩到基线 8 组时，不额外写窗口记忆（保持次日重进首帧 4 组轻绘）
  {
    const feedWins = new Map();
    const env = createHookEnv({ nativeAnchor: true, feedWins });
    try {
      const box = { current: { scrollTop: 3000, scrollHeight: 4000, clientHeight: 685, closest: () => null } };
      const props = {
        topicKey: 'long-topic',
        desktop: false,
        groups: longGroups,
        hall: false,
        anchor: null,
        roomTurns: [],
        room: undefined,
        roomProject: null,
        feedRowCtx: { mode: 'topic', topicKey: 'long-topic', snap: SNAP },
        older: true,
        qc: {},
        box,
        fs: { current: { follow: true, homing: false, ownTop: null, lastTop: 3000 } },
        scrollCause: { current: 'other' },
        touching: { current: false },
        quietFor: () => 2000,
        restored: { current: true },
        hold: false,
        loaded: true,
        paneActive: true,
        turns: [],
        location: { key: 'k5', pathname: '/topics/long-topic', search: '', hash: '' },
        syncLatest: () => {},
        setHl: () => {},
      };
      let r = env.render(props);
      assert.equal(r.start, 11);
      env.flushOneFrame();
      r = env.render(props);
      assert.equal(r.start, 7, '长对话首窗仍守 8 组（15 - 8 = 7）');
      assert.equal(feedWins.get('long-topic'), undefined, '未超出基线 8 组时不写窗口记忆');
    } finally {
      env.cleanup();
    }
  }
});

test('useFeedScroll touching 复位保护：目标在页静止按住 3 秒保持为真、目标卸载满 2 秒及 window 级结束/失焦/切后台自动复位', () => {
  let now = 0;
  let timerSeq = 0;
  const timers = new Map();
  const winListeners = new Map();
  const docListeners = new Map();
  const addL = (map, type, fn) => {
    if (!map.has(type)) map.set(type, new Set());
    map.get(type).add(fn);
  };
  const delL = (map, type, fn) => { map.get(type)?.delete(fn); };
  const emit = (map, type, ev = {}) => { for (const fn of [...(map.get(type) ?? [])]) fn(ev); };

  const slots = [];
  const effects = [];
  let cursor = 0;
  const depsChanged = (a, b) => !a || !b || a.length !== b.length || a.some((v, i) => !Object.is(v, b[i]));
  const fakeReact = {
    default: {},
    useState(init) {
      const idx = cursor++;
      if (idx >= slots.length) slots.push(typeof init === 'function' ? init() : init);
      return [slots[idx], (v) => { slots[idx] = typeof v === 'function' ? v(slots[idx]) : v; }];
    },
    useRef(init) {
      const idx = cursor++;
      if (idx >= slots.length) slots.push({ current: init });
      return slots[idx];
    },
    useCallback(fn, deps) {
      const idx = cursor++;
      if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { fn, deps };
      return slots[idx].fn;
    },
    useMemo(fn, deps) {
      const idx = cursor++;
      if (idx >= slots.length || depsChanged(slots[idx].deps, deps)) slots[idx] = { val: fn(), deps };
      return slots[idx].val;
    },
    useEffect(fn, deps) {
      const idx = cursor++;
      const prev = slots[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        slots[idx] = { deps, cleanup: prev?.cleanup };
        effects.push({ idx, fn });
      }
    },
    useLayoutEffect() {},
  };

  const prevWin = globalThis.window;
  const prevDoc = globalThis.document;
  globalThis.window = {
    setTimeout: (fn, ms = 0) => {
      const id = ++timerSeq;
      timers.set(id, { at: now + ms, fn });
      return id;
    },
    clearTimeout: (id) => { timers.delete(id); },
    requestAnimationFrame: () => 1,
    cancelAnimationFrame: () => {},
    addEventListener: (type, fn) => addL(winListeners, type, fn),
    removeEventListener: (type, fn) => delL(winListeners, type, fn),
    matchMedia: () => ({ matches: false }),
  };
  globalThis.document = {
    hidden: false,
    addEventListener: (type, fn) => addL(docListeners, type, fn),
    removeEventListener: (type, fn) => delL(docListeners, type, fn),
  };
  const tickTimers = (delta) => {
    const end = now + delta;
    for (;;) {
      const due = [...timers.entries()].filter(([, t]) => t.at <= end).sort((a, b) => a[1].at - b[1].at || a[0] - b[0]);
      if (!due.length) break;
      const [id, entry] = due[0];
      timers.delete(id);
      now = entry.at;
      entry.fn();
    }
    now = end;
  };
  try {
    const scrollMod = loadTsModule('cv/useFeedScroll.ts', {
      react: fakeReact,
      '@tanstack/react-query': { useQueryClient: () => ({}) },
      '@client/src/lib/idle': { perFrame: (fn) => Object.assign(() => fn(), { cancel: () => {} }) },
      '@client/src/lib/keepAlive': { usePaneActive: () => true },
      './PaneContext': { usePaneFocused: () => true },
      '@client/src/lib/conv-store': { flushScroll: () => {}, getScroll: () => undefined, setScroll: () => {} },
      '@client/src/api/workbench': { flushRoomReadKeepalive: () => {}, putRoomRead: async () => {} },
      './scrollFollow': {
        start: (follow, top = 0) => ({ follow, homing: false, ownTop: null, lastTop: top }),
        shouldAdvanceReadCursor: () => true,
        touchDir: () => null,
        NEAR_BOTTOM: 80,
        SETTLE_MS: 150,
        distance: () => 0,
        followPull: () => 'skip',
        showLatest: () => false,
      },
      './unread': {
        registerRoomReadTransport: () => {},
        roomReadKeyOf: () => null,
        mergeReadMark: () => null,
        loadRoomMark: () => null,
        unreadOf: () => ({ first: -1, n: 0 }),
        lineBefore: () => -1,
        stageOf: () => 'none',
      },
      './ConvBits': { usePageVisible: () => true },
    });

    assert.equal(scrollMod.TOUCH_STALE_MS, 2000);
    cursor = 0;
    const out = scrollMod.useFeedScroll({
      topicKey: SUB,
      mode: 'topic',
      desktop: false,
      hold: false,
      loaded: true,
      turns: [],
      question: null,
      running: false,
      room: undefined,
      butler: false,
      roomTurns: [],
      rq: { isFetchedAfterMount: false },
      errorNoData: false,
    });
    for (const eff of effects.splice(0)) slots[eff.idx].cleanup = eff.fn();

    // 1) 持续慢拖（每 1000ms 有 touchmove）不断续期，满 3500ms 仍保持 touching=true
    const liveTarget = { isConnected: true };
    out.onTouchStart({ target: liveTarget, touches: [{ clientY: 400 }] });
    assert.equal(out.touching.current, true);
    for (let i = 1; i <= 3; i += 1) {
      tickTimers(1000);
      out.onTouchMove({ touches: [{ clientY: 400 + i }] });
      assert.equal(out.touching.current, true, `持续拖动第 ${i} 秒 touching 保持为真`);
    }
    out.onTouchEnd({ touches: [] });
    assert.equal(out.touching.current, false, '正常松手立即复位 touching');

    // 2a) 手指静止按住且目标元素仍在 DOM（isConnected=true）：3 秒无 touchmove 仍保持 touching=true
    const stillTarget = { isConnected: true };
    out.onTouchStart({ target: stillTarget, touches: [{ clientY: 400 }] });
    assert.equal(out.touching.current, true);
    tickTimers(2000);
    assert.equal(out.touching.current, true, '目标元素仍在页面上，满 2000ms 无 touchmove 不得误判松手');
    tickTimers(1000);
    assert.equal(out.touching.current, true, '目标元素仍在页面上，静止按住 3000ms 无 touchmove 仍保持 touching=true');
    out.onTouchEnd({ touches: [] });
    assert.equal(out.touching.current, false, '静止按住 3 秒后正常松手立即复位');

    // 2b) 按下的目标元素中途卸载（isConnected=false）吞掉 touchend：满 2000ms 后自动复位
    const detachedTarget = { isConnected: true };
    out.onTouchStart({ target: detachedTarget, touches: [{ clientY: 400 }] });
    assert.equal(out.touching.current, true);
    detachedTarget.isConnected = false;
    tickTimers(1999);
    assert.equal(out.touching.current, true, '元素卸载后未满 2000ms 仍保持触摸态保护');
    tickTimers(1);
    assert.equal(out.touching.current, false, '元素卸载（isConnected=false）满 2000ms 后自动复位 touching');

    // 3) window 级捕获 touchend / blur / 切后台立即复位
    out.onTouchStart({ target: { isConnected: true }, touches: [{ clientY: 300 }] });
    assert.equal(out.touching.current, true);
    emit(winListeners, 'touchend', { touches: [] });
    assert.equal(out.touching.current, false, 'window touchend 立即复位');

    out.onTouchStart({ target: { isConnected: true }, touches: [{ clientY: 300 }] });
    emit(winListeners, 'blur');
    assert.equal(out.touching.current, false, 'window blur 立即复位');

    out.onTouchStart({ target: { isConnected: true }, touches: [{ clientY: 300 }] });
    globalThis.document.hidden = true;
    emit(docListeners, 'visibilitychange');
    assert.equal(out.touching.current, false, '页面隐藏（visibilitychange）立即复位');

    // 卸载清理所有全局监听与定时器
    for (const s of slots) if (s && typeof s.cleanup === 'function') s.cleanup();
    assert.equal(timers.size, 0);
    assert.equal(winListeners.get('touchend')?.size ?? 0, 0);
    assert.equal(winListeners.get('blur')?.size ?? 0, 0);
  } finally {
    globalThis.window = prevWin;
    if (prevDoc === undefined) delete globalThis.document;
    else globalThis.document = prevDoc;
  }
});

test('useFeedWindow 接线防线：防 grow 死锁、超时兜底唤醒、本地残余直通与筛选切换代际隔离', () => {
  const fw = readSrc('cv/useFeedWindow.ts');
  assert.match(fw, /computeLocalEarlierStep\(/u, '本地扩窗须按折后可见内容跨越折叠动态');
  assert.match(fw, /computePhoneInitialWindow\(/u, '手机首帧后按高度调整本地展示窗口，不增首屏请求');
  assert.match(fw, /if \(!desktopRef\.current && target > FEED_WINDOW_PHONE\) \{\s*setWin\(/u, '手机首窗扩开超基线时记进窗口记忆防刷新偏位');
  assert.match(fw, /const initWinRef = useRef<number>\(0\);/u, '按视图记录手机首窗目标以对齐回底裁剪基线');
  assert.match(fw, /touching: React\.MutableRefObject<boolean>;/u, 'touching 为必传参数，不为测试放宽接口');
  assert.ok(fw.indexOf('const paneActiveRef =') < fw.indexOf('const flushMount ='), 'paneActiveRef 须声明在 flushMount 之前');
  assert.ok(fw.indexOf('const quietForRef =') < fw.indexOf('const flushMount ='), 'quietForRef 须声明在 flushMount 之前');
  assert.match(fw, /autoLoadTopPx\(/u, '自动续载触发与清零均走统一的 autoLoadTopPx');
  assert.match(fw, /mountEarlier\(/u, '本地扩窗与网络回填均走 mountEarlier 统一避开触摸/回弹并分帧挂载');
  assert.match(fw, /mountDeferMs\(/u, '挂载延后时机走纯函数 mountDeferMs');
  assert.match(fw, /if \(grow\.current === null \|\| fetchingOlderRef\.current\) return;/u, '在途拉取期间不得提前清掉 grow，完成后当帧消费');
  assert.match(fw, /\}, \[firstShown, groups\.length, fetchingOlder, clearGrow\]\);/u, 'fetchingOlder 落定后同步释放 grow，避免 firstShown 未变导致死锁');
  assert.match(fw, /grow\.current = null;\s*window\.requestAnimationFrame\(\(\) => checkAutoLoadRef\.current\(\)\);/u, '安全超时释放 grow 后兜底唤醒一次自动续载检查');
  assert.doesNotMatch(fw, /if \(status === 'loaded'\) \{\s*const e:/u, '网络回填后不再在 .then 里重复 armGrow 造成死锁');
  assert.doesNotMatch(fw, /phoneHeavyDialogs/u, '删去不生效的 phoneHeavyDialogs 死分支，统一由头插区分 + computeFetchedExpandStep 生效');
  assert.match(fw, /if \(reqGenRef\.current !== myGen\) return;/u, '旧视图在途请求回调须按代际号丢弃，防切筛选后污染新视图');
  assert.match(fw, /\}, \[viewScopeId, clearGrow, cancelTrim, cancelMount\]\);/u, '全部动态切换成员或未读筛选须重置在途态、错误态、挂载队列与自动连拉预算');
  assert.match(readSrc('cv/useFeedScroll.ts'), /return \{[^}]*\btouching,/u, 'useFeedScroll 须直接导出手指按着状态 ref');
  assert.match(readSrc('cv/Conversation.tsx'), /useFeedWindow\(\{[^}]*\btouching,/u, 'Conversation 须把 touching ref 传给 useFeedWindow');
});
