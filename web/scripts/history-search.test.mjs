// 搜更早的对话（数据约定 v105，history_search）在网页服务端的部分：入参理成拆好的词、同一句搜索复用、Covey 不在线当场说清、
// 取件只给 15 秒内的、取走 45 秒没回执算超时、回执形状严格核、搜到的对上网页库（seq、on_page）。
// 搜哪些轮次、怎么匹配由 Covey 定（tests/test_web_history_search.py）。
import assert from 'node:assert/strict';
import test from 'node:test';
import {
  CONTRACT_VERSION,
  HISTORY_SEARCH_EXPIRE_MS,
  HISTORY_SEARCH_LIMIT,
  HISTORY_SEARCH_LIMIT_MOST,
  HISTORY_SEARCH_OFFLINE_MS,
  HISTORY_SEARCH_RUN_MS,
  OUTBOX_KINDS,
} from '../shared/api.interface.ts';
import { checkOutbox, historySearchShape } from '../server/modules/workbench/workbench.outbox-check.ts';
import {
  historySearchDataOf,
  historySearchResultOf,
  INBOX_FRESH,
  markPicked,
  noteInbox,
  stopOf,
  stopWords,
} from '../server/modules/workbench/workbench.history-search.ts';

const PROJECT = 'p01ui001';

const hit = (extra = {}) => ({ job_id: '812', turn: 3, role: 'agent', where: '回复', snippet: '…sqlite 锁超时…', at: 1_765_000_000, archived: true, ...extra });
const group = (extra = {}) => ({
  topic_key: 'c_ab12', number: 231, title: 'sqlite 锁超时排查', kind: 'topic', project_key: PROJECT, chat: '', count: 1, at: 1_765_000_000,
  hits: [hit()], ...extra,
});
const result = (extra = {}) => ({ terms: ['sqlite', '锁超时'], groups: [group()], total: 1, more: false, archive: 'searched', archive_note: '', ms: 12, ...extra });

/** 记下每条 SQL 的假库：各查询回什么由 state 定 */
async function storeWith(state) {
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const seen = [];
  const db = {
    execute: async (q) => {
      const { sql, params } = dialect.sqlToQuery(q);
      const text = sql.replace(/\s+/gu, ' ').trim();
      seen.push({ sql: text, params });
      if (/from sync_state/u.test(text)) return state.lastSync ? [{ at: state.lastSync }] : [];
      if (/^select seq::int as seq, op_id, state from outbox where kind = 'history_search'/u.test(text)) return state.reuse ? [state.reuse] : [];
      if (/^insert into outbox/u.test(text)) return [{ seq: 9, op_id: params[0], state: text.includes(`'failed'`) ? 'failed' : 'new' }];
      if (/^update outbox set state = 'failed'/u.test(text)) return state.stoppable ? [{ op_id: 'x' }] : [];
      if (/^select op_id, kind, state/u.test(text)) return structuredClone(state.reads ? state.reads.shift() : state.rows ?? []);
      if (/from turns/u.test(text)) return state.turns ?? [];
      if (/from topics/u.test(text)) return state.topics ?? [];
      return [];
    },
  };
  return { store: new OutboxStore(db), seen, inserts: () => seen.filter((x) => x.sql.startsWith('insert into outbox')) };
}

test('数据约定 v105 起发件多 history_search，名字放得进发件表 kind 列（varchar(16)）', () => {
  assert.ok(CONTRACT_VERSION >= 105);
  assert.ok(OUTBOX_KINDS.includes('history_search'));
  assert.ok('history_search'.length <= 16);
  assert.deepEqual([HISTORY_SEARCH_LIMIT, HISTORY_SEARCH_LIMIT_MOST, HISTORY_SEARCH_EXPIRE_MS, HISTORY_SEARCH_RUN_MS], [20, 50, 15_000, 45_000]);
});

