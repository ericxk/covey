// 插件面板槽（数据约定 v110）：panel_event 条目的两种 key 与形状、say 的 panel_origin、plugin_op 的 panel_call、话题与轮次上的投影，
// 以及 panel_events / panel_bundles 两张表的写入、只留最近 200 条、快照、长轮询（含 reset 和挂不住早退）、单包和表没建时的退让。
// 跑：npm run test:panels
import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { SCHEMA } from '../server/selfhost/schema.ts';
import {
  PanelStore, panelBundleOf, panelCallShape, panelEventOf, panelKeyOf, panelRefsOf, panelRouteOf, sayPanelOriginShape, turnPanelOriginOf,
} from '../server/modules/workbench/workbench.panels.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { pluginOpShape } from '../server/modules/workbench/workbench.plugins.ts';
import { MAX_HELD, acquireHold, heldNow, setPressureForTest, wake } from '../server/modules/workbench/workbench.wake.ts';
import { PANEL_EVENTS_KEPT, PANEL_READ_TOOLS_MAX, PANEL_REFS_MAX } from '../shared/api.interface.ts';

const TOPIC = '0123456789abcdef';

async function db({ withPanels = true } = {}) {
  const pg = new PGlite();
  await pg.waitReady;
  const statements = withPanels ? SCHEMA : SCHEMA.filter((s) => !s.includes('panel_events') && !s.includes('panel_bundles'));
  await pg.exec(`${statements.join(';\n')};`);
  const dialect = new PgDialect();
  const ex = { execute: (q) => { const { sql, params } = dialect.sqlToQuery(q); return pg.query(sql, params).then((r) => r.rows); } };
  return { pg, ex };
}

