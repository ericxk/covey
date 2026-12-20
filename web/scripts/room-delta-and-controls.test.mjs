// 房间接口回归测试：roomDelta/roomPage 游标 60 秒重叠防漏行、waiting 态保留 steps/progress_notes、
// 放行控制类 outbox（排除按需拉取类）、以及 roomPage liveKeysSql 并行支线 track/track_seq 排序。
// 跑：node --import ./scripts/alias.mjs --test scripts/room-delta-and-controls.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { RoomReadStore } from '../server/modules/workbench/workbench.room-read.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { CURSOR_OVERLAP_S } from '../server/modules/workbench/workbench.snapshot.ts';

async function makeDb() {
  const pg = new PGlite();
  await pg.waitReady;
  await pg.exec(`${SCHEMA.join(';\n')};`);
  const dialect = new PgDialect();
  const captured = [];
  const db = {
    execute(query) {
      const { sql, params } = dialect.sqlToQuery(query);
      captured.push({ text: sql, params });
      return pg.query(sql, params);
    },
  };
  return { pg, db, captured };
}

test('roomPage 与 roomDelta 游标保留 60 秒重叠窗口，并发晚提交终态行与高水位协作不会导致漏行', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = Math.floor(Date.now() / 1000) - 300;
    const L1 = 'lead_overlap_key';
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '测试专项', '在做', 'rp1', $1::jsonb, $2)",
      [JSON.stringify({ title: '测试专项', lead_topic_key: L1, updated_at: t0 }), t0],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, title, state, unseen, rev, data, updated_at) VALUES ($1, 'p1', '负责人', '空闲', false, 'rt1', $2::jsonb, $3)",
      [L1, JSON.stringify({ kind: 'lead', project_key: 'p1', title: '负责人', updated_at: t0 }), t0],
    );
    await pg.query(
      `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data, _updated_at)
       VALUES ($1, $2, 1, 'agent', 'done', '第一轮', 'r1', $3::jsonb, now() - interval '2 seconds')`,
      [`${L1}:1`, L1, JSON.stringify({ started_at: t0 + 10, ended_at: t0 + 15, feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 15 })],
    );
    // 协作行 _updated_at 为当前时刻，旧代码会直接把它抬成 cursor 导致稍早开始、稍晚提交的轮次永久漏行
    await pg.query(
      `INSERT INTO collabs(key, integrator, state, rev, data, updated_at, _updated_at)
       VALUES ('c1', $1, 'open', 'rc1', $2::jsonb, $3, now())`,
      [L1, JSON.stringify({ integrator: L1, helpers: [], state: 'open', updated_at: t0 + 20 }), t0 + 20],
    );

    const rooms = new RoomReads(db, new RoomReadStore(db));
    const beforeMs = Date.now();
    const page = await rooms.room(null, { limit: 40 }, 'p1', { scope: 'lead' });
    assert.ok(typeof page.cursor === 'string');
    const pageCursorMs = Date.parse(page.cursor);
    assert.ok(
      beforeMs - pageCursorMs >= (CURSOR_OVERLAP_S - 5) * 1000,
      `roomPage cursor 必须往前留约 ${CURSOR_OVERLAP_S} 秒重叠，实际差值 ${Math.round((beforeMs - pageCursorMs) / 1000)}s`,
    );

    // 模拟并发事务：该终态行的语句时间戳早于上面那条协作 10 秒，但在首次 roomPage 之后才提交可见
    await pg.query(
      `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data, _updated_at)
       VALUES ($1, $2, 2, 'agent', 'done', '并发晚提交终态行', 'r2', $3::jsonb, now() - interval '10 seconds')`,
      [`${L1}:2`, L1, JSON.stringify({ started_at: t0 + 20, ended_at: t0 + 25, feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 25 })],
    );

    const delta = await rooms.room(page.cursor, {}, 'p1', { scope: 'lead' });
    assert.ok(
      delta.turns.some((u) => u.key === `${L1}:2`),
      'roomDelta 必须凭 60 秒重叠游标补齐并发晚提交的终态行',
    );
    assert.ok(typeof delta.cursor === 'string');
    const deltaCursorMs = Date.parse(delta.cursor);
    assert.ok(
      Date.now() - deltaCursorMs >= (CURSOR_OVERLAP_S - 5) * 1000,
      `roomDelta cursor 必须同样往前留约 ${CURSOR_OVERLAP_S} 秒重叠`,
    );
  } finally {
    await pg.close();
  }
});