test('入参照 ⌘K 拆词后理成一句：大小写、全角、多余空格不同的同一句是同一单，limit 默认 20，没专项就不带', () => {
  assert.deepEqual(historySearchShape({ query: '  SQLite   锁超时 ' }, '', ''), { query: 'sqlite 锁超时', limit: HISTORY_SEARCH_LIMIT });
  assert.deepEqual(historySearchShape({ query: 'ＳＱＬｉｔｅ 锁超时', project_key: PROJECT, limit: 5 }, '', ''),
    { query: 'sqlite 锁超时', project_key: PROJECT, limit: 5 });
  assert.deepEqual(historySearchShape({ query: 'T514 锁超时', project_key: '' }, '', ''), { query: 't514 锁超时', limit: HISTORY_SEARCH_LIMIT });
  const payload = { query: 'SQLite  锁超时', limit: 50 };
  checkOutbox('history_search', payload, { op_id: 'hs1', kind: 'history_search' });
  assert.deepEqual(payload, { query: 'sqlite 锁超时', limit: 50 });
});

test('带话题或专项、多带别的键、没词、只写纯 T 号、专项 key / limit / 筛选参数不对都打回；单字词与结构化筛选放行', () => {
  const check = (payload, req = {}) => () => checkOutbox('history_search', payload, { op_id: 'hs', kind: 'history_search', ...req });
  assert.throws(check({ query: 'sqlite' }, { topic_key: 't1' }), /不带 topic_key、project_key/u);
  assert.throws(check({ query: 'sqlite' }, { project_key: PROJECT }), /专项写在 payload 的 project_key/u);
  assert.throws(check({ query: 'sqlite', chat: 'oc_x' }), /history_search 不认识 chat/u);
  assert.throws(check({}), /要带要搜的词/u);
  assert.throws(check({ query: '   ' }), /要带要搜的词/u);
  assert.throws(check({ query: 'sql\0ite' }), /搜的词里有控制字符或不完整的字，删掉再搜/u);
  assert.throws(check({ query: 'T514' }), /至少要带一个不是 T 号的词（只写 T 号的直接按号找）/u);
  assert.throws(check({ query: 'sqlite', project_key: 'P01' }), /project_key 不对/u);
  for (const project_key of [7, null]) assert.throws(check({ query: 'sqlite', project_key }), /project_key 不对/u);
  for (const limit of [0, 51, 1.5, '20', null]) assert.throws(check({ query: 'sqlite', limit }), /limit 要是 1 到 50 的整数/u);
  assert.throws(check({ query: 'sqlite', scope: 'team' }), /scope 不对/u);
  assert.throws(check({ query: 'sqlite', layer: 'unknown' }), /layer 不对/u);
  assert.throws(check({ query: 'sqlite', status: 'bad' }), /status 不对/u);
  assert.throws(check({ query: 'sqlite', time: '90d' }), /time 不对/u);
  assert.throws(check({ query: 'sqlite', desk: 'archived' }), /desk 不对/u);
  assert.throws(check({ query: 'sqlite', offset: -1 }), /offset 要是 0 到 500 的整数/u);
  assert.throws(check({ query: 'sqlite', offset: 501 }), /offset 要是 0 到 500 的整数/u);

  // 单字词、仅看管家 scope='butler'、层级/状态/时间/desk_state 与 offset 分页均放行并规范化
  assert.deepEqual(
    historySearchShape({ query: '#514 锁', scope: 'butler', layer: 'butler', status: 'result', time: '7d', desk: 'open', offset: 20 }, '', ''),
    { query: 't514 锁', limit: HISTORY_SEARCH_LIMIT, scope: 'butler', layer: 'butler', status: 'result', time: '7d', desk: 'open', offset: 20 },
  );
  assert.deepEqual(historySearchShape({ query: '锁' }, '', ''), { query: '锁', limit: HISTORY_SEARCH_LIMIT });
  // kind='butler' 的回执组和分页/截断元数据可正常通过形状校验
  const withButler = historySearchResultOf(result({
    groups: [group({ kind: 'butler', topic_key: 'butler_main', number: null, title: '大厅 · 管家', project_key: null })],
    offset: 20,
    truncated: true,
  }));
  assert.equal(withButler.groups[0].kind, 'butler');
  assert.equal(withButler.offset, 20);
  assert.equal(withButler.truncated, true);
});