const event = (seq, extra = {}) => ({
  type: 'panel_event', key: `${TOPIC}:echo:board:${seq}`, rev: '', ver: 0,
  data: { topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board', seq, kind: 'tool_result', ts: 1_700_000_000_000 + seq, ...extra },
});
const sha = (html) => createHash('sha256').update(html, 'utf8').digest('hex');
const bundle = (html, extra = {}) => ({
  type: 'panel_event', key: 'bundle:echo:board', rev: sha(html), ver: 0,
  data: { sha256: sha(html), bytes: Buffer.byteLength(html, 'utf8'), version: '1.0.0', html, ...extra },
});

test('key：事件是 话题:插件:面板:seq，单包是 bundle:插件:面板，别的形状不认', () => {
  assert.deepEqual(panelKeyOf(`${TOPIC}:echo:board:7`), { kind: 'event', topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board', seq: 7 });
  assert.deepEqual(panelKeyOf('bundle:echo:board'), { kind: 'bundle', plugin_id: 'echo', panel_id: 'board' });
  for (const bad of [`${TOPIC}:echo:board:0`, `${TOPIC}:echo:board:-1`, `${TOPIC}:Echo:board:1`, `${TOPIC}:echo:board`, 'bundle:echo', 'bundle:echo:board:1:2', `x/y:echo:board:1`]) {
    assert.equal(panelKeyOf(bad), null, bad);
  }
});

test('事件：data 要和 key 对上，只留约定字段；payload 和 payload_ref 只能有一个；摘要超限、kind 不认识都拒', () => {
  const key = panelKeyOf(`${TOPIC}:echo:board:3`);
  const ok = panelEventOf(key, { ...event(3).data, payload: { rows: [1, 2] }, server_id: 'tap', v: 1, phase: 'result', summary: { text: '3 条', kpis: [{ k: '文件', v: '6', tone: 'ok' }], attention: true } });
  assert.equal(typeof ok, 'object');
  assert.deepEqual(Object.keys(ok).sort(), ['kind', 'panel_id', 'payload', 'phase', 'plugin_id', 'seq', 'summary', 'topic_key', 'ts']);
  assert.match(panelEventOf(key, { ...event(4).data }), /要和 key 一样/u);
  assert.match(panelEventOf(key, { ...event(3).data, kind: 'shell' }), /kind/u);
  const ref = { upload_id: 'a'.repeat(32), bytes: 300_000, sha256: 'b'.repeat(64) };
  assert.deepEqual(panelEventOf(key, { ...event(3).data, payload_ref: ref }).payload_ref, ref);
  assert.match(panelEventOf(key, { ...event(3).data, payload: {}, payload_ref: ref }), /只能有一个/u);
  assert.match(panelEventOf(key, { ...event(3).data, summary: { text: '字'.repeat(201) } }), /summary.text/u);
  assert.match(panelEventOf(key, { ...event(3).data, summary: { kpis: [1, 2, 3, 4] } }), /最多 3 项/u);
  assert.match(panelEventOf(key, { ...event(3).data, summary: { text: 'a\0b' } }), /\\0/u);
  assert.match(panelEventOf(key, { ...event(3).data, summary: { kpis: [{ k: 'a\0', v: '1' }] } }), /\\0/u);
  assert.match(panelEventOf(key, { ...event(3).data, payload: { nested: { s: 'x\0y' } } }), /\\0/u);
  assert.match(panelEventOf(key, { ...event(3).data, payload: { blob: 'x'.repeat(300 * 1024) } }), /分片上传/u);
});

test('单包：sha256 和 bytes 要对得上 html，超过 512 KiB 或含 \\0 拒', () => {
  const key = panelKeyOf('bundle:echo:board');
  const html = '<!doctype html><p>面板</p>';
  assert.equal(panelBundleOf(key, bundle(html).data).sha256, sha(html));
  assert.match(panelBundleOf(key, bundle('<p>a\0b</p>').data), /\\0/u);
  assert.match(panelBundleOf(key, { ...bundle(html).data, sha256: 'c'.repeat(64) }), /sha256/u);
  assert.match(panelBundleOf(key, { ...bundle(html).data, bytes: 1 }), /bytes/u);
  const big = 'x'.repeat(512 * 1024 + 1);
  assert.match(panelBundleOf(key, bundle(big).data), /超过/u);
});

test('panel_refs 白名单投影：最多 8 个，read_tools 上限 64，长标题和摘要截短补省略号，坏项不要；轮次的 panel_origin 同样只认合法的', () => {
  const tools70 = Array.from({ length: 70 }, (_, i) => `tool_${i}`);
  const many = Array.from({ length: 10 }, (_, i) => ({ plugin_id: 'echo', panel_id: `p${i}`, title: '标'.repeat(80), bundle_sha256: 'a'.repeat(64), last_seq: i, updated_at: 5, summary: '摘'.repeat(300), read_tools: [...tools70, 'bad tool'] }));
  const refs = panelRefsOf([{ plugin_id: 'BAD', panel_id: 'x' }, ...many]);
  assert.equal(refs.length, PANEL_REFS_MAX);
  assert.equal(Array.from(refs[0].title).length, 64);
  assert.ok(refs[0].title.endsWith('…'));
  assert.ok(refs[0].summary.endsWith('…'));
  assert.equal(refs[0].read_tools.length, PANEL_READ_TOOLS_MAX);
  assert.equal(refs[0].read_tools[0], 'tool_0');
  assert.equal(panelRefsOf([]), undefined);
  assert.deepEqual(turnPanelOriginOf({ plugin_id: 'echo', panel_id: 'board', panel_title: '看板', action: 'submit', extra: 1 }),
    { plugin_id: 'echo', panel_id: 'board', panel_title: '看板', action: 'submit' });
  assert.equal(turnPanelOriginOf({ plugin_id: 'echo', panel_id: 'board', action: 'Bad Action' }), undefined);
});

test('say 的 panel_origin：只认约定的键，structured 拒真实 \\0 但放行字面量 \\u0000，互斥包含 target_job_id 与老格式 quote', () => {
  const ok = sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'submit_review', panel_title: '审阅', proposal_id: 'p-1', structured: { a: 1, literal: '\\u0000' } });
  assert.deepEqual(ok, { plugin_id: 'echo', panel_id: 'board', action: 'submit_review', panel_title: '审阅', proposal_id: 'p-1', structured: { a: 1, literal: '\\u0000' } });
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'x', confirmed: 'user' }).error, /不认识 confirmed/u);
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'x', panel_title: 'a\0b' }).error, /panel_title/u);
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'x', structured: [1] }).error, /structured/u);
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'x', structured: { a: 'x\0y' } }).error, /\\0/u);
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: 'x', structured: { s: 'x'.repeat(17 * 1024) } }).error, /16384/u);
  assert.match(sayPanelOriginShape({ plugin_id: 'echo', panel_id: 'board', action: '</panel_action>' }).error, /action/u);
  const origin = { plugin_id: 'echo', panel_id: 'board', action: 'submit' };
  assert.throws(() => checkOutbox('say', { text: '发', panel_origin: origin, target_job_id: '7' }, { op_id: '1', kind: 'say', topic_key: TOPIC }), /target_job_id/u);
  assert.throws(() => checkOutbox('say', { text: '发', panel_origin: origin, quote: { key: 'old', text: 'x' } }, { op_id: '2', kind: 'say', topic_key: TOPIC }), /quote/u);
  assert.throws(() => checkOutbox('say', { text: 'a\0b', panel_origin: origin }, { op_id: '3', kind: 'say', topic_key: TOPIC }), /\\0/u);
});

