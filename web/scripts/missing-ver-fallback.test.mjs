// 服务端老库缺 ver 列 / 缺 sync_tombstones 表（42703 / 42P01）平滑降级，与自托管 build.sh 原子构建标记防误判测试
// 跑：npm run test:missing-ver
import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { SnapshotReads } from '../server/modules/workbench/workbench.snapshot.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { missingColumn, missingTable } from '../server/modules/workbench/workbench.util.ts';

const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const TS = 'timestamptz(3) NOT NULL DEFAULT CURRENT_TIMESTAMP';

// 模拟 v76 之前未跑迁移的老库：不含 ver 列，不含 sync_tombstones 表
const LEGACY_SCHEMA = [
  `CREATE TABLE projects (
    key varchar(128) PRIMARY KEY, title text NOT NULL DEFAULT '', status varchar(16) NOT NULL DEFAULT '在做',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE topics (
    key varchar(128) PRIMARY KEY, project_key varchar(128), number integer, title text NOT NULL DEFAULT '',
    state varchar(16) NOT NULL DEFAULT '空闲', unseen boolean NOT NULL DEFAULT false, rev varchar(64) NOT NULL DEFAULT '',
    data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE turns (
    key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, seq integer NOT NULL DEFAULT 0,
    role varchar(16) NOT NULL DEFAULT 'agent', status varchar(16) NOT NULL DEFAULT 'done', body text NOT NULL DEFAULT '',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE questions (
    key varchar(160) PRIMARY KEY, topic_key varchar(128) NOT NULL, turn_key varchar(160), state varchar(16) NOT NULL DEFAULT 'open',
    rev varchar(64) NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE outbox (
    seq bigserial, op_id varchar(64) PRIMARY KEY, kind varchar(16) NOT NULL, topic_key varchar(128), project_key varchar(128),
    payload jsonb NOT NULL DEFAULT '{}'::jsonb, state varchar(16) NOT NULL DEFAULT 'new', message text NOT NULL DEFAULT '',
    acked_at timestamptz(3), _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE sync_state (
    name varchar(64) PRIMARY KEY, value jsonb NOT NULL DEFAULT '{}'::jsonb, _created_at ${TS}, _updated_at ${TS})`,
  `CREATE TABLE collabs (
    key varchar(128) PRIMARY KEY, integrator varchar(128) NOT NULL DEFAULT '', state varchar(24) NOT NULL DEFAULT 'open',
    rev text NOT NULL DEFAULT '', data jsonb NOT NULL DEFAULT '{}'::jsonb, updated_at double precision NOT NULL DEFAULT 0,
    _created_at ${TS}, _updated_at ${TS})`,
];

async function makeLegacyDb() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${LEGACY_SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  return {
    pg,
    db: {
      execute(query) {
        const { sql, params } = dialect.sqlToQuery(query);
        return pg.query(sql, params);
      },
    },
  };
}

test('missingTable 与 missingColumn 各自严格区分 42P01 与 42703', () => {
  assert.equal(missingTable({ code: '42P01' }), true);
  assert.equal(missingTable({ cause: { code: '42P01' } }), true);
  assert.equal(missingTable({ code: '42703' }), false);
  assert.equal(missingColumn({ code: '42703' }), true);
  assert.equal(missingColumn({ cause: { code: '42703' } }), true);
  assert.equal(missingColumn({ code: '42P01' }), false);
});