test('Covey 从没露过面：这一单当场记成 offline 写进发件表（failed、带 _data），不进 inbox 也不让页面白等', async () => {
  const { store, seen, inserts } = await storeWith({});
  const res = await store.addOutbox({ op_id: 'hs-off', kind: 'history_search', payload: { query: 'SQLite 锁超时' } });
  assert.equal(res.state, 'failed');
  assert.deepEqual(res.data, { stopped: 'offline', last_seen: null });
  assert.equal(res.message, '电脑上的 Covey 还没连上网页，连上以后再搜更早的对话');
  const [ins] = inserts();
  assert.match(ins.sql, /'history_search', \$2::jsonb, 'failed', \$3, now\(\)/u);
  assert.deepEqual(JSON.parse(ins.params[1]), { query: 'sqlite 锁超时', limit: 20, _data: { stopped: 'offline', last_seen: null } });
  // 先查过能不能复用：同一句、在途 15 秒内或搜到了 30 秒内
  const reuse = seen.find((x) => x.sql.startsWith(`select seq::int as seq, op_id, state from outbox where kind = 'history_search'`));
  assert.match(reuse.sql, /\(payload - '_patched' - '_data' - '_picked_at'\) = \$1::jsonb/u);
  assert.deepEqual(reuse.params.slice(1), [13, 45, 30], '没取走的留 2 秒余量、取走的照 45 秒、搜到的 30 秒');
});

test('库里 last_sync 太久以前：说清多久没连上；last_sync 新鲜就照常建单', async () => {
  const old = new Date(Date.now() - 10 * 60_000).toISOString();
  const off = await storeWith({ lastSync: old });
  const res = await off.store.addOutbox({ op_id: 'hs-old', kind: 'history_search', payload: { query: 'sqlite' } });
  assert.equal(res.state, 'failed');
  assert.equal(res.message, '电脑上的 Covey 已经 10 分钟没连上网页（机器可能关了或断了网），连上以后再搜更早的对话');
  assert.equal(res.data.last_seen, Math.floor(Date.parse(old) / 1000));

  const on = await storeWith({ lastSync: new Date(Date.now() - 30_000).toISOString() });
  const ok = await on.store.addOutbox({ op_id: 'hs-on', kind: 'history_search', payload: { query: 'sqlite' } });
  assert.deepEqual(ok, { seq: 9, op_id: 'hs-on', state: 'new' });
  const [ins] = on.inserts();
  assert.deepEqual(ins.params.slice(0, 2), ['hs-on', 'history_search']);
  assert.deepEqual(JSON.parse(ins.params.at(-1)), { query: 'sqlite', limit: 20 });
});

test('这个进程里 Covey 刚来取过件就不查库里的 last_sync；取件停了超过 3 分钟又算不在线', async (t) => {
  noteInbox();
  const { store, seen } = await storeWith({});
  assert.equal((await store.addOutbox({ op_id: 'hs-in', kind: 'history_search', payload: { query: 'sqlite' } })).state, 'new');
  assert.equal(seen.some((x) => /from sync_state/u.test(x.sql)), false);
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() + HISTORY_SEARCH_OFFLINE_MS + 1000 });
  const later = await storeWith({});
  const res = await later.store.addOutbox({ op_id: 'hs-late', kind: 'history_search', payload: { query: 'sqlite' } });
  assert.equal(res.state, 'failed');
  assert.match(res.message, /已经 3 分钟没连上网页/u);
});

test('同一句在途的直接复用旧 op_id；搜到了的复用时 POST 直接带回对上网页库的结果', async () => {
  noteInbox();
  const pending = await storeWith({ reuse: { seq: 3, op_id: 'hs-a', state: 'new' } });
  assert.deepEqual(await pending.store.addOutbox({ op_id: 'hs-b', kind: 'history_search', payload: { query: 'sqlite' } }), { seq: 3, op_id: 'hs-a', state: 'new' });
  assert.equal(pending.inserts().length, 0);

  const done = await storeWith({
    reuse: { seq: 3, op_id: 'hs-a', state: 'done' },
    rows: [{ op_id: 'hs-a', kind: 'history_search', state: 'done', message: '找到 1 轮（1 个话题）', data: result(), picked_at: '2026-12-14T01:00:00Z' }],
    turns: [{ topic_key: 'c_ab12', job_id: '812', seq: 4410 }],
    topics: [{ key: 'c_ab12' }],
  });
  const res = await done.store.addOutbox({ op_id: 'hs-c', kind: 'history_search', payload: { query: 'sqlite' } });
  assert.equal(res.op_id, 'hs-a');
  assert.equal(res.state, 'done');
  assert.equal(res.data.groups[0].on_page, true);
  assert.equal(res.data.groups[0].hits[0].seq, 4410);
  assert.equal(done.inserts().length, 0);
});

