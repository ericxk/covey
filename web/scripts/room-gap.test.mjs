// 负责人对话中间不缺一段：离开很久再回来（查询缓存已回收）、停一夜增量被截断，取回来的最近一页和手里那份接不上时整份换，接得上才并。
// 跑：npm run test:room-gap
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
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
    '@tanstack/react-query': { replaceEqualDeep: (_a, b) => b, useQuery: (o) => o, useQueryClient: () => qc },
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
    look: async () => {
      const q = mod.exports.useRoomTurns(true, 'p1', LEAD, { scope: 'lead' });
      if (!cache.has(k)) { const first = q.initialData?.(); if (first) cache.set(k, first); }
      cache.set(k, q.structuralSharing(cache.get(k), await q.queryFn()));
      return cache.get(k);
    },
  };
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

test('最近一页并进手里那份：挨得上、前面没有更早的，都照旧合并；在跑的那一轮不算挨得上', () => {
  const full = { full: true, scopeKey: LEAD };
  assert.deepEqual(seqs(P.mergeRoomInc(wire(rows(1, 30)), page(30, 40), full)), Array.from({ length: 40 }, (_, i) => i + 1));
  assert.deepEqual(seqs(P.mergeRoomInc(wire(rows(1, 3)), page(5, 9, { has_more: false }), full)), [1, 2, 3, 5, 6, 7, 8, 9]);
  const running = row(50, 'agent', { status: 'running', job_id: '7' });
  assert.deepEqual(seqs(P.mergeRoomInc(wire([...rows(1, 10), running]), page(30, 50), full))[0], 30);
});

test('初始数据用本页最近取到的那份，不是打开网页时读到的', () => {
  const had = [globalThis.window, globalThis.document];
  globalThis.window = { addEventListener: () => {}, setTimeout: () => 1, clearTimeout: () => {} };
  globalThis.document = { addEventListener: () => {} };
  try {
    const data = wire(rows(1, 5));
    S.rememberRoom('p-seen', data, 5);
    assert.equal(S.bootRoom('p-seen')?.data, data);
    assert.equal(S.bootRoom('p-none'), null);
  } finally {
    [globalThis.window, globalThis.document] = had;
  }
});

test('明确不是自己醒来的回答，缺了你那句原话也不标“自己醒来”；自己醒来的和没有房间字段的旧行照旧', () => {
  const said = row(1, 'owner', { started_at: 60 });
  const first = row(2, 'agent', { started_at: 120 });
  const answer = row(3, 'agent', { started_at: 180 });
  const refs = replyRefs([{ owner: [said], agent: first }, { owner: [], agent: answer }], () => LEAD);
  assert.equal(refs.get(answer.key)?.kind, 'sync');
  assert.equal(F.isAutoAgentTurn(answer, refs.get(answer.key)), false);
  assert.equal(F.isAutoAgentTurn({ ...answer, source: 'wake', auto: true }, undefined), true);
  assert.equal(F.isAutoAgentTurn({ ...answer, home_room: undefined }, refs.get(answer.key)), true);
});