test('老库缺 ver 列与 sync_tombstones 表时：SnapshotReads 与 RoomReads 平滑降级，不报 42703/500', async () => {
  const { pg, db } = await makeLegacyDb();
  try {
    const nowS = Math.floor(Date.now() / 1000);
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ($1, $2, '在做', 'pr1', $3::jsonb, $4)",
      ['p1', '老库专项', JSON.stringify({ title: '老库专项', lead_topic_key: 'lead1', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, NULL, '管家', '空闲', false, 'b1', $2::jsonb, $3)",
      ['butler1', JSON.stringify({ kind: 'butler', title: '管家', state: '空闲', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, 'p1', 12, '老库话题', '等你', false, 't1', $2::jsonb, $3)",
      ['t1', JSON.stringify({ kind: 'topic', project_key: 'p1', title: '老库话题', state: '等你', tone: 'waiting', updated_at: nowS }), nowS],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 't1', 1, 'agent', 'done', '老库轮次', 'u1', $2::jsonb)",
      ['t1:1', JSON.stringify({ topic_key: 't1', seq: 1, role: 'agent', status: 'done', started_at: nowS - 20, ended_at: nowS - 10, relayed_at: nowS - 10 })],
    );
    await pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, 'butler1', 1, 'agent', 'done', '管家回答', 'bu1', $2::jsonb)",
      ['butler1:1', JSON.stringify({ topic_key: 'butler1', seq: 1, role: 'agent', status: 'done', started_at: nowS - 15, ended_at: nowS - 5 })],
    );
    await pg.query(
      "INSERT INTO questions(key, topic_key, turn_key, state, rev, data) VALUES ('q1', 't1', 't1:1', 'open', 'qr1', $1::jsonb)",
      [JSON.stringify({ topic_key: 't1', questions: [{ header: '确认', question: '继续？', options: [] }] })],
    );

    const snaps = new SnapshotReads(db);
    const full = await snaps.snapshotFor(null, { compact: true, rev: '' });
    assert.equal(full.topics.length, 2);
    assert.equal(full.topics.find((t) => t.key === 't1')?.title, '老库话题');
    assert.equal(full.topics.find((t) => t.key === 't1')?.ver, undefined);
    assert.equal(full.projects[0]?.title, '老库专项');
    assert.equal(full.questions?.length, 1);

    // 增量快照同时缺 sync_tombstones 与 ver 列：平滑返回 partial 且不抛错
    const sinceIso = new Date(Date.now() - 120_000).toISOString();
    const delta = await snaps.snapshotFor(sinceIso, { pinc: true, compact: true });
    assert.equal(delta.partial, true);
    assert.equal(delta.deleted, undefined);

    // 话题轮次（初读 + 增量）均平滑降级
    const tFull = await snaps.turns('t1', null, null, { limit: 20 });
    assert.equal(tFull.topic.title, '老库话题');
    assert.equal(tFull.turns[0]?.body, '老库轮次');
    assert.equal(tFull.question?.token, 'q1');
    const tDelta = await snaps.turns('t1', 0, sinceIso);
    assert.equal(tDelta.turns.length, 1);
    assert.equal(tDelta.deleted, undefined);

    // 大厅初读、分页与增量均平滑降级
    const rooms = new RoomReads(db);
    const rInit = await rooms.room(null);
    assert.ok(rInit.turns.some((u) => u.key === 'butler1:1'));
    const rPage = await rooms.room(null, { limit: 10 });
    assert.ok(rPage.turns.some((u) => u.key === 'butler1:1'));
    const rDelta = await rooms.room(sinceIso);
    assert.equal(rDelta.deleted, undefined);
  } finally {
    await pg.close();
  }
});