test('页面问结果：没取走过了 15 秒记 expired、取走过了 45 秒记 timeout；刚被回执的不改；没到点的照旧 new', async () => {
  noteInbox();
  const row = (extra) => ({ op_id: 'hs-s', kind: 'history_search', state: 'new', message: '', data: null, picked_at: null, age_ms: 1000, ran_ms: null, ...extra });
  const expired = await storeWith({ stoppable: true, rows: [row({ age_ms: 16_000 })] });
  const st = await expired.store.outboxStatus('hs-s');
  assert.equal(st.state, 'failed');
  assert.deepEqual(st.data.stopped, 'expired');
  assert.match(st.message, /15 秒内没接这次搜索/u);
  const upd = expired.seen.find((x) => x.sql.startsWith(`update outbox set state = 'failed'`));
  assert.match(upd.sql, /where op_id = \$\d+ and kind = 'history_search' and state = 'new' returning op_id/u);
  assert.equal('age_ms' in st || 'ran_ms' in st, false, '内部算的时长不给页面');

  const timeout = await storeWith({ stoppable: true, rows: [row({ age_ms: 60_000, ran_ms: 46_000, picked_at: '2026-12-14T01:00:00Z' })] });
  const tt = await timeout.store.outboxStatus('hs-s');
  assert.equal(tt.data.stopped, 'timeout');
  assert.match(tt.message, /接了这次搜索，45 秒还没搜完/u);

  // 读到 new、停单以前 Covey 正好回执了：stopRow 什么都没改，重读这一行给回执的结果，不给过时的 new
  const raced = await storeWith({ stoppable: false, reads: [[row({ age_ms: 16_000 })], [{ op_id: 'hs-s', kind: 'history_search', state: 'done', message: '找到 1 轮（1 个话题）', data: result() }]] });
  const rc = await raced.store.outboxStatus('hs-s');
  assert.equal(rc.state, 'done');
  assert.equal(rc.data.total, 1);
  assert.equal(raced.seen.filter((x) => x.sql.startsWith('select op_id, kind, state')).length, 2);

  const running = await storeWith({ stoppable: true, rows: [row({ age_ms: 20_000, ran_ms: 10_000, picked_at: '2026-12-14T01:00:00Z' })] });
  const rr = await running.store.outboxStatus('hs-s');
  assert.equal(rr.state, 'new');
  assert.equal(rr.picked_at, '2026-12-14T01:00:00Z', '取走了的带上取走时刻，页面据此显示“正在搜”');
  assert.equal(running.seen.some((x) => x.sql.startsWith('update outbox')), false);
});

test('没取走过了 15 秒、Covey 那时也不在线：记 offline 而不是 expired', async (t) => {
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() + HISTORY_SEARCH_OFFLINE_MS + 1000 });
  const { store } = await storeWith({ stoppable: true, rows: [{ op_id: 'hs-s', kind: 'history_search', state: 'new', message: '', data: null, age_ms: 16_000, ran_ms: null }] });
  const st = await store.outboxStatus('hs-s');
  assert.equal(st.data.stopped, 'offline');
  assert.match(st.message, /没连上网页/u);
});

