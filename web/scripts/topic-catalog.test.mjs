// 话题索引（数据约定 v103）：topic_catalog 表的分页列表、游标、按专项筛、只列更早（older）和按号直查（number），
// 和搜索里老话题那一组改读它（表空或没建时退回读历史话题目录），
// 在真库（进程内 PGlite，同自托管）上跑；最后一条用 1 万行量一下分页和搜索的耗时。
// 写入（Covey 推的 catalog 条目、ver 防旧写、删除、表没建时跳过并回 catalog_missing）在 selfhost-api.test.mjs 里，那边用构建好的服务。
// 跑：npm run test:catalog
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { searchTerms } from '../shared/search.ts';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { CatalogReads, catalogCursor } from '../server/modules/workbench/workbench.catalog.ts';
import { SearchReads } from '../server/modules/workbench/workbench.search.ts';

const NOW = 1_796_400_000;
const DAY = 86400;

async function db({ withCatalog = true } = {}) {
  const pg = new PGlite();
  await pg.waitReady;
  const statements = withCatalog ? SCHEMA : SCHEMA.filter((s) => !s.includes('topic_catalog'));
  await pg.exec(`${statements.join(';\n')};`);
  const dialect = new PgDialect();
  const ex = {
    execute: (q) => {
      const { sql, params } = dialect.sqlToQuery(q);
      return pg.query(sql, params);
    },
  };
  return { pg, ex };
}

const row = (pg, key, number, title, at, { project = null, essence = '', chat = '' } = {}) =>
  pg.query(`insert into topic_catalog(key, number, title, project_key, essence, at, chat, rev, ver, data)
    values ($1, $2, $3, $4, $5, $6, $7, 'r', 1, '{}'::jsonb)`, [key, number, title, project, essence, at, chat]);

/** 一页的参数：没写的按页面默认（不分近期更早、不按号直查） */
const pageOf = (reads, opts) => reads.page({ before: null, project: null, older: false, number: null, ...opts });

const archive = (pg, topics) => pg.query(`insert into sync_state(name, value) values ('topic_archive', $1)`,
  [JSON.stringify({ rev: 'a1', data: { topics, cut: 0 } })]);

test('游标：<at>_<key>，at 可带小数；别的写法都不认', () => {
  assert.deepEqual(catalogCursor('1796400000_abc'), { at: 1796400000, key: 'abc' });
  assert.deepEqual(catalogCursor('1796400000.25_k-1:x'), { at: 1796400000.25, key: 'k-1:x' });
  for (const bad of ['', 'abc', '_abc', '1796400000_', '-1_abc', '1e9_abc', '12_a b', `1_${'k'.repeat(129)}`, '1__x']) {
    assert.equal(catalogCursor(bad), null, bad);
  }
});

test('全部话题列表：最后活动新的在前、同一时刻按 key 倒序；翻页不重不漏；总数只在第一页给；按专项筛', async () => {
  const { pg, ex } = await db();
  try {
    await pg.query(`insert into projects(key, title, data, updated_at) values ('p1', '迁库', '{}'::jsonb, 0)`);
    for (let i = 1; i <= 7; i += 1) {
      await row(pg, `t${i}`, i, `话题 ${i}`, NOW - (i <= 2 ? 0 : i) * DAY, { project: i % 2 ? 'p1' : null, chat: i === 4 ? 'g-1' : '' });
    }
    const reads = new CatalogReads(ex);
    const first = await pageOf(reads, { limit: 3, before: null, project: null });
    assert.equal(first.ready, true);
    assert.equal(first.total, 7);
    assert.deepEqual(first.rows.map((r) => r.key), ['t2', 't1', 't3'], '同一时刻的 t1、t2 按 key 倒序');
    assert.deepEqual(first.rows[0], { key: 't2', number: 2, title: '话题 2', project_key: null, essence: '', at: NOW, chat: '' });
    assert.equal(first.next, `${NOW - 3 * DAY}_t3`);
    const second = await pageOf(reads, { limit: 3, before: catalogCursor(first.next), project: null });
    assert.equal(second.total, null, '翻页不再数一遍');
    assert.deepEqual(second.rows.map((r) => r.key), ['t4', 't5', 't6']);
    assert.equal(second.rows[0].chat, 'g-1');
    const third = await pageOf(reads, { limit: 3, before: catalogCursor(second.next), project: null });
    assert.deepEqual(third.rows.map((r) => r.key), ['t7']);
    assert.equal(third.next, null);
    // 游标停在同一时刻的两行中间：剩下那一行照样在下一页
    const tie = await pageOf(reads, { limit: 1, before: null, project: null });
    assert.deepEqual((await pageOf(reads, { limit: 5, before: catalogCursor(tie.next), project: null })).rows.map((r) => r.key).slice(0, 2), ['t1', 't3']);
    const mine = await pageOf(reads, { limit: 10, before: null, project: 'p1' });
    assert.deepEqual([mine.total, mine.rows.map((r) => r.key)], [4, ['t1', 't3', 't5', 't7']]);
    assert.ok(mine.rows.every((r) => r.project_key === 'p1'));
  } finally {
    await pg.close();
  }
});

