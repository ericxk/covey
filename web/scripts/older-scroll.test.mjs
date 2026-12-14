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

test('顶部预载距离 autoLoadTopPx：贴底保持 280px 守首屏与回底裁剪，主动上翻桌面约 1 屏、手机约 0.75 屏且严格低于裁剪安全底线', () => {
  // 贴底态与未传 follow 时保持 280px
  assert.equal(TS.autoLoadTopPx(900, { desktop: true, follow: true }), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(700, { desktop: false, follow: true }), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(900), TS.AUTO_LOAD_TOP_PX);
  assert.equal(TS.autoLoadTopPx(0, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_PX);

  // 主动上翻：桌面按 ~1 屏（720..1200），手机按 ~0.75 屏（420..680）
  assert.equal(TS.autoLoadTopPx(900, { desktop: true, follow: false }), 900);
  assert.equal(TS.autoLoadTopPx(1400, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_MAX_DESKTOP);
  assert.equal(TS.autoLoadTopPx(680, { desktop: true, follow: false }), TS.AUTO_LOAD_TOP_MIN_DESKTOP);
  assert.equal(TS.autoLoadTopPx(844, { desktop: false, follow: false }), 633);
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

  // 场景 2：100 组全是重型对话，手机端应守住单次最多 14 个 dialog 块（但不低于 baseStep）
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
});

test('FeedAnchor 三候选锚点：顶端单条动作行向上并入动态组被卸载时，自动改用下一条仍连接行零偏移锚定', () => {
  class FakeComponent {
    constructor(props) { this.props = props; }
  }
  const faMod = loadTsModule('cv/FeedAnchor.tsx', {
    react: { default: { Component: FakeComponent }, Component: FakeComponent },
  });

  class FakeElement {
    constructor(cls, top, height) {
      this.cls = cls;
      this.top = top;
      this.height = height;
      this.isConnected = true;
    }
    matches() { return true; }
    getBoundingClientRect() { return { top: this.top, bottom: this.top + this.height }; }
  }
  const prevHTMLElement = globalThis.HTMLElement;
  globalThis.HTMLElement = FakeElement;
  try {
    const row1 = new FakeElement('act-row', 100, 44); // 顶端单条动作行，重画后会被并入动态组卸载
    const row2 = new FakeElement('msg', 144, 240);    // 紧挨着下面的对话块，重画后仍在 DOM 中
    const col = { children: [row1, row2] };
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
    assert.equal(snaps.length, 2);

    // 模拟上方插入 1600px 历史内容，且 row1 因并入动态组被卸载、row2 下移 1600px
    row1.isConnected = false;
    row2.top += 1600;
    anchor.componentDidUpdate(anchor.props, null, snaps);
    assert.equal(feed.scrollTop, 1600, 'row1 卸载后由 row2 精确补齐 1600px，零偏移不跳顶');
    assert.equal(fs.current.ownTop, 1600);
  } finally {
    globalThis.HTMLElement = prevHTMLElement;
  }
});

test('useFeedWindow 接线防线：防 grow 死锁、超时兜底唤醒与本地残余直通网络补拉', () => {
  const fw = readSrc('cv/useFeedWindow.ts');
  assert.match(fw, /computeLocalEarlierStep\(/u, '本地扩窗须按折后可见内容跨越折叠动态');
  assert.match(fw, /autoLoadTopPx\(/u, '自动续载触发与清零均走统一的 autoLoadTopPx');
  assert.match(fw, /if \(grow\.current === null \|\| fetchingOlderRef\.current\) return;/u, '在途拉取期间不得提前清掉 grow，完成后当帧消费');
  assert.match(fw, /\}, \[firstShown, groups\.length, fetchingOlder, clearGrow\]\);/u, 'fetchingOlder 落定后同步释放 grow，避免 firstShown 未变导致死锁');
  assert.match(fw, /grow\.current = null;\s*window\.requestAnimationFrame\(\(\) => checkAutoLoadRef\.current\(\)\);/u, '安全超时释放 grow 后兜底唤醒一次自动续载检查');
  assert.doesNotMatch(fw, /if \(status === 'loaded'\) \{\s*const e:/u, '网络回填后不再在 .then 里重复 armGrow 造成死锁');
});