test('ROOM_TURN_DATA 在 running 与 waiting 态保留完整 steps 与 progress_notes，仅对终态裁剪', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = Math.floor(Date.now() / 1000) - 100;
    const B = 'butler_steps_key';
    await pg.query(
      "INSERT INTO topics(key, project_key, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, '管家', '在做', false, 'rtb', $2::jsonb, $3)",
      [B, JSON.stringify({ kind: 'butler', title: '管家', updated_at: t0 }), t0],
    );
    const steps = [
      { id: 's1', kind: 'read', label: '读取文件：a.ts', started_at: t0 + 1, ended_at: t0 + 2, status: 'done' },
      { id: 's2', kind: 'command', label: '执行命令：pytest', started_at: t0 + 2, ended_at: t0 + 4, status: 'done' },
    ];
    const notes = [{ id: 'n1', at: t0 + 1, text: '先检查配置' }];
    const addTurn = (key, seq, status, at) => pg.query(
      `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data, _updated_at)
       VALUES ($1, $2, $3, 'agent', $4, $5, $6, $7::jsonb, now())`,
      [key, B, seq, status, `body-${status}`, `rev-${key}`, JSON.stringify({ steps, total_steps: 2, progress_notes: notes, started_at: at, room_at: at, feed_scopes: ['butler', 'activity'] })],
    );
    await addTurn(`${B}:1`, 1, 'done', t0 + 10);
    await addTurn(`${B}:2`, 2, 'waiting', t0 + 20);
    await addTurn(`${B}:3`, 3, 'running', t0 + 30);

    const rooms = new RoomReads(db, new RoomReadStore(db));
    const page = await rooms.room(null, { limit: 20 }, null, { scope: 'butler' });
    const sinceOld = new Date(Date.now() - 120_000).toISOString();
    const delta = await rooms.room(sinceOld, {}, null, { scope: 'butler' });

    for (const [label, res] of [['roomPage', page], ['roomDelta', delta]]) {
      const doneT = res.turns.find((u) => u.key === `${B}:1`);
      const waitT = res.turns.find((u) => u.key === `${B}:2`);
      const runT = res.turns.find((u) => u.key === `${B}:3`);
      assert.ok(doneT && waitT && runT, `${label} 应返回全部 3 条轮次`);
      assert.equal(doneT.steps, undefined, `${label} 终态 done 应继续剥离 steps`);
      assert.equal(doneT.steps_count, 2);
      assert.equal(waitT.steps?.length, 2, `${label} waiting 态必须保留完整 steps`);
      assert.equal(waitT.progress_notes?.length, 1, `${label} waiting 态必须保留 progress_notes`);
      assert.equal(runT.steps?.length, 2, `${label} running 态必须保留完整 steps`);
      assert.equal(runT.progress_notes?.length, 1, `${label} running 态必须保留 progress_notes`);
    }
  } finally {
    await pg.close();
  }
});

test('roomPage 与 roomDelta 放行控制类 outbox（stop/recover/revisit_cancel/bg_stop/answer），排除按需拉取类', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = Math.floor(Date.now() / 1000) - 60;
    const B = 'butler_ctrl_key';
    const L1 = 'lead_ctrl_key';
    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '控制测试', '在做', 'rp1', $1::jsonb, $2)",
      [JSON.stringify({ title: '控制测试', lead_topic_key: L1, updated_at: t0 }), t0],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, '管家', '在做', false, 'rtb', $2::jsonb, $3), ($4, 'p1', '负责人', '在做', false, 'rtl', $5::jsonb, $3)",
      [B, JSON.stringify({ kind: 'butler', title: '管家', updated_at: t0 }), t0, L1, JSON.stringify({ kind: 'lead', project_key: 'p1', title: '负责人', updated_at: t0 })],
    );

    const addOp = (opId, kind, topicKey, projectKey, payload = {}) => pg.query(
      "INSERT INTO outbox(op_id, kind, topic_key, project_key, payload, state) VALUES ($1, $2, $3, $4, $5::jsonb, 'new')",
      [opId, kind, topicKey, projectKey, JSON.stringify(payload)],
    );
    for (const kind of ['say', 'stop', 'recover', 'revisit_cancel', 'bg_stop', 'answer']) {
      await addOp(`b-${kind}`, kind, B, null, kind === 'say' ? { text: '你好', target_room: 'butler' } : { job_id: 1 });
      await addOp(`l-${kind}`, kind, L1, 'p1', kind === 'say' ? { text: '查一下', target_room: 'lead:p1' } : { job_id: 2 });
    }
    await addOp('b-steps', 'steps_fetch', B, null, { job_id: 1 });
    await addOp('l-art', 'artifact_fetch', L1, 'p1', { job_id: 2 });

    const rooms = new RoomReads(db, new RoomReadStore(db));
    const sinceOld = new Date(Date.now() - 120_000).toISOString();
    const expectedButler = ['b-answer', 'b-bg_stop', 'b-recover', 'b-revisit_cancel', 'b-say', 'b-stop'];
    const expectedLead = ['l-answer', 'l-bg_stop', 'l-recover', 'l-revisit_cancel', 'l-say', 'l-stop'];

    const bPage = await rooms.room(null, { limit: 40 }, null, { scope: 'butler' });
    const bDelta = await rooms.room(sinceOld, {}, null, { scope: 'butler' });
    assert.deepEqual(bPage.outbox.map((o) => o.op_id).sort(), expectedButler);
    assert.deepEqual(bDelta.outbox.map((o) => o.op_id).sort(), expectedButler);

    const lPage = await rooms.room(null, { limit: 40 }, 'p1', { scope: 'lead' });
    const lDelta = await rooms.room(sinceOld, {}, 'p1', { scope: 'lead' });
    assert.deepEqual(lPage.outbox.map((o) => o.op_id).sort(), expectedLead);
    assert.deepEqual(lDelta.outbox.map((o) => o.op_id).sort(), expectedLead);
  } finally {
    await pg.close();
  }
});