test('只列更早（older）：不在 topics 表的才算，第一页就从更早的起；total 是更早数、catalog_total 是全部；按号直查守专项和更早过滤', async () => {
  const { pg, ex } = await db();
  try {
    for (let i = 1; i <= 8; i += 1) await row(pg, `t${i}`, i, `话题 ${i}`, NOW - i * DAY, { project: i <= 4 ? 'p-big' : null });
    // t1..t4（大专项）和 t5 还在网页上（topics 表里有），t6..t8 是更早的
    for (const k of ['t1', 't2', 't3', 't4', 't5']) {
      await pg.query(`insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, '{}'::jsonb, $5)`,
        [k, Number(k.slice(1)), `话题 ${k.slice(1)}`, Number(k.slice(1)) <= 4 ? 'p-big' : null, NOW]);
    }
    const reads = new CatalogReads(ex);
    const first = await pageOf(reads, { limit: 2, older: true });
    assert.deepEqual([first.total, first.catalog_total, first.rows.map((r) => r.key)], [3, 8, ['t6', 't7']]);
    const second = await pageOf(reads, { limit: 2, older: true, before: catalogCursor(first.next) });
    assert.deepEqual([second.total, second.catalog_total, second.rows.map((r) => r.key), second.next], [null, null, ['t8'], null]);
    const big = await pageOf(reads, { limit: 200, older: true, project: 'p-big' });
    assert.deepEqual([big.total, big.catalog_total, big.rows, big.next], [0, 4, [], null], '成员全在近期的大专项：更早 0 个');
    const plain = await pageOf(reads, { limit: 2 });
    assert.deepEqual([plain.total, plain.catalog_total], [8, 8], '不带 older 两个数一样');
    assert.deepEqual((await pageOf(reads, { limit: 50, number: 7 })).rows.map((r) => r.key), ['t7']);
    const byNum = await pageOf(reads, { limit: 50, number: 2 });
    assert.deepEqual([byNum.rows.map((r) => r.key), byNum.next, byNum.total, 'catalog_total' in byNum], [['t2'], null, 1, false]);
    assert.deepEqual((await pageOf(reads, { limit: 50, number: 2, older: true })).rows, [], '近期的不算更早');
    assert.deepEqual((await pageOf(reads, { limit: 50, number: 2, project: 'p-big' })).rows.map((r) => r.key), ['t2']);
    assert.deepEqual((await pageOf(reads, { limit: 50, number: 7, project: 'p-big' })).rows, []);
  } finally {
    await pg.close();
  }
});

test('表还没建：列表 ready=false 一行没有，搜索退回读历史话题目录，结果的形状不变', async () => {
  const { pg, ex } = await db({ withCatalog: false });
  try {
    await archive(pg, [{ key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '远程开发机', at: NOW - 40 * DAY }]);
    assert.deepEqual(await pageOf(new CatalogReads(ex), { limit: 50, before: null, project: null }), { rows: [], next: null, total: null, ready: false });
    const s = new SearchReads(ex);
    const found = await s.search('T178');
    assert.deepEqual(found.archived, [{ key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '远程开发机', at: NOW - 40 * DAY }]);
    assert.deepEqual((await s.search('远程开发机')).archived.map((r) => r.key), ['old178']);
  } finally {
    await pg.close();
  }
});

