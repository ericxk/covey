// 负责人对话中间不缺一段：离开很久再回来（查询缓存已回收）、停一夜增量被截断，取回来的最近一页和手里那份接不上时整份换，接得上才并。
// 跑：npm run test:room-gap
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { replaceEqualDeep } from '@tanstack/react-query';
import * as F from '../client/src/cv/feedRows.ts';
import * as P from '../client/src/data/feedPage.ts';
import * as S from '../client/src/data/snapCache.ts';
import { replyRefs } from '../client/src/cv/replyRef.ts';

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../client/src');
const LEAD = 'lead-1';
const KEY = ['room', 'lead', 'p1'];
const row = (seq, role = 'event', extra = {}) => ({
  key: `${LEAD}:${seq}`, topic_key: LEAD, seq, role, status: 'done', body: `第 ${seq} 行`, job_id: null, artifacts: [], room_at: seq * 60, home_room: 'lead:p1', ...extra,
});
const rows = (from, to) => Array.from({ length: to - from + 1 }, (_, i) => row(from + i));
const wire = (turns, extra = {}) => ({ butler_key: 'b', turns, outbox: [], cursor: null, ...extra });
const page = (from, to, extra = {}) => wire(rows(from, to), { cursor: `c${to}`, has_more: from > 1, floor: from * 60, ...extra });
const seqs = (r) => r.turns.map((t) => t.seq).sort((a, b) => a - b);
const whole = (r) => { const s = seqs(r); assert.deepEqual(s, Array.from({ length: s.length }, (_, i) => s[0] + i), `中间缺了一段：${s.join(',')}`); };

