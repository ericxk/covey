// 话题索引（数据约定 v103）：topic_catalog 表的分页列表、游标、按专项筛，和搜索里老话题那一组改读它（表空或没建时退回读历史话题目录），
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
    const first = await reads.page({ limit: 3, before: null, project: null });
    assert.equal(first.ready, true);
    assert.equal(first.total, 7);
    assert.deepEqual(first.rows.map((r) => r.key), ['t2', 't1', 't3'], '同一时刻的 t1、t2 按 key 倒序');
    assert.deepEqual(first.rows[0], { key: 't2', number: 2, title: '话题 2', project_key: null, essence: '', at: NOW, chat: '' });
    assert.equal(first.next, `${NOW - 3 * DAY}_t3`);
    const second = await reads.page({ limit: 3, before: catalogCursor(first.next), project: null });
    assert.equal(second.total, null, '翻页不再数一遍');
    assert.deepEqual(second.rows.map((r) => r.key), ['t4', 't5', 't6']);
    assert.equal(second.rows[0].chat, 'g-1');
    const third = await reads.page({ limit: 3, before: catalogCursor(second.next), project: null });
    assert.deepEqual(third.rows.map((r) => r.key), ['t7']);
    assert.equal(third.next, null);
    // 游标停在同一时刻的两行中间：剩下那一行照样在下一页
    const tie = await reads.page({ limit: 1, before: null, project: null });
    assert.deepEqual((await reads.page({ limit: 5, before: catalogCursor(tie.next), project: null })).rows.map((r) => r.key).slice(0, 2), ['t1', 't3']);
    const mine = await reads.page({ limit: 10, before: null, project: 'p1' });
    assert.deepEqual([mine.total, mine.rows.map((r) => r.key)], [4, ['t1', 't3', 't5', 't7']]);
    assert.ok(mine.rows.every((r) => r.project_key === 'p1'));
  } finally {
    await pg.close();
  }
});

test('表还没建：列表 ready=false 一行没有，搜索退回读历史话题目录，结果的形状不变', async () => {
  const { pg, ex } = await db({ withCatalog: false });
  try {
    await archive(pg, [{ key: 'old178', number: 178, title: '读 codex 线程进展', project: '', essence: '远程开发机', at: NOW - 40 * DAY }]);
    assert.deepEqual(await new CatalogReads(ex).page({ limit: 50, before: null, project: null }), { rows: [], next: null, total: null, ready: false });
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
    assert.deepEqual((await s.search('T9')).archived, [], '网页上还在的不列');
    const project = (await s.search('产品打磨 frontier')).archived;
    assert.deepEqual(project, [{ key: 'old312', number: 312, title: 'frontier 相关', project: '产品打磨', essence: '', at: NOW - 35 * DAY }]);
    assert.deepEqual((await s.search('只在目录里')).archived, []);
    assert.deepEqual((await s.search('远程 开发机')).archived.map((r) => r.key), ['old178'], '要点也算，每个词都要中');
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
    const reads = new CatalogReads(ex);
    const timed = async (fn) => {
      const t0 = performance.now();
      const out = await fn();
      return [out, performance.now() - t0];
    };
    const [first, firstMs] = await timed(() => reads.page({ limit: 50, before: null, project: null }));
    assert.equal(first.total, N);
    let cursor = catalogCursor(first.next);
    let pages = 1;
    let deepMs = 0;
    while (cursor && pages < 150) {
      const [next, ms] = await timed(() => reads.page({ limit: 50, before: cursor, project: null }));
      deepMs = ms;
      cursor = next.next ? catalogCursor(next.next) : null;
      pages += 1;
    }
    const [mine, projectMs] = await timed(() => reads.page({ limit: 50, before: null, project: 'p1' }));
    assert.equal(mine.total, N / 10);
    const s = new SearchReads(ex);
    const [byNumber, numberMs] = await timed(() => s.search('T9876'));
    assert.deepEqual(byNumber.archived.map((r) => r.number), [9876]);
    const [byWord, wordMs] = await timed(() => s.search('对账 部署'));
    assert.equal(byWord.archived.length > 0, true);
    const line = `1 万行：第一页 ${firstMs.toFixed(1)} ms，第 ${pages} 页 ${deepMs.toFixed(1)} ms，按专项第一页 ${projectMs.toFixed(1)} ms，`
      + `搜 T 号 ${numberMs.toFixed(1)} ms，搜两个词 ${wordMs.toFixed(1)} ms`;
    console.log(line);
    for (const ms of [firstMs, deepMs, projectMs, numberMs, wordMs]) assert.ok(ms < 3000, line);
  } finally {
    await pg.close();
  }
});