test('搜索的老话题：表里有行就读它（不再读目录），网页上有对话的不重复列，号对上的排前面，专项名也算', async () => {
  const { pg, ex } = await db();
  try {
    await pg.query(`insert into projects(key, title, data, updated_at) values ('p1', '产品打磨', '{}'::jsonb, 0)`);
    await pg.query(`insert into topics(key, number, title, data, updated_at) values ('live9', 9, '还在网页上', '{}'::jsonb, $1)`, [NOW]);
    await row(pg, 'live9', 9, '还在网页上', NOW);
    await row(pg, 'old178', 178, '读 codex 线程进展', NOW - 40 * DAY, { essence: '远程开发机' });
    await row(pg, 'old312', 312, 'frontier 相关', NOW - 35 * DAY, { project: 'p1' });
    await row(pg, 'old900', 900, '第 178 次对账', NOW - 50 * DAY);
    // 表里有行以后，目录里的不再出现
    await archive(pg, [{ key: 'gone', number: 1, title: '只在目录里', project: '', essence: '', at: NOW - 60 * DAY }]);
    const s = new SearchReads(ex);
    assert.deepEqual((await s.search('T178')).archived.map((r) => r.key), ['old178'], 'T 号只认号');
    assert.deepEqual((await s.search('178')).archived.map((r) => r.key), ['old178', 'old900'], '号对上的在前，字面中的在后');
    await row(pg, 'nonum', null, '11-178 周会纪要', NOW - 10 * DAY);
    assert.deepEqual((await s.search('178')).archived.map((r) => r.key), ['old178', 'nonum', 'old900'], '没号的老话题不排到号对上的前面，和别的字面命中一起按时间排');
    assert.deepEqual((await s.search('T9')).archived, [], '网页上还在的不列');
    const project = (await s.search('产品打磨 frontier')).archived;
    assert.deepEqual(project, [
      { key: 'old312', number: 312, title: 'frontier 相关', project: '产品打磨', essence: '', at: NOW - 35 * DAY, chat: '', project_key: 'p1' },
    ], '带上群聊键和专项键，⌘K 按范围筛用');
    await row(pg, 'oldgrp', 313, '群里 frontier 复盘', NOW - 36 * DAY, { chat: 'g-9' });
    const grp = (await s.search('frontier 复盘')).archived;
    assert.deepEqual(grp.map((r) => [r.key, r.chat, r.project_key]), [['oldgrp', 'g-9', null]]);
    assert.deepEqual((await s.search('只在目录里')).archived, []);
    assert.deepEqual((await s.search('远程 开发机')).archived.map((r) => r.key), ['old178'], '要点也算，每个词都要中');
  } finally {
    await pg.close();
  }
});