test('build.sh：构建失败不写新版本标记也不删旧产物，成功后原子切换并写版本标记', () => {
  const root = mkdtempSync(join(tmpdir(), 'covey-selfhost-build-'));
  try {
    const binDir = join(root, 'bin');
    const target = join(root, 'target');
    const webV1 = join(root, 'rel-v1', 'web');
    const webV2 = join(root, 'rel-v2', 'web');
    mkdirSync(binDir, { recursive: true });
    const realBuildSh = readFileSync(join(WEB_ROOT, 'deploy/selfhost/build.sh'), 'utf8');

    const seedWeb = (dir, versionTag) => {
      mkdirSync(join(dir, 'deploy/selfhost'), { recursive: true });
      mkdirSync(join(dir, 'scripts'), { recursive: true });
      writeFileSync(join(dir, 'deploy/selfhost/build.sh'), realBuildSh);
      chmodSync(join(dir, 'deploy/selfhost/build.sh'), 0o755);
      writeFileSync(join(dir, 'scripts/sync-avatars.mjs'), 'process.exit(0);\n');
      writeFileSync(join(dir, 'package.json'), JSON.stringify({ name: 'fake-web', version: versionTag }));
      writeFileSync(join(dir, 'package-lock.json'), JSON.stringify({ lockfileVersion: 3, tag: 'same-lock' }));
      writeFileSync(join(dir, '.env.example'), `VER=${versionTag}\n`);
    };
    seedWeb(webV1, 'v1');
    seedWeb(webV2, 'v2');

    // 假 npm：根据 FAKE_NPM_MODE 模拟 ci/build 成功或失败
    const fakeNpm = join(binDir, 'npm');
    writeFileSync(fakeNpm, `#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "ci" ]; then
  if [ "\${FAKE_NPM_MODE:-ok}" = "fail-ci" ]; then
    echo "simulated npm ci failure" >&2
    exit 1
  fi
  mkdir -p node_modules
  exit 0
fi
if [ "$1" = "run" ]; then
  if [ "\${FAKE_NPM_MODE:-ok}" = "fail-build" ]; then
    echo "simulated build failure" >&2
    exit 1
  fi
  mkdir -p dist-selfhost/server/selfhost dist-selfhost/client
  VER="$(cat .env 2>/dev/null || echo unknown)"
  printf '%s\\n' "$VER" > dist-selfhost/server/selfhost/main.js
  printf '<html>%s</html>\\n' "$VER" > dist-selfhost/client/index.html
  exit 0
fi
exit 0
`);
    chmodSync(fakeNpm, 0o755);

    const runBuild = (webDir, mode) => execFileSync(
      'bash',
      [join(webDir, 'deploy/selfhost/build.sh'), target],
      {
        env: { ...process.env, PATH: `${binDir}:${process.env.PATH}`, FAKE_NPM_MODE: mode },
        encoding: 'utf8',
        stdio: 'pipe',
      },
    );

    // 1. 首次构建失败：不写 source 标记，不留 dist-selfhost，仍允许下次重试
    assert.throws(() => runBuild(webV1, 'fail-build'), /simulated build failure/u);
    const markPath = join(target, '.covey-selfhost-build');
    assert.equal(existsSync(markPath), true);
    assert.equal(readFileSync(markPath, 'utf8').includes(`source ${webV1}`), false, '失败后绝不可写入 source 版本标记');
    assert.equal(existsSync(join(target, 'dist-selfhost')), false);

    // 2. 首次构建成功：写入 v1 产物和 v1 source 标记，并保留 data/logs
    mkdirSync(join(target, 'data'), { recursive: true });
    writeFileSync(join(target, 'data/keep.txt'), 'keep-me');
    runBuild(webV1, 'ok');
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV1}`);
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v1');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');

    // 3. 升级到 v2 中途构建失败：旧 v1 dist-selfhost、旧 v1 标记与 data/ 全部完好无损
    assert.throws(() => runBuild(webV2, 'fail-build'), /simulated build failure/u);
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV1}`, '升级失败后标记仍停留在 v1，不会被误判成 v2');
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v1', '旧线上产物保持完好');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');

    // 4. 修复后重试升级到 v2 成功：原子切换为 v2 产物并更新标记为 v2
    runBuild(webV2, 'ok');
    assert.equal(readFileSync(markPath, 'utf8').trim(), `covey web selfhost build; source ${webV2}`);
    assert.equal(readFileSync(join(target, 'dist-selfhost/server/selfhost/main.js'), 'utf8').trim(), 'VER=v2');
    assert.equal(readFileSync(join(target, 'data/keep.txt'), 'utf8'), 'keep-me');
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});
