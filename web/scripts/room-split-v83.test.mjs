// Batch 2 后端分房与跨端阅读水位单测（v83）：
// 覆盖 PGlite schema 幂等初始化、/api/room 三路严格隔离（含删除 butlerToLeadCte 与旧参数兼容）、
// PUT /api/room/read 单调防回退与并发竞态、/api/snapshot room_reads/room_unread（含原房已读扣除、
// 未初始化防红点风暴、开放问题去重、上限 100 与 REV_SQL 联动）以及 outbox say target_room 校验。
// 跑：npm run test:room-split-v83
import test from 'node:test';
import assert from 'node:assert/strict';
import { PGlite } from '@electric-sql/pglite';
import { PgDialect } from 'drizzle-orm/pg-core';
import { CONTRACT_VERSION } from '../shared/api.interface.ts';
import { SCHEMA } from '../server/selfhost/schema.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { readRev } from '../server/modules/workbench/workbench.rev.ts';
import { RoomReadStore } from '../server/modules/workbench/workbench.room-read.ts';
import { RoomReads } from '../server/modules/workbench/workbench.room.ts';
import { SnapshotReads } from '../server/modules/workbench/workbench.snapshot.ts';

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

test('契约版本为 83 且自托管 PGlite SCHEMA 幂等建出 room_read_state 与两张 turns 索引', async () => {
  assert.equal(CONTRACT_VERSION, 83);
  const { pg } = await makeDb();
  try {
    // 重复执行一次 SCHEMA 确认幂等
    await pg.exec(`${SCHEMA.join(';\n')};`);
    const tbl = await pg.query("SELECT table_name FROM information_schema.tables WHERE table_name = 'room_read_state'");
    assert.equal(tbl.rows.length, 1);
    const idx = await pg.query(
      "SELECT indexname FROM pg_indexes WHERE indexname IN ('idx_turns_feed_scopes', 'idx_turns_room_at', 'idx_room_read_state_touched')",
    );
    assert.equal(idx.rows.length, 3);
  } finally {
    await pg.close();
  }
});