/** 真的 useRoomTurns，只把请求、React 和无关模块换成假的；cache 是查询缓存，过了保留时长就由用例删掉 */
function openRoom(boot, answer) {
  const { outputText } = ts.transpileModule(fs.readFileSync(path.join(SRC, 'hooks/use-turns.ts'), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const cache = new Map();
  const asked = [];
  const qc = { getQueryData: (k) => cache.get(JSON.stringify(k)), setQueryData: (k, v) => cache.set(JSON.stringify(k), v) };
  const stubs = {
    react: { useCallback: (f) => f, useEffect: () => {}, useMemo: (f) => f() },
    '@tanstack/react-query': { replaceEqualDeep, useQuery: (o) => o, useQueryClient: () => qc },
    '@client/src/api/workbench': { fetchRoom: async (after, o) => { asked.push(after); return answer(after, o); }, ROOM_FIRST: 40, ROOM_FIRST_PHONE: 40, ROOM_PAGE: 200 },
    '@client/src/data/snapCache': boot,
    '@client/src/data/feedPage': P,
    '@client/src/data/pendingOps': { overlayTurns: (d) => d, pendingOps: { reconcileTurns: () => {}, reconcileRoom: () => {} } },
    '@client/src/lib/keepAlive': { useFrozenExternalStore: () => [], usePaneActive: () => true, usePaneTier: () => 'focused' },
    '@client/src/data/snapshotMerge': { panePollInterval: () => 2000, trackFocusedQueryKey: () => () => {}, UNFOCUSED_POLL_MS: 5000 },
    '@client/src/cv/lib': { isRunningTurn: () => false },
    './use-breakpoint': { useIsDesktop: () => true },
    './query-shared': { POLL_MS: 1000, SLOW_POLL_MS: 2000, KEEP_MS: 1, SNAPSHOT_KEY: ['snapshot'], quietWhenHidden: () => ({}), turnsKey: (k) => ['turns', k], roomKey: () => KEY },
  };
  const mod = { exports: {} };
  new Function('require', 'module', 'exports', outputText)((id) => stubs[id] ?? {}, mod, mod.exports);
  const k = JSON.stringify(KEY);
  return {
    asked,
    leave: () => cache.delete(k),
    /** 下一次轮询隔多久（毫秒）；没有退避时是 2000 */
    wait: () => mod.exports.useRoomTurns(true, 'p1', LEAD, { scope: 'lead' }).refetchInterval({ state: { data: cache.get(k) } }),
    look: async () => {
      const q = mod.exports.useRoomTurns(true, 'p1', LEAD, { scope: 'lead' });
      if (!cache.has(k)) { const first = q.initialData?.(); if (first) cache.set(k, first); }
      cache.set(k, q.structuralSharing(cache.get(k), await q.queryFn()));
      return cache.get(k);
    },
  };
}

/** 真的 snapCache 要的那点浏览器接口（记下时挂写盘的钩子和定时器） */
async function withPage(run) {
  const had = [globalThis.window, globalThis.document];
  globalThis.window = { addEventListener: () => {}, setTimeout: () => 1, clearTimeout: () => {} };
  globalThis.document = { addEventListener: () => {} };
  try {
    await run();
  } finally {
    [globalThis.window, globalThis.document] = had;
  }
}

test('离开负责人页超过保留时长再回来：不拿打开网页时的旧尾巴硬接最近一页，中间的话不丢', async () => {
  let now = 20;
  const tail = wire(rows(1, 10));
  const answer = (after) => (after ? wire(rows(Number(after.slice(1)) + 1, now), { cursor: `c${now}` }) : page(now - 5, now));
  // 冷启动读到的一直是打开网页那一刻的尾巴（第 10 行为止）
  const r = openRoom({ bootRoom: () => ({ at: 1, data: tail }), rememberRoom: () => {} }, answer);
  whole(await r.look());
  now = 60;
  r.leave();
  const back = await r.look();
  whole(back);
  assert.equal(seqs(back).at(-1), 60);
  assert.equal(P.olderRoomBefore(back), 55 * 60, '往上翻从最近一页的起点接着取');
});

test('停一夜回来：服务端说增量被截断，就另取最近一页；接不上整份换，接得上两份都并', async () => {
  let now = 20;
  const answer = (after) => (after ? wire(rows(Math.max(Number(after.slice(1)) + 1, now - 7), now), { cursor: `c${now}`, truncated: now - Number(after.slice(1)) >= 8 }) : page(now - 9, now));
  const r = openRoom({ bootRoom: () => null, rememberRoom: () => {} }, answer);
  await r.look();
  now = 90;
  const back = await r.look();
  whole(back);
  assert.deepEqual([seqs(back)[0], seqs(back).at(-1)], [81, 90]);
  assert.deepEqual(r.asked, [null, 'c20', null], '只在截断时多取一次');
  now = 99;
  const next = await r.look();
  whole(next);
  assert.deepEqual([seqs(next)[0], seqs(next).at(-1)], [81, 99], '接得上：之前那页还留着');
});

test('离开再回来，用的是本页最近取到的那份和它的旧游标：少量新话直接并，多到被截断就另取最近一页', () => withPage(async () => {
  let now = 20;
  const LIMIT = 8;
  const answer = (after) => {
    if (!after) return page(now - 9, now);
    const since = Number(after.slice(1)) + 1;
    return wire(rows(Math.max(since, now - LIMIT + 1), now), { cursor: `c${now}`, ...(now - since + 1 > LIMIT ? { truncated: true } : {}) });
  };
  const r = openRoom({ bootRoom: S.bootRoom, rememberRoom: S.rememberRoom }, answer);
  await r.look();
  now = 25;
  r.leave();
  const soon = await r.look();
  whole(soon);
  assert.deepEqual([seqs(soon)[0], seqs(soon).at(-1)], [11, 25]);
  assert.deepEqual(r.asked, [null, 'c20'], '带着离开前的游标取增量，不整页重取');
  now = 60;
  r.leave();
  const late = await r.look();
  whole(late);
  assert.deepEqual([seqs(late)[0], seqs(late).at(-1)], [51, 60]);
  assert.deepEqual(r.asked, [null, 'c20', 'c25', null]);
  assert.equal(P.olderRoomBefore(late), 51 * 60, '往上翻从最近一页的起点接着取');
}));

test('增量和随后取的那一页之间又来了新话：新到的轮次、新内容、发件和已读都照后取的那一页', async () => {
  const out = (state) => [{ seq: 1, op_id: 'o1', kind: 'say', topic_key: LEAD, state }];
  const old = page(1, 10, { has_more: true });
  const inc = wire([row(15, 'agent', { body: '旧内容' }), row(20)], { truncated: true, last_seq: 20, last_seqs: { [LEAD]: 20 }, outbox: out('pending'), room_read: { key: `${LEAD}:10`, at: 600 } });
  const next = page(10, 21, { last_seq: 21, last_seqs: { [LEAD]: 21 }, outbox: out('done'), room_read: { key: `${LEAD}:20`, at: 1200 } });
  const got = P.mergeRoomCatchUp(old, inc, next, LEAD);
  whole(got);
  assert.deepEqual([seqs(got)[0], seqs(got).at(-1)], [1, 21]);
  assert.equal(got.turns.find((t) => t.seq === 15).body, '第 15 行');
  assert.equal(got.outbox[0].state, 'done');
  assert.deepEqual(got.room_read, { key: `${LEAD}:20`, at: 1200 });
  assert.equal(got.truncated, undefined, '截断只说这一次响应，不留在缓存里');
  // 接不上时也一样：只留后取的那一页，不把增量垫进来
  assert.deepEqual(seqs(P.mergeRoomCatchUp(page(1, 5), inc, next, LEAD)), seqs(next));

  // 走一遍真的轮询：截断的增量回来之后、整页取回来之前，第 41 行到了
  let now = 20;
  const answer = (after) => {
    if (!after) return page(now - 19, now, { last_seqs: { [LEAD]: now } });
    const res = wire(rows(now - 9, now), { cursor: `c${now}`, truncated: true, last_seqs: { [LEAD]: now } });
    now += 1;
    return res;
  };
  const r = openRoom({ bootRoom: () => null, rememberRoom: () => {} }, answer);
  await r.look();
  now = 38;
  const back = await r.look();
  whole(back);
  assert.deepEqual([seqs(back)[0], seqs(back).at(-1)], [1, 39]);
});

test('唯一挨得上的那行正要被删掉：算接不上，整份换，不留缺口', () => {
  const full = { full: true, scopeKey: LEAD };
  const gone = { type: 'turn', key: `${LEAD}:35`, ver: 9 };
  const held = wire([...rows(1, 10), row(35)]);
  assert.deepEqual(seqs(P.mergeRoomInc(held, page(30, 34, { last_seqs: { [LEAD]: 34 } }), full)), [30, 31, 32, 33, 34], '超出水位');
  assert.deepEqual(seqs(P.mergeRoomInc(held, wire([30, 31, 32].map((n) => row(n)), { has_more: true, floor: 1800, deleted: [gone] }), full)), [30, 31, 32], '带墓碑');
  // 墓碑只有增量带：另取的那一页接不接得上，也按删掉以后算
  const inc = wire(rows(40, 60), { truncated: true, deleted: [gone] });
  assert.deepEqual(seqs(P.mergeRoomCatchUp(held, inc, page(33, 60, { turns: rows(36, 60) }), LEAD)), seqs(wire(rows(36, 60))));
});

test('一次批量重推之后，游标重叠的那一分钟里每次都截断：手里都有就不再补取，轮询照常退避；来了新话才补一次、恢复全速', async () => {
  let now = 100;
  let tick = 0;
  // 服务端的游标往前留 60 秒：这一分钟里不管带哪个游标，都把最近重推的行再给一遍
  const answer = (after) => (after ? wire(rows(now - 59, now), { cursor: `t${tick += 1}`, truncated: true }) : page(now - 39, now, { cursor: `t${tick += 1}` }));
  const r = openRoom({ bootRoom: () => null, rememberRoom: () => {} }, answer);
  await r.look();
  assert.equal(r.wait(), 2000);
  const waits = [];
  for (let n = 0; n < 5; n += 1) {
    whole(await r.look());
    waits.push(r.wait());
  }
  assert.equal(r.asked.filter((after) => after === null).length, 1, '比手里那页更早的行翻得到，不为它们补取');
  assert.deepEqual(waits, [2000, 2000, 4000, 6000, 6000], '第一次带回了更早的行，之后内容都一样');
  now = 101;
  const more = await r.look();
  whole(more);
  assert.equal(seqs(more).at(-1), 101);
  assert.equal(r.asked.filter((after) => after === null).length, 2);
  assert.equal(r.wait(), 2000);
  await r.look();
  assert.equal(r.asked.filter((after) => after === null).length, 2);
});

test('最近一页并进手里那份：挨得上、前面没有更早的，都照旧合并；在跑的那一轮不算挨得上', () => {
  const full = { full: true, scopeKey: LEAD };
  assert.deepEqual(seqs(P.mergeRoomInc(wire(rows(1, 30)), page(30, 40), full)), Array.from({ length: 40 }, (_, i) => i + 1));
  assert.deepEqual(seqs(P.mergeRoomInc(wire(rows(1, 3)), page(5, 9, { has_more: false }), full)), [1, 2, 3, 5, 6, 7, 8, 9]);
  const running = row(50, 'agent', { status: 'running', job_id: '7' });
  assert.deepEqual(seqs(P.mergeRoomInc(wire([...rows(1, 10), running]), page(30, 50), full))[0], 30);
});

test('初始数据用本页最近取到的那份，不是打开网页时读到的', () => withPage(() => {
  const data = wire(rows(1, 5));
  S.rememberRoom('p-seen', data, 5);
  assert.equal(S.bootRoom('p-seen')?.data, data);
  assert.equal(S.bootRoom('p-none'), null);
}));

test('明确不是自己醒来的回答，缺了你那句原话也不标“自己醒来”和“同步进展”；自己醒来的和没有房间字段的旧行照旧', () => {
  const said = row(1, 'owner', { started_at: 60 });
  const first = row(2, 'agent', { started_at: 120 });
  const answer = row(3, 'agent', { started_at: 180 });
  /** 这一轮上面的标签：引用行和是不是自己醒来 */
  const label = (agent) => {
    const ref = replyRefs([{ owner: [said], agent: first }, { owner: [], agent }], () => LEAD).get(agent.key);
    return [ref?.kind, F.isAutoAgentTurn(agent, ref)];
  };
  assert.deepEqual(label(answer), [undefined, false]);
  assert.deepEqual(label({ ...answer, source: 'answer' }), [undefined, false]);
  assert.deepEqual(label({ ...answer, source: 'wake', auto: true }), ['sync', true]);
  assert.deepEqual(label({ ...answer, source: 'bridge_wake' }), ['sync', true]);
  assert.deepEqual(label({ ...answer, home_room: undefined }), ['sync', true]);
});