test('搜到的结果对上网页库：库里有那一轮的标 seq，topics 表里有的话题标 on_page；一次查两条', async () => {
  const data = result({
    groups: [group(), group({ topic_key: 'c_cd34', number: 88, hits: [hit({ job_id: '90', role: 'owner', where: '用户的话' })] })],
    total: 2,
  });
  const { store, seen } = await storeWith({
    rows: [{ op_id: 'hs-d', kind: 'history_search', state: 'done', message: '找到 2 轮（2 个话题）', data }],
    turns: [{ topic_key: 'c_ab12', job_id: '812', seq: '4410' }],
    topics: [{ key: 'c_ab12' }],
  });
  const st = await store.outboxStatus('hs-d');
  assert.deepEqual(st.data.groups.map((g) => [g.topic_key, g.on_page, g.hits.map((h) => h.seq)]), [['c_ab12', true, [4410]], ['c_cd34', false, [undefined]]]);
  assert.equal('seq' in st.data.groups[1].hits[0], false);
  const turns = seen.find((x) => /from turns/u.test(x.sql));
  assert.match(turns.sql, /role = 'agent' and data->>'job_id' in \(\$3, \$4\) group by topic_key, data->>'job_id'/u);
  assert.deepEqual(turns.params, ['c_ab12', 'c_cd34', '812', '90']);
  assert.equal(seen.filter((x) => /from (turns|topics)/u.test(x.sql)).length, 2);
});

test('回执形状严格核：多带的字段不留，片段截到 200 字，哪一组哪一轮不对整份不认', () => {
  const ok = historySearchResultOf({ ...result({ groups: [group({ hits: [hit({ snippet: '字'.repeat(300), path: '/abs/x' })], secret: 1 })] }), extra: 1 });
  assert.equal(ok.groups[0].hits[0].snippet.length, 200);
  assert.equal('path' in ok.groups[0].hits[0] || 'secret' in ok.groups[0] || 'extra' in ok, false);
  assert.deepEqual(historySearchResultOf(result({ groups: [], total: 0, archive: 'building', archive_note: '本机的老对话全文索引还在建' })).groups, []);
  const bad = [
    result({ archive: 'maybe' }),
    result({ ms: -1 }),
    result({ terms: ['a', 'b', 'c', 'd', 'e', 'f', 'g'] }),
    result({ groups: Array.from({ length: 51 }, () => group()) }),
    result({ groups: [group({ hits: [hit(), hit(), hit(), hit()] })] }),
    result({ groups: [group({ hits: [] })] }),
    result({ groups: [group({ kind: 'chat' })] }),
    result({ groups: [group({ number: 0 })] }),
    result({ groups: [group({ topic_key: '../x' })] }),
    result({ groups: [group({ hits: [hit({ job_id: 'abc' })] })] }),
    result({ groups: [group({ hits: [hit({ role: 'system' })] })] }),
    result({ groups: [group({ hits: [hit({ turn: -1 })] })] }),
    result({ groups: [group({ hits: [hit({ archived: 'yes' })] })] }),
    { ...result(), total: undefined },
  ];
  for (const b of bad) assert.equal(historySearchResultOf(b), undefined, JSON.stringify(b).slice(0, 120));
  assert.deepEqual(historySearchDataOf({ stopped: 'timeout', last_seen: 1_765_000_000 }), { stopped: 'timeout', last_seen: 1_765_000_000 });
  assert.deepEqual(historySearchDataOf({ stopped: 'offline', last_seen: 'x' }), { stopped: 'offline', last_seen: null });
  assert.equal(historySearchDataOf({ stopped: 'gone' }), undefined);
});

test('停不停看时长的边界，没搜成的几句人话', () => {
  assert.equal(stopOf(HISTORY_SEARCH_EXPIRE_MS, null), null);
  assert.equal(stopOf(HISTORY_SEARCH_EXPIRE_MS + 1, null), 'expired');
  assert.equal(stopOf(null, null), null);
  assert.equal(stopOf(60_000, HISTORY_SEARCH_RUN_MS), null, '取走了就只看取走多久');
  assert.equal(stopOf(60_000, HISTORY_SEARCH_RUN_MS + 1), 'timeout');
  const now = Date.parse('2026-12-14T10:00:00Z');
  assert.match(stopWords('offline', now - 3 * 3_600_000, now), /已经 3 小时没连上网页/u);
  assert.match(stopWords('offline', now - 3 * 86_400_000, now), /已经 3 天没连上网页/u);
  assert.match(stopWords('offline', now - 5_000, now), /已经 1 分钟没连上网页/u);
});