test('GET /api/room 三路严格隔离、role 筛选、outbox 归属与旧参数兼容，且彻底无 butlerToLead 扫描', async () => {
  const { pg, db, captured } = await makeDb();
  try {
    const t0 = 1_765_000_000;
    const B = 'butler_root_key';
    const L1 = 'lead_p1_key';
    const L2 = 'lead_p2_key';
    const T_IND = 'a'.repeat(32);
    const T_MEM = 'b'.repeat(32);
    const T_GRP = 'c'.repeat(32);
    const T_LEG = 'd'.repeat(32);

    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '数据专项', '在做', 'rp1', $1::jsonb, $2), ('p2', '前端专项', '在做', 'rp2', $3::jsonb, $2)",
      [
        JSON.stringify({ title: '数据专项', lead_topic_key: L1, updated_at: t0 }),
        t0,
        JSON.stringify({ title: '前端专项', lead_topic_key: L2, updated_at: t0 }),
      ],
    );
    const addTopic = (key, pkey, kind, title, extra = {}) => pg.query(
      'INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, $2, $3, $4, $5, false, $6, $7::jsonb, $8)',
      [key, pkey, extra.number ?? null, title, '空闲', `rt-${key}`, JSON.stringify({ kind, project_key: pkey, title, updated_at: t0, ...extra }), t0],
    );
    await addTopic(B, null, 'butler', '管家');
    await addTopic(L1, 'p1', 'lead', '数据专项');
    await addTopic(L2, 'p2', 'lead', '前端专项');
    await addTopic(T_IND, null, 'topic', '独立查单', { number: 11 });
    await addTopic(T_MEM, 'p1', 'topic', '专项子任务', { number: 12 });
    await addTopic(T_GRP, null, 'topic', '群里话题', { number: 13, chat: { key: 'oc_grp1', name: '测试群' } });
    await addTopic(T_LEG, null, 'topic', '旧格式独立话题', { number: 14 });

    const addTurn = (key, topic, seq, role, body, data) => pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, $2, $3, $4, 'done', $5, $6, $7::jsonb)",
      [key, topic, seq, role, body, `ru-${key}`, JSON.stringify(data)],
    );
    const refSend = { kind: 'project_send', from_room: 'butler', to_room: 'lead:p1', from_job_key: 'b-j1' };
    await addTurn(`${B}:1`, B, 1, 'owner', '管家问句', {
      started_at: t0 + 10, ended_at: t0 + 10, home_room: 'butler', turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 10, source_op: 'op-b1',
    });
    await addTurn(`${B}:t1-2`, B, 1, 'agent', '管家 1 号槽回复', {
      started_at: t0 + 11, ended_at: t0 + 15, track: 1, track_seq: 2, home_room: 'butler', turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 15, handoff_ref: refSend,
    });
    await addTurn(`${L1}:1`, L1, 1, 'owner', '经管家转交 p1 原话', {
      started_at: t0 + 20, ended_at: t0 + 20, by: 'owner', via: 'butler', home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 20, handoff_ref: refSend,
    });
    await addTurn(`${L1}:2`, L1, 2, 'agent', '负责人汇报（飞书去重但网页保留）', {
      started_at: t0 + 21, ended_at: t0 + 25, home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 25, feishu_deduped: true,
    });
    await addTurn(`${L1}:3`, L1, 3, 'event', '负责人调度：继续观察', {
      started_at: t0 + 26, ended_at: t0 + 26, event: 'wake', wake: { why: '收件箱有新回执', text: '继续观察' },
      home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1'], room_at: t0 + 26,
    });
    await addTurn(`${L1}:4`, L1, 4, 'event', 'T12 做完了', {
      started_at: t0 + 27, ended_at: t0 + 27, event: 'member_end', home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: [], room_at: t0 + 27,
    });
    await addTurn(`${L2}:1`, L2, 1, 'agent', 'p2 负责人回复', {
      started_at: t0 + 30, ended_at: t0 + 35, home_room: 'lead:p2', turn_project_key: 'p2', feed_scopes: ['lead:p2', 'activity'], room_at: t0 + 35,
    });
    // web_only：无 relayed_at，仅靠 feed_scopes 精准入纯管家 / 负责人 / 全部动态
    await addTurn(`${T_IND}:2`, T_IND, 2, 'agent', '独立话题结论 https://example.feishu.cn/docx/d1', {
      started_at: t0 + 40, ended_at: t0 + 45, home_room: `topic:${T_IND}`, turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 45,
    });
    await addTurn(`${T_MEM}:2`, T_MEM, 2, 'agent', 'p1 子话题结论', {
      started_at: t0 + 50, ended_at: t0 + 55, home_room: `topic:${T_MEM}`, turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 55,
    });
    await addTurn(`${T_GRP}:2`, T_GRP, 2, 'agent', '群聊不进私聊动态', {
      started_at: t0 + 56, ended_at: t0 + 58, home_room: `topic:${T_GRP}`, turn_project_key: '', feed_scopes: [], room_at: t0 + 58,
    });
    // 兼容过渡：旧格式无 feed_scopes 但带 relayed_at 的独立话题结论
    await addTurn(`${T_LEG}:2`, T_LEG, 2, 'agent', '旧格式独立回带结论', {
      started_at: t0 + 60, ended_at: t0 + 62, relayed_at: t0 + 63,
    });

    // 发件箱按 target_room / from_activity 分流
    await pg.query(
      "INSERT INTO outbox(op_id, kind, topic_key, project_key, payload, state) VALUES ('ob-b', 'say', $1, NULL, $2::jsonb, 'new'), ('ob-l1', 'say', $3, 'p1', $4::jsonb, 'new'), ('ob-act', 'say', $3, 'p1', $5::jsonb, 'new')",
      [
        B, JSON.stringify({ text: '问管家', target_room: 'butler' }),
        L1, JSON.stringify({ text: '问 p1', target_room: 'lead:p1' }),
        JSON.stringify({ text: '从全部动态发给 p1', target_room: 'lead:p1', from_activity: true }),
      ],
    );

    const readStore = new RoomReadStore(db);
    const rooms = new RoomReads(db, readStore);

    // 1. 纯管家房：只有管家自身 + 独立话题结论（含新格式与旧回带），严禁出现任何负责人/专项子话题/群聊
    const butlerRes = await rooms.room(null, { limit: 50 }, null, { scope: 'butler' });
    const bKeys = new Set(butlerRes.turns.map((u) => u.key));
    assert.deepEqual(
      [...bKeys].sort(),
      [`${B}:1`, `${B}:t1-2`, `${T_IND}:2`, `${T_LEG}:2`].sort(),
    );
    assert.deepEqual(butlerRes.outbox.map((o) => o.op_id), ['ob-b']);
    const b1 = butlerRes.turns.find((u) => u.key === `${B}:1`);
    assert.equal(b1?.home_room, 'butler');
    assert.equal(b1?.source_op, 'op-b1');
    assert.deepEqual(b1?.feed_scopes, ['butler', 'activity']);
    assert.deepEqual(butlerRes.turns.find((u) => u.key === `${B}:t1-2`)?.handoff_ref, refSend);

    // 2. 负责人房 p1：只有 p1 负责人（含 via=butler / feishu_deduped / wake，排除 member_end）+ p1 子话题，绝不扫管家表
    captured.length = 0;
    const leadRes = await rooms.room(null, { limit: 50 }, 'p1', { scope: 'lead' });
    const lKeys = new Set(leadRes.turns.map((u) => u.key));
    assert.deepEqual(
      [...lKeys].sort(),
      [`${L1}:1`, `${L1}:2`, `${L1}:3`, `${T_MEM}:2`].sort(),
    );
    assert.equal(leadRes.turns.find((u) => u.key === `${L1}:2`)?.feishu_deduped, true);
    assert.deepEqual(leadRes.turns.find((u) => u.key === `${L1}:1`)?.handoff_ref, refSend);
    assert.deepEqual(leadRes.outbox.map((o) => o.op_id).sort(), ['ob-act', 'ob-l1']);
    assert.equal(
      captured.some((q) => q.text.includes('butlerToLead') || q.text.includes("data->'handed'")),
      false,
      'scope=lead 不得回扫管家表',
    );

    // 3. 全部动态：汇总 activity 作用域，不含静默 wake（仅 lead:p1）、member_end 与群聊；支持按 role 过滤
    const actAll = await rooms.room(null, { limit: 50 }, null, { scope: 'activity' });
    const actKeys = new Set(actAll.turns.map((u) => u.key));
    assert.deepEqual(
      [...actKeys].sort(),
      [`${B}:1`, `${B}:t1-2`, `${L1}:1`, `${L1}:2`, `${L2}:1`, `${T_IND}:2`, `${T_LEG}:2`, `${T_MEM}:2`].sort(),
    );
    assert.deepEqual(actAll.outbox.map((o) => o.op_id), ['ob-act']);

    const actButler = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'butler' });
    assert.deepEqual(actButler.turns.map((u) => u.key).sort(), [`${B}:1`, `${B}:t1-2`].sort());

    const actLead = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'lead' });
    assert.deepEqual(actLead.turns.map((u) => u.key).sort(), [`${L1}:1`, `${L1}:2`, `${L2}:1`].sort());

    const actTopic = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', role: 'topic' });
    assert.deepEqual(actTopic.turns.map((u) => u.key).sort(), [`${T_IND}:2`, `${T_LEG}:2`, `${T_MEM}:2`].sort());

    // 4. 旧参数兼容：省略 scope 时带 project → lead，不带 project → activity
    const legacyLead = await rooms.room(null, { limit: 50 }, 'p1');
    assert.deepEqual(legacyLead.turns.map((u) => u.key).sort(), [...lKeys].sort());
    const legacyAct = await rooms.room(null, { limit: 50 }, null);
    assert.deepEqual(legacyAct.turns.map((u) => u.key).sort(), [...actKeys].sort());
  } finally {
    await pg.close();
  }
});