test('plugin_op panel_call：要 topic_key、不带 project_key，只认 action、plugin_id、panel_id、tool、args；别的动作照旧不许带 topic_key', () => {
  assert.deepEqual(pluginOpShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get_rows', args: { n: 1 } }, TOPIC, ''),
    { action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get_rows', args: { n: 1 } });
  assert.match(pluginOpShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get_rows' }, '', '').error, /要 topic_key/u);
  assert.match(pluginOpShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get_rows' }, TOPIC, 'p1').error, /project_key/u);
  assert.match(pluginOpShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get_rows', topic_key: TOPIC }, TOPIC, '').error, /不认识 topic_key/u);
  assert.match(pluginOpShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 'get rows' }, TOPIC, '').error, /tool/u);
  assert.match(panelCallShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 't', args: { s: 'x'.repeat(33 * 1024) } }).error, /32768/u);
  assert.match(panelCallShape({ action: 'panel_call', plugin_id: 'echo', panel_id: 'board', tool: 't', args: { bad: 'a\0b' } }).error, /\\0/u);
  assert.match(pluginOpShape({ action: 'logs_fetch', plugin_id: 'echo' }, TOPIC, '').error, /不带 topic_key/u);
  assert.equal(panelRouteOf(TOPIC, 'echo', 'board').panel_id, 'board');
  assert.equal(panelRouteOf('a:b', 'echo', 'board'), null);
});

test('写库：同一 seq 再来覆盖，每个面板只留最近 200 条；单包按面板只留一份', async () => {
  const { ex } = await db();
  const store = new PanelStore(ex);
  const first = await store.write([event(1), event(2, { payload: { a: 1 } })]);
  assert.deepEqual(first, { n: 2, touched: true });
  await store.write([event(2, { payload: { a: 2 } })]);
  const two = await store.recent(TOPIC, 'echo', 'board', 10, '');
  assert.deepEqual(two.map((e) => e.payload?.a ?? null), [null, 2]);
  const lots = Array.from({ length: PANEL_EVENTS_KEPT + 30 }, (_, i) => event(i + 3));
  await store.write(lots);
  const win = await store.window(TOPIC, 'echo', 'board');
  assert.equal(win.last, PANEL_EVENTS_KEPT + 32);
  assert.equal(win.last - win.first + 1, PANEL_EVENTS_KEPT);
  const bad = await store.write([{ ...event(999), data: { ...event(999).data, seq: 1 } }]);
  assert.deepEqual(bad, { n: 0, touched: false });
  assert.deepEqual(await store.write([bundle('<p>v1</p>')]), { n: 1, touched: false });
  await store.write([bundle('<p>v1</p>', { version: '1.0.1' })]);
  assert.equal((await store.bundle('echo', 'board')).version, '1.0.1');
  await store.write([bundle('<p>v2</p>', { version: '1.1.0' })]);
  const got = await store.bundle('echo', 'board');
  assert.equal(got.html, '<p>v2</p>');
  assert.equal(got.version, '1.1.0');
  assert.equal(await store.remove('bundle:echo:board'), 1);
  assert.equal(await store.bundle('echo', 'board'), null);
});

test('快照：话题上没有这个面板也没有事件时 404（null）；带 turn 时不误标 truncated；插件状态取插件中心的', async () => {
  const { pg, ex } = await db();
  const store = new PanelStore(ex);
  await pg.query(`insert into topics(key, title, data) values ($1, 'T', $2::jsonb)`, [TOPIC, JSON.stringify({ panel_refs: [{ plugin_id: 'echo', panel_id: 'board', title: '看板', bundle_sha256: '', last_seq: 0, updated_at: 0, turn_key: 'job-9' }] })]);
  await pg.query(`insert into sync_state(name, value) values ('plugin:index', $1::jsonb)`, [JSON.stringify({ items: [{ id: 'echo', status: 'running' }] })]);
  const empty = await store.snapshot({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' }, '', 32, 'sse');
  assert.deepEqual([empty.last_seq, empty.events.length, empty.active_turn_key, empty.backend_status, empty.stream_mode, empty.truncated], [0, 0, 'job-9', 'running', 'sse', false]);
  assert.equal(await store.snapshot({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'other' }, '', 32, 'sse'), null);
  assert.equal(await store.snapshot({ topic_key: 'fedcba9876543210', plugin_id: 'echo', panel_id: 'board' }, '', 32, 'sse'), null);
  await store.write([event(1, { kind: 'panel_state', turn_key: 'a' }), event(2, { turn_key: 'b' }), event(3, { turn_key: 'b' }), event(4, { turn_key: 'a' })]);
  const byTurn = await store.snapshot({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' }, 'b', 32, 'long_poll');
  assert.deepEqual(byTurn.events.map((e) => e.seq), [1, 2, 3]);
  assert.equal(byTurn.last_seq, 4);
  assert.equal(byTurn.truncated, false);
  const byTurnCut = await store.snapshot({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' }, 'b', 1, 'long_poll');
  assert.equal(byTurnCut.truncated, true);
  const lastTwo = await store.snapshot({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' }, '', 2, 'long_poll');
  assert.deepEqual([lastTwo.events.map((e) => e.seq), lastTwo.truncated, lastTwo.active_turn_key], [[3, 4], true, 'a']);
});

test('长轮询：核验话题与绑定存在；唤醒后遇裁剪返回 reset；槽位固定占位与压力退让', async () => {
  const { pg, ex } = await db();
  const store = new PanelStore(ex);
  const route = { topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' };
  await store.write([event(1), event(2)]);
  // 话题不存在时 poll 回 null（触发 404 / event: gone）
  assert.equal(await store.poll(route, 1, '', 50, 0, () => false), null);
  // 话题存在但未绑定该面板时 poll 也回 null
  await pg.query(`insert into topics(key, title, data) values ($1, 'T', $2::jsonb)`, [TOPIC, JSON.stringify({ panel_refs: [] })]);
  assert.equal(await store.poll(route, 1, '', 50, 0, () => false), null);
  // 绑定该面板后正常 poll
  await pg.query(`update topics set data = $2::jsonb where key = $1`, [TOPIC, JSON.stringify({ panel_refs: [{ plugin_id: 'echo', panel_id: 'board', title: '看板', bundle_sha256: '', last_seq: 2, updated_at: 1 }] })]);
  const now = await store.poll(route, 1, '', 50, 5000, () => false);
  assert.deepEqual([now.events.map((e) => e.seq), now.last_seq, now.waited], [[2], 2, true]);
  const later = store.poll(route, 2, '', 50, 5000, () => false);
  setTimeout(() => { void store.write([event(3)]).then(() => wake('panel_event')); }, 50);
  const got = await later;
  assert.deepEqual(got.events.map((e) => e.seq), [3]);
  assert.equal((await store.poll(route, 9, '', 50, 0, () => false)).reset, true);
  // 等待期间突发超 200 条触发裁剪 -> 唤醒后复核窗口必须返回 reset: true，不静默跳段
  const waitingTrim = store.poll(route, 3, '', 50, 5000, () => false);
  setTimeout(() => {
    const burst = Array.from({ length: PANEL_EVENTS_KEPT + 10 }, (_, i) => event(i + 4));
    void store.write(burst).then(() => wake('panel_event'));
  }, 50);
  const trimmed = await waitingTrim;
  assert.equal(trimmed.reset, true);
  assert.equal(trimmed.events.length, 0);
  // 返回切片内部出现跳号空洞（例如首条紧接 after+1，但后续跳号）同样返回 reset: true
  await store.write([event(trimmed.last_seq + 1), event(trimmed.last_seq + 3)]);
  const internalHole = await store.poll(route, trimmed.last_seq, '', 50, 0, () => false);
  assert.equal(internalHole.reset, true);
  assert.equal(internalHole.events.length, 0);
  const headSeq = internalHole.last_seq;
  // 固定占位（SSE）与压力退让
  const holds = [];
  for (let i = 0; i < MAX_HELD.panel_event; i += 1) holds.push(acquireHold('panel_event'));
  assert.equal(holds.every(Boolean), true);
  assert.equal(acquireHold('panel_event'), null);
  assert.equal(heldNow('panel_event'), MAX_HELD.panel_event);
  // 已占槽位（alreadyHeld=true）在槽满时仍可轮询，压力变高则 waited=false
  const onHeld = await store.poll(route, headSeq, '', 50, 20, () => false, true);
  assert.equal(onHeld.waited, true);
  setPressureForTest(() => 'high');
  try {
    const shed = await store.poll(route, headSeq, '', 50, 5000, () => false, true);
    assert.deepEqual([shed.events.length, shed.waited], [0, false]);
  } finally {
    setPressureForTest(() => 'ok');
    for (const rel of holds) rel();
  }
  assert.equal(heldNow('panel_event'), 0);
  // 挂起等待中删话题并发 wake('panel_event')：check() 立刻感知已删返回 null，不空等 5000 ms 超时
  const tDel = Date.now();
  const waitingGone = store.poll(route, headSeq, '', 50, 5000, () => false);
  setTimeout(() => {
    void pg.query('delete from topics where key = $1', [TOPIC])
      .then(() => store.removeTopic(TOPIC))
      .then(() => wake('panel_event'));
  }, 50);
  assert.equal(await waitingGone, null);
  assert.ok(Date.now() - tDel < 1000, `挂起删话题耗时过长: ${Date.now() - tDel}ms`);
  assert.deepEqual(await store.window(TOPIC, 'echo', 'board'), { last: 0, first: 0 });
});

test('表没建：写入跳过（skipped 为真、upsert 据此回 panel_events_missing），读回 null', async () => {
  const { ex } = await db({ withPanels: false });
  const store = new PanelStore(ex);
  assert.deepEqual(await store.write([event(1)]), { n: 0, touched: false });
  assert.equal(store.skipped(), true);
  assert.equal(await store.bundle('echo', 'board'), null);
  assert.equal(await store.remove('bundle:echo:board'), 0);
  const fresh = new PanelStore(ex);
  assert.equal(await fresh.poll({ topic_key: TOPIC, plugin_id: 'echo', panel_id: 'board' }, 0, '', 50, 0, () => false), null);
});