test('roomPage liveKeysSql 对管家并行支线按 track 与 track_seq 稳定排序', async () => {
  const { pg, db, captured } = await makeDb();
  try {
    const t0 = Math.floor(Date.now() / 1000) - 200;
    const B = 'butler_track_key';
    await pg.query(
      "INSERT INTO topics(key, project_key, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, '管家', '在做', false, 'rtb', $2::jsonb, $3)",
      [B, JSON.stringify({ kind: 'butler', title: '管家', updated_at: t0 }), t0],
    );
    // 先插 2 条较新的已完成轮次占满 limit=2 的常规页，迫使 22 条同 seq=5 的运行中并行支线走 live_keys 截断排序
    await pg.query(
      `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data)
       VALUES ($1, $2, 99, 'agent', 'done', '最新完成', 'r99', $3::jsonb),
              ($4, $2, 98, 'agent', 'done', '次新完成', 'r98', $5::jsonb)`,
      [
        `${B}:99`, B, JSON.stringify({ room_at: t0 + 99, feed_scopes: ['butler', 'activity'] }),
        `${B}:98`, JSON.stringify({ room_at: t0 + 98, feed_scopes: ['butler', 'activity'] }),
      ],
    );
    // 22 条同 seq=5 的 waiting 轮次：20 条 track=0 (key 字典序刻意大，前缀 z-)，2 条 track=2/track=3 (key 字典序刻意小，前缀 a-)
    for (let i = 0; i < 20; i += 1) {
      const k = `z-main-${String(i).padStart(2, '0')}`;
      await pg.query(
        `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data)
         VALUES ($1, $2, 5, 'agent', 'waiting', $3, $4, $5::jsonb)`,
        [k, B, `main-${i}`, `r-${k}`, JSON.stringify({ track: 0, track_seq: i + 1, room_at: t0 + 5, feed_scopes: ['butler', 'activity'] })],
      );
    }
    await pg.query(
      `INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data)
       VALUES ('a-track-2-seq1', $1, 5, 'agent', 'waiting', 't2-1', 'rt21', $2::jsonb),
              ('a-track-3-seq9', $1, 5, 'agent', 'waiting', 't3-9', 'rt39', $3::jsonb)`,
      [
        B,
        JSON.stringify({ track: 2, track_seq: 1, room_at: t0 + 5, feed_scopes: ['butler', 'activity'] }),
        JSON.stringify({ track: 3, track_seq: 9, room_at: t0 + 5, feed_scopes: ['butler', 'activity'] }),
      ],
    );

    const rooms = new RoomReads(db, new RoomReadStore(db));
    captured.length = 0;
    const page = await rooms.room(null, { limit: 2 }, null, { scope: 'butler' });
    const keys = page.turns.map((u) => u.key);
    assert.ok(
      keys.includes('a-track-3-seq9') && keys.includes('a-track-2-seq1'),
      `liveKeysSql 按 (seq, track, track_seq) 降序时高轨并行支线必须排在前 20，实际 keys=${JSON.stringify(keys.slice(0, 6))}`,
    );
    const idx3 = keys.indexOf('a-track-3-seq9');
    const idx2 = keys.indexOf('a-track-2-seq1');
    assert.ok(idx3 < idx2, `track=3 应排在 track=2 之前，实际 idx3=${idx3}, idx2=${idx2}`);
  } finally {
    await pg.close();
  }
});