test('PUT /api/room/read：单条与批量写入、非法参数 400、单调防回退与并发竞态不回退', async () => {
  const { pg, db } = await makeDb();
  try {
    const store = new RoomReadStore(db);

    // 1. 非法输入全部 400
    for (const bad of [
      null,
      {},
      { room_key: 'topic:abc', turn_key: 'x:1', read_at: 100 },
      { room_key: 'bad room', turn_key: 'x:1', read_at: 100 },
      { room_key: 'butler', turn_key: 'x:1', read_at: -1 },
      { room_key: 'butler', turn_key: 'x:1', read_at: 'not-a-number' },
      { items: [] },
      { items: Array.from({ length: 21 }, (_, i) => ({ room_key: `lead:p${i}`, turn_key: '', read_at: 100 })) },
    ]) {
      await assert.rejects(() => store.upsert(bad), (err) => err?.status === 400, `非法请求必须 400：${JSON.stringify(bad)}`);
    }

    // 2. 单条写入与单调防回退
    const r1 = await store.upsert({ room_key: 'butler', turn_key: '', read_at: 2000 });
    assert.deepEqual(r1, { room_key: 'butler', turn_key: '', read_at: 2000 });

    // 同 read_at 且原 turn_key 为空，允许补齐非空 turn_key
    const r2 = await store.upsert({ room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });
    assert.deepEqual(r2, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 同 read_at 传空 turn_key 不得擦除已落盘的非空 turn_key
    const r3 = await store.upsert({ room_key: 'butler', turn_key: '', read_at: 2000 });
    assert.deepEqual(r3, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 旧 read_at 不得回退，返回当前生效水位
    const rOld = await store.upsert({ room_key: 'butler', turn_key: 'butler:1', read_at: 1500 });
    assert.deepEqual(rOld, { room_key: 'butler', turn_key: 'butler:2', read_at: 2000 });

    // 3. 批量写入（最多 20 条）与并发竞态
    const batch = await store.upsert({
      items: [
        { room_key: 'lead:p1', turn_key: 'l1:1', read_at: 1000 },
        { room_key: 'activity', turn_key: 'l1:1', read_at: 1000 },
      ],
    });
    assert.equal(batch.items.length, 2);

    await Promise.all([
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:3', read_at: 1800 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:5', read_at: 2500 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:2', read_at: 1200 }),
      store.upsert({ room_key: 'lead:p1', turn_key: 'l1:4', read_at: 2100 }),
    ]);
    const finalLead = await store.readOne('lead:p1');
    assert.deepEqual(finalLead, { key: 'l1:5', at: 2500 });
  } finally {
    await pg.close();
  }
});

test('GET /api/snapshot room_reads/room_unread：未初始化防红点风暴、原房已读扣除、开放问题去重、100 上限与 REV_SQL 联动', async () => {
  const { pg, db } = await makeDb();
  try {
    const t0 = 1_765_100_000;
    const B = 'butler_k';
    const L1 = 'lead_k1';
    const T_IND = 'e'.repeat(32);
    const T_MEM = 'f'.repeat(32);

    await pg.query(
      "INSERT INTO projects(key, title, status, rev, data, updated_at) VALUES ('p1', '核对专项', '在做', 'rp1', $1::jsonb, $2)",
      [JSON.stringify({ title: '核对专项', lead_topic_key: L1, updated_at: t0 }), t0],
    );
    await pg.query(
      "INSERT INTO topics(key, project_key, number, title, state, unseen, rev, data, updated_at) VALUES ($1, NULL, NULL, '管家', '空闲', false, 'b1', $2::jsonb, $3), ($4, 'p1', NULL, '核对专项', '空闲', false, 'l1', $5::jsonb, $3), ($6, NULL, 21, '独立话题', '空闲', false, 't1', $7::jsonb, $3), ($8, 'p1', 22, '成员话题', '空闲', false, 't2', $9::jsonb, $3)",
      [
        B, JSON.stringify({ kind: 'butler', title: '管家', updated_at: t0 }), t0,
        L1, JSON.stringify({ kind: 'lead', project_key: 'p1', title: '核对专项', updated_at: t0 }),
        T_IND, JSON.stringify({ kind: 'topic', title: '独立话题', number: 21, updated_at: t0 }),
        T_MEM, JSON.stringify({ kind: 'topic', project_key: 'p1', title: '成员话题', number: 22, updated_at: t0 }),
      ],
    );
    const addTurn = (key, topic, seq, role, data) => pg.query(
      "INSERT INTO turns(key, topic_key, seq, role, status, body, rev, data) VALUES ($1, $2, $3, $4, 'done', '正文', $5, $6::jsonb)",
      [key, topic, seq, role, `r-${key}`, JSON.stringify(data)],
    );
    // 历史存量消息（在水位 1000 之后）
    await addTurn(`${B}:1`, B, 1, 'owner', { started_at: t0 + 100, ended_at: t0 + 100, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 100 });
    await addTurn(`${B}:2`, B, 2, 'agent', { started_at: t0 + 110, ended_at: t0 + 120, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 120 });
    await addTurn(`${T_IND}:2`, T_IND, 2, 'agent', { started_at: t0 + 130, ended_at: t0 + 140, home_room: `topic:${T_IND}`, turn_project_key: '', feed_scopes: ['butler', 'activity'], room_at: t0 + 140 });
    await addTurn(`${L1}:2`, L1, 2, 'agent', { started_at: t0 + 150, ended_at: t0 + 160, home_room: 'lead:p1', turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 160 });
    await addTurn(`${T_MEM}:2`, T_MEM, 2, 'agent', { started_at: t0 + 170, ended_at: t0 + 180, home_room: `topic:${T_MEM}`, turn_project_key: 'p1', feed_scopes: ['lead:p1', 'activity'], room_at: t0 + 180 });
    // 两道开放问题：q1 挂在已计数的 L1:2 上（不得重复计），q2 挂在无新 agent 轮的独立时刻上（应计入 1）
    await pg.query(
      "INSERT INTO questions(key, topic_key, turn_key, state, rev, data) VALUES ('q1', $1, $2, 'open', 'rq1', $3::jsonb), ('q2', $4, NULL, 'open', 'rq2', $5::jsonb)",
      [
        L1, `${L1}:2`, JSON.stringify({ topic_key: L1, asked_at: t0 + 161, questions: [] }),
        T_MEM, JSON.stringify({ topic_key: T_MEM, asked_at: t0 + 190, questions: [] }),
      ],
    );

    const store = new RoomReadStore(db);
    const snaps = new SnapshotReads(db, store);
    const rooms = new RoomReads(db, store);

    // 1. 首次未初始化：防红点风暴，所有房间未读为 0
    const s0 = await snaps.snapshotFor(null, { compact: true, rev: '' });
    assert.deepEqual(s0.room_reads, {});
    assert.equal(s0.room_unread?.butler, 0);
    assert.equal(s0.room_unread?.['lead:p1'], 0);
    assert.equal(s0.room_unread?.activity, 0);
    const revBefore = (await readRev(db)).rev;

    // 2. 初始化水位在 t0 + 50：owner 不计数，butler 2 条（B:2 + T_IND:2），lead:p1 3 条（L1:2 + T_MEM:2 + q2，q1 不重复计），activity 5 条
    await store.upsert({
      items: [
        { room_key: 'butler', turn_key: '', read_at: t0 + 50 },
        { room_key: 'lead:p1', turn_key: '', read_at: t0 + 50 },
        { room_key: 'activity', turn_key: '', read_at: t0 + 50 },
      ],
    });
    const revAfter = (await readRev(db)).rev;
    assert.notEqual(revAfter, revBefore, '更新 room_read_state 后 REV_SQL 必须变化');
    const s1 = await snaps.snapshotFor(null, { compact: true, rev: revBefore });
    assert.notEqual(s1.unchanged, true, '带旧 rev 请求快照不得误返 unchanged');
    assert.equal(s1.room_unread?.butler, 2);
    assert.equal(s1.room_unread?.['lead:p1'], 3);
    assert.equal(s1.room_unread?.activity, 5);

    // 3. 在纯管家房读到 t0 + 150：覆盖了 B:2(120) 与独立话题回显 T_IND:2(140)，全部动态自动扣除这两条！
    await store.upsert({ room_key: 'butler', turn_key: `${T_IND}:2`, read_at: t0 + 150 });
    const s2 = await snaps.snapshotFor(null, { compact: true });
    assert.equal(s2.room_unread?.butler, 0);
    assert.equal(s2.room_unread?.['lead:p1'], 3);
    assert.equal(s2.room_unread?.activity, 3);

    // 全部动态 unread_only=1 也同步扣除已被纯管家房读过的两条，仅剩 p1 两条未读轮次
    const actUnread = await rooms.room(null, { limit: 50 }, null, { scope: 'activity', unreadOnly: true });
    assert.deepEqual(actUnread.turns.map((u) => u.key).sort(), [`${L1}:2`, `${T_MEM}:2`].sort());

    // 4. 在 p1 负责人房读到 t0 + 200：lead:p1 与 activity 同步归零
    await store.upsert({ room_key: 'lead:p1', turn_key: `${T_MEM}:2`, read_at: t0 + 200 });
    const s3 = await snaps.snapshotFor(null, { compact: true });
    assert.equal(s3.room_unread?.['lead:p1'], 0);
    assert.equal(s3.room_unread?.activity, 0);

    // 5. 未读上限封顶 100
    for (let i = 1; i <= 115; i += 1) {
      await addTurn(`${B}:bulk-${i}`, B, 100 + i, 'agent', {
        started_at: t0 + 300 + i, ended_at: t0 + 300 + i, home_room: 'butler', feed_scopes: ['butler', 'activity'], room_at: t0 + 300 + i,
      });
    }
    const sCap = await snaps.snapshotFor(null, { compact: true });
    assert.equal(sCap.room_unread?.butler, 100);
    assert.equal(sCap.room_unread?.activity, 100);
  } finally {
    await pg.close();
  }
});

test('outbox checkOutbox：say 支持合法 target_room 与 from_activity，拒绝非法格式', () => {
  const tid = 'a'.repeat(32);
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: 'butler', from_activity: true }, { op_id: 'o1', kind: 'say', topic_key: tid }));
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: 'lead:p_1-ok', from_activity: false }, { op_id: 'o2', kind: 'say', topic_key: '' }));
  assert.doesNotThrow(() => checkOutbox('say', { text: '你好', target_room: `topic:${tid}` }, { op_id: 'o3', kind: 'say', topic_key: '' }));

  for (const [payload, req] of [
    [{ text: '你好', target_room: 'activity' }, { op_id: 'b1', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'lead:bad id' }, { op_id: 'b2', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'topic:bad id' }, { op_id: 'b3', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'topic:' }, { op_id: 'b3b', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: `lead:${'x'.repeat(165)}` }, { op_id: 'b4', kind: 'say', topic_key: '' }],
    [{ text: '你好', target_room: 'butler', from_activity: 'true' }, { op_id: 'b5', kind: 'say', topic_key: '' }],
  ]) {
    assert.throws(() => checkOutbox('say', payload, req), (err) => err?.status === 400, `非法 outbox 必须 400：${JSON.stringify(payload)}`);
  }
});