test('搜索页话题：同名专项下 79、80、81 个只中专项名的新话题挤不掉标题真命中的老话题；纯数字号对上的先排再限量', async () => {
  const topic = (pg, key, number, title, at, project = null) => pg.query(
    `insert into topics(key, number, title, project_key, data, updated_at) values ($1, $2, $3, $4, '{}'::jsonb, $5)`, [key, number, title, project, at]);
  for (const n of [79, 80, 81]) {
    const { pg, ex } = await db();
    try {
      await pg.query(`insert into projects(key, title, data, updated_at) values ('pc', '成本结算', '{}'::jsonb, $1)`, [NOW]);
      // 专项名叫“成本结算”，下面 n 个较新的话题标题和要点都不含这个词
      for (let i = 0; i < n; i += 1) await topic(pg, `pc-${i}`, 1000 + i, `周报 ${i}`, NOW - i, 'pc');
      await topic(pg, 'fix', 77, '成本结算修正', NOW - 30 * DAY);
      const found = await new SearchReads(ex).search('成本结算');
      assert.deepEqual(found.groups.map((g) => [g.topic_key, g.fields]), [['fix', ['title']]], `${n} 个同名专项话题时标题命中照样在`);
      assert.deepEqual(found.projects.map((p) => p.key), ['pc'], '专项本身照旧列出来');
      assert.equal(found.more, false);
      const both = await new SearchReads(ex).search('成本结算 修正');
      assert.deepEqual(both.groups.map((g) => g.topic_key), ['fix'], '几个词都要中：多词照旧全中才算');
    } finally {
      await pg.close();
    }
  }
  const { pg, ex } = await db();
  try {
    // 100 个更新的话题标题里带“12”，T12 自己最旧：号对上的先排再取前 80 个
    for (let i = 0; i < 100; i += 1) await topic(pg, `v-${i}`, 2000 + i, `第 12 版改稿 ${i}`, NOW - i);
    await topic(pg, 'twelve', 12, '读写分离', NOW - 90 * DAY);
    await topic(pg, 'nonum', null, '12 号会议纪要', NOW - 91 * DAY);
    const found = await new SearchReads(ex).search('12');
    assert.equal(found.groups[0].topic_key, 'twelve', '纯数字号对上的排第一');
    assert.deepEqual(found.groups[0].fields, ['number']);
    assert.equal(found.groups.length, 40, '页面最多给 40 组');
    assert.equal(found.more, true);
  } finally {
    await pg.close();
  }
});

test('搜索分组带群聊键：话题级命中和只有正文命中的分组都写 chat（私聊是空串），⌘K 限定管家不用等近期快照', async () => {
  const { pg, ex } = await db();
  try {
    const topic = (key, number, title, data) => pg.query(
      `insert into topics(key, number, title, data, updated_at) values ($1, $2, $3, $4::jsonb, $5)`, [key, number, title, JSON.stringify(data), NOW]);
    await topic('g1', 501, '对账群话题', { chat: { key: 'oc_team', name: '对账群' } });
    await topic('d1', 502, '对账私聊', {});
    await topic('g2', 503, '周会', { chat: { key: 'oc_week', name: '周会群' } });
    await pg.query(`insert into turns(key, topic_key, seq, role, body, data) values ('g2-1', 'g2', 1, 'agent', '会上提到对账口径', '{}'::jsonb)`);
    const found = await new SearchReads(ex).search('对账');
    const chats = Object.fromEntries(found.groups.map((g) => [g.topic_key, g.chat]));
    assert.deepEqual(chats, { g1: 'oc_team', d1: '', g2: 'oc_week' });
  } finally {
    await pg.close();
  }
});

test('表在但还没有行（Covey 还没推过）：搜索照旧读历史话题目录', async () => {
  const { pg, ex } = await db();
  try {
    await archive(pg, [{ key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '', at: NOW - 40 * DAY }]);
    const s = new SearchReads(ex);
    assert.deepEqual((await s.search('T178')).archived.map((r) => r.key), ['old178']);
    await row(pg, 'old178', 178, '读 codex 线程进展', NOW - 40 * DAY);
    await row(pg, 'old200', 200, '新推上来的', NOW - 41 * DAY);
    assert.deepEqual((await s.search('T200')).archived.map((r) => r.key), ['old200'], '有了行就读表');
  } finally {
    await pg.close();
  }
});