test('取件只给 15 秒内的搜索与 90 秒内的支线提炼；给出去的搜索记下取走时刻，没有搜索不多查一次库', async () => {
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const { sql } = await import('drizzle-orm');
  const fresh = dialect.sqlToQuery(sql`select 1 from outbox where state = 'new'${INBOX_FRESH}`);
  assert.match(
    fresh.sql,
    /and not \(\(kind = 'history_search' and _created_at <= now\(\) - make_interval\(secs => \$1\)\) or \(kind = 'branch_distill' and _created_at <= now\(\) - make_interval\(secs => \$2\)\)\)/u,
  );
  assert.deepEqual(fresh.params, [15, 90]);
  const seen = [];
  const db = { execute: async (q) => { seen.push(dialect.sqlToQuery(q)); return []; } };
  await markPicked(db, [{ op_id: 'say1', kind: 'say' }]);
  assert.equal(seen.length, 0);
  await markPicked(db, [{ op_id: 'say1', kind: 'say' }, { op_id: 'hs1', kind: 'history_search' }, { op_id: 'hs2', kind: 'history_search' }]);
  assert.match(seen[0].sql, /payload \|\| jsonb_build_object\('_picked_at', now\(\)\)/u);
  assert.match(seen[0].sql, /where kind = 'history_search' and state = 'new' and not \(payload \? '_picked_at'\)\s+and op_id in \(\$1, \$2\)/u, '只记第一次取走');
  assert.deepEqual(seen[0].params, ['hs1', 'hs2']);
});

test('拆词和不收的字两边一致（同 tests/test_web_history_search.py 的几种写法）', async () => {
  const { searchTerms } = await import('../shared/search.ts');
  const words = (q) => searchTerms(q).map((t) => [t.text, t.number, t.code]);
  assert.deepEqual(words('t١٢٣ 报错'), [['t١٢٣', null, false], ['报错', null, false]]);
  assert.deepEqual(words('t ١٢٣ 报错'), [['t', null, false], ['١٢٣', null, false], ['报错', null, false]]);
  assert.deepEqual(words('ab﻿cd'), [['ab', null, false], ['cd', null, false]]);
  assert.deepEqual(words('t　 12 锁'), [['t12', 12, true], ['锁', null, false]]);
  for (const query of ['\x1c\x1c', '\x85\x85', '\ud800\ud800\ud800', '报错\x7f', 'a\x00b']) {
    assert.deepEqual(historySearchShape({ query }, '', ''), { error: '搜的词里有控制字符或不完整的字，删掉再搜' }, JSON.stringify(query));
  }
  assert.deepEqual(historySearchShape({ query: '报错\t锁超时\n' }, '', ''), { query: '报错 锁超时', limit: 20 });
  assert.deepEqual(historySearchShape({ query: '😀 报错' }, '', ''), { query: '😀 报错', limit: 20 }, '成对的代理码点照收');
});

test('没有像样任务编号的老记录给空串：整份照收，对网页库时跳过它；一条编号都没有就不查 turns', async () => {
  const ok = historySearchResultOf(result({ groups: [group({ hits: [hit({ job_id: '' }), hit()] })] }));
  assert.deepEqual(ok.groups[0].hits.map((h) => h.job_id), ['', '812']);
  assert.equal(historySearchResultOf(result({ groups: [group({ hits: [hit({ job_id: 'x7' })] })] })), undefined);
  const { annotate } = await import('../server/modules/workbench/workbench.history-search.ts');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const dialect = new PgDialect();
  const seen = [];
  const db = { execute: async (q) => { const x = dialect.sqlToQuery(q); seen.push(x); return /from turns/u.test(x.sql) ? [{ topic_key: 'c_ab12', job_id: '812', seq: 7 }] : []; } };
  const mixed = await annotate(db, ok);
  assert.deepEqual(mixed.groups[0].hits.map((h) => h.seq), [undefined, 7]);
  assert.deepEqual(seen.find((x) => /from turns/u.test(x.sql)).params, ['c_ab12', '812']);
  seen.length = 0;
  const none = await annotate(db, result({ groups: [group({ hits: [hit({ job_id: '' })] })] }));
  assert.equal(none.groups[0].hits[0].seq, undefined);
  assert.deepEqual(seen.map((x) => /from (\w+)/u.exec(x.sql)[1]), ['topics']);
});