test('1 万个话题：第一页、翻到深处和搜索的耗时（打印出来，断言只防退化到秒级）', async () => {
  const { pg, ex } = await db();
  try {
    const N = 10_000;
    const keys = Array.from({ length: N }, (_, i) => i.toString(16).padStart(32, '0'));
    for (let start = 0; start < N; start += 1000) {
      const part = keys.slice(start, start + 1000).map((key, j) => ({
        key, number: start + j + 1, title: `话题 ${start + j + 1} 对账与部署`, project_key: (start + j) % 10 === 0 ? 'p1' : null,
        essence: '把账单迁到新库，对账一致'.repeat(4), at: NOW - (start + j) * 600, chat: '', rev: 'r', ver: 1, data: {},
      }));
      await pg.query(`insert into topic_catalog(key, number, title, project_key, essence, at, chat, rev, ver, data)
        select x.key, x.number, x.title, x.project_key, x.essence, x.at, x.chat, x.rev, x.ver, x.data
        from jsonb_to_recordset($1::jsonb) as x(key text, number integer, title text, project_key text, essence text, at double precision,
          chat text, rev text, ver bigint, data jsonb)`, [JSON.stringify(part)]);
    }
    // 最新的 2000 个也在 topics 表里（近期话题），更早的第一页要越过它们
    await pg.query(`insert into topics(key, number, title, data, updated_at)
      select x.key, x.number, x.key, '{}'::jsonb, 0 from jsonb_to_recordset($1::jsonb) as x(key text, number integer)`,
    [JSON.stringify(keys.slice(0, 2000).map((key, i) => ({ key, number: i + 1 })))]);
    const reads = new CatalogReads(ex);
    const timed = async (fn) => {
      const t0 = performance.now();
      const out = await fn();
      return [out, performance.now() - t0];
    };
    const [first, firstMs] = await timed(() => pageOf(reads, { limit: 50, before: null, project: null }));
    assert.equal(first.total, N);
    let cursor = catalogCursor(first.next);
    let pages = 1;
    let deepMs = 0;
    while (cursor && pages < 150) {
      const [next, ms] = await timed(() => pageOf(reads, { limit: 50, before: cursor, project: null }));
      deepMs = ms;
      cursor = next.next ? catalogCursor(next.next) : null;
      pages += 1;
    }
    const [mine, projectMs] = await timed(() => pageOf(reads, { limit: 50, before: null, project: 'p1' }));
    assert.equal(mine.total, N / 10);
    const [older, olderMs] = await timed(() => pageOf(reads, { limit: 200, older: true }));
    assert.deepEqual([older.total, older.catalog_total, older.rows[0].number], [N - 2000, N, 2001]);
    const [exact, exactMs] = await timed(() => pageOf(reads, { limit: 50, number: 9876 }));
    assert.deepEqual(exact.rows.map((r) => r.number), [9876]);
    const s = new SearchReads(ex);
    const [byNumber, numberMs] = await timed(() => s.search('T9876'));
    assert.deepEqual(byNumber.archived.map((r) => r.number), [9876]);
    const [byWord, wordMs] = await timed(() => s.search('对账 部署'));
    assert.equal(byWord.archived.length > 0, true);
    const line = `1 万行：第一页 ${firstMs.toFixed(1)} ms，第 ${pages} 页 ${deepMs.toFixed(1)} ms，按专项第一页 ${projectMs.toFixed(1)} ms，`
      + `更早第一页（越过 2000 个近期）${olderMs.toFixed(1)} ms，按号直查 ${exactMs.toFixed(1)} ms，`
      + `搜 T 号 ${numberMs.toFixed(1)} ms，搜两个词 ${wordMs.toFixed(1)} ms`;
    console.log(line);
    for (const ms of [firstMs, deepMs, projectMs, olderMs, exactMs, numberMs, wordMs]) assert.ok(ms < 3000, line);
  } finally {
    await pg.close();
  }
});

test('按号单条直查（findByNumber，v115）：命中返回完整目录行，缺失返回 null，表未建时安全降级返回 null', async () => {
  const { pg, ex } = await db();
  try {
    await row(pg, 'cat1402', 1402, '历史迁移排查', NOW - 45 * DAY, { project: 'p1', essence: '查清原因', chat: '' });
    const reads = new CatalogReads(ex);
    assert.deepEqual(await reads.findByNumber(1402), {
      key: 'cat1402',
      number: 1402,
      title: '历史迁移排查',
      project_key: 'p1',
      essence: '查清原因',
      at: NOW - 45 * DAY,
      chat: '',
    });
    assert.equal(await reads.findByNumber(9999), null);
  } finally {
    await pg.close();
  }

  const missing = await db({ withCatalog: false });
  try {
    assert.equal(await new CatalogReads(missing.ex).findByNumber(1402), null, 'topic_catalog 尚未建表时不得抛错');
  } finally {
    await missing.pg.close();
  }
});