/** 真 SQL（PGlite）：发件表、轮次、话题和 sync_state，够 OutboxStore 用 */
async function realStore() {
  const { PGlite } = await import('@electric-sql/pglite');
  const { PgDialect } = await import('drizzle-orm/pg-core');
  const { OutboxStore } = await import('../server/modules/workbench/workbench.outbox.ts');
  const TS = 'timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP';
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`
    CREATE TABLE outbox (seq bigserial, op_id varchar(64) PRIMARY KEY, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128),
      payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '',
      acked_at timestamptz(3), _created_at ${TS}, _updated_at ${TS});
    CREATE TABLE turns (key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, seq integer NOT NULL DEFAULT 0,
      role varchar(16) NOT NULL DEFAULT 'agent', data jsonb NOT NULL DEFAULT '{}'::jsonb);
    CREATE TABLE topics (key varchar(128) PRIMARY KEY);
    CREATE TABLE sync_state (name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb);`);
  const dialect = new PgDialect();
  const seen = [];
  const db = { execute: async (q) => { const { sql, params } = dialect.sqlToQuery(q); seen.push(sql); return (await pg.query(sql, params)).rows; } };
  /** 放一单搜索：发出 ageS 秒前，取走 pickedS 秒前（null 是没取走），done 的带 data、回执 ackedS 秒前 */
  const put = async (opId, { ageS, pickedS = null, state = 'new', data = null, ackedS = null }) => {
    const payload = { query: 'sqlite', limit: 20, ...(data ? { _data: data } : {}) };
    await pg.query(`insert into outbox(op_id, kind, payload, state, _created_at, acked_at) values ($1, 'history_search',
        $2::jsonb || case when $3::int is null then '{}'::jsonb else jsonb_build_object('_picked_at', now() - make_interval(secs => $3::int)) end,
        $4, now() - make_interval(secs => $5::int), case when $6::int is null then null else now() - make_interval(secs => $6::int) end)`,
    [opId, JSON.stringify(payload), pickedS, state, ageS, ackedS]);
  };
  return { pg, seen, put, store: new OutboxStore(db) };
}
const again = (opId) => ({ op_id: opId, kind: 'history_search', payload: { query: 'SQLite' } });

test('真 SQL：在途复用照 stopOf 算，取走了 45 秒内都复用，没取走的离作废不到 2 秒就另开一单', async () => {
  noteInbox();
  const cases = [
    [{ ageS: 25, pickedS: 20 }, true, '取走 20 秒、还在搜'],
    [{ ageS: 60, pickedS: 50 }, false, '取走 50 秒，过了 45 秒'],
    [{ ageS: 5 }, true, '发出 5 秒还没取走'],
    [{ ageS: 14 }, false, '发出 14 秒还没取走，快作废了'],
  ];
  for (const [row, reused, why] of cases) {
    const { pg, put, store } = await realStore();
    await put('hs-old', row);
    const got = await store.addOutbox(again('hs-new'));
    assert.equal(got.op_id, reused ? 'hs-old' : 'hs-new', why);
    await pg.close();
  }
});

test('真 SQL：索引还在建时搜到的（archive 是 building）不复用；完整的搜到了复用时带回结果，带 wait 也不再查第二遍', async () => {
  noteInbox();
  const { pg, put, seen, store } = await realStore();
  await put('hs-building', { ageS: 5, state: 'done', ackedS: 3, data: result({ archive: 'building', archive_note: '还在建' }) });
  assert.equal((await store.addOutbox(again('hs-a'))).op_id, 'hs-a');
  await pg.query(`update outbox set state = 'done', acked_at = now(), payload = payload || jsonb_build_object('_data', $1::jsonb) where op_id = 'hs-a'`,
    [JSON.stringify(result())]);
  seen.length = 0;
  const got = await store.addOutboxAndWait(again('hs-b'), 2000);
  assert.equal(got.op_id, 'hs-a');
  assert.equal(got.state, 'done');
  assert.equal(got.waited, true);
  assert.equal(got.data.archive, 'searched');
  assert.equal(seen.filter((x) => /from turns/u.test(x)).length, 1, '对网页库只查一遍');
  assert.equal(seen.filter((x) => /^select op_id, kind, state/u.test(x.trim())).length, 1, '状态只读一遍');
  await pg.close();
});
