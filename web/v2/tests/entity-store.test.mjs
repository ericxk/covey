// EntityStore 单测：O(1) 单实体订阅隔离压测（2,360 话题）、批合通知、游标/rev 防回退与 rightRail 单槽互斥。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { EntityStore, MAX_WORK_TABS } from '@v2/store';

function makeTopic(index) {
  return {
    id: `t_${index}`,
    number: index,
    title: `话题 #${index}`,
    tone: 'idle',
    project_id: index % 20 === 0 ? `p_${index / 20}` : null,
    custody: 'owner',
    pinned_at: null,
    unread: false,
    dismissed: false,
    updated_at: 1_700_000_000 + index,
    rev: 1,
  };
}

test('EntityStore O(1) 单实体更新压测：2,360 个话题下改 1 条仅唤醒 1 个订阅者，100 条 turn_step 批合仅唤醒 1 次且零触碰侧栏', () => {
  const store = new EntityStore('light');
  const TOTAL = 2360;
  const topics = Array.from({ length: TOTAL }, (_, i) => makeTopic(i + 1));

  store.applyBootstrap({
    generation: 'gen-1',
    head_seq: 100,
    desk_topics: topics,
    projects_summary: [],
    pending_questions: [],
    active_runs: [],
  });
  store.flush();

  const topicHits = new Map();
  for (let i = 1; i <= TOTAL; i += 1) {
    const id = `t_${i}`;
    topicHits.set(id, 0);
    store.subscribeEntity('topic', id, () => {
      topicHits.set(id, topicHits.get(id) + 1);
    });
  }

  let deskIndexHits = 0;
  store.subscribeKey('index:desk', () => {
    deskIndexHits += 1;
  });

  let stepHits = 0;
  store.subscribeKey('turnSteps:job-42', () => {
    stepHits += 1;
  });

  // 1) 单实体非结构字段 delta：仅唤醒目标话题 t_1000
  const applied = store.applyDelta({
    t: 'delta',
    generation: 'gen-1',
    seq: 101,
    entity: 'topic',
    id: 't_1000',
    op: 'upsert',
    rev: 2,
    patch: { title: '已更新的单条话题', unread: true },
  });
  assert.equal(applied, true);
  store.flush();

  let otherHits = 0;
  for (const [id, count] of topicHits.entries()) {
    if (id !== 't_1000') otherHits += count;
  }
  assert.equal(topicHits.get('t_1000'), 1);
  assert.equal(otherHits, 0);
  assert.equal(deskIndexHits, 0);
  assert.equal(store.getEntity('topic', 't_1000')?.title, '已更新的单条话题');

  // 2) 同帧连发 100 条 turn_step：批合仅唤醒 job-42 监听 1 次，零触碰 2,360 个话题与侧栏索引
  for (let seq = 1; seq <= 100; seq += 1) {
    store.applyTurnStep({
      t: 'turn_step',
      job_key: 'job-42',
      step_seq: seq,
      kind: 'tool',
      status: seq === 100 ? 'running' : 'done',
      payload: { name: `step_${seq}` },
    });
  }
  store.flush();

  assert.equal(stepHits, 1);
  assert.equal(store.getTurnSteps('job-42').length, 100);
  assert.equal(topicHits.get('t_1000'), 1);
  assert.equal(deskIndexHits, 0);
});

test('EntityStore 防乱序：拒绝跨 generation、重复 seq 与旧 rev 的 delta，且支持按号索引', () => {
  const store = new EntityStore();
  store.applyBootstrap({
    generation: 'g-alpha',
    head_seq: 50,
    desk_topics: [makeTopic(1024)],
  });
  store.flush();

  assert.equal(store.getTopicIdByNumber(1024), 't_1024');
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-beta',
      seq: 51,
      entity: 'topic',
      id: 't_1024',
      op: 'upsert',
      rev: 5,
      patch: { title: '跨代覆盖' },
    }),
    false,
  );
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-alpha',
      seq: 50,
      entity: 'topic',
      id: 't_1024',
      op: 'upsert',
      rev: 5,
      patch: { title: '重复 seq' },
    }),
    false,
  );

  // 先升到 rev=3，再发 rev=2 不得覆盖
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-alpha',
      seq: 51,
      entity: 'topic',
      id: 't_1024',
      op: 'upsert',
      rev: 3,
      patch: { title: '版本三' },
    }),
    true,
  );
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-alpha',
      seq: 52,
      entity: 'topic',
      id: 't_1024',
      op: 'upsert',
      rev: 2,
      patch: { title: '回退旧版' },
    }),
    false,
  );
  assert.equal(store.getEntity('topic', 't_1024')?.title, '版本三');
});

test('rightRail 全局唯一单槽互斥与 Esc 仅关浮层不误关并排对照', () => {
  const store = new EntityStore();
  store.openRightRail('topic_ctx', 't_1', { title: '上下文' });
  assert.equal(store.getRightRail().slot, 'topic_ctx');
  assert.equal(store.getRightRail().splitMode, false);

  // 打开新槽位自动互斥替换
  store.openRightRail('runtime', 'global', { title: '运行监视' });
  assert.equal(store.getRightRail().slot, 'runtime');
  assert.equal(store.getRightRail().targetId, 'global');

  // 浮层模式下 Esc（closeRightRailOverlay）应关闭
  assert.equal(store.closeRightRailOverlay(), true);
  assert.equal(store.getRightRail().slot, null);

  // 并排对照模式下 Esc 不误关，仅显式 closeRightRail 关闭
  store.openRightRail('branch', 't_9', { splitMode: true, title: '共创分屏' });
  assert.equal(store.getRightRail().splitMode, true);
  assert.equal(store.closeRightRailOverlay(), false);
  assert.equal(store.getRightRail().slot, 'branch');

  store.closeRightRail();
  assert.equal(store.getRightRail().slot, null);
});

test('工作标签栏：预览签复用单槽、升格正式签与 12 签上限淘汰保住驾驶舱', () => {
  const store = new EntityStore();
  store.openWorkTab({ id: 'topic:t_1', path: '/topics/t_1', title: 'T1', kind: 'topic', preview: true });
  store.openWorkTab({ id: 'topic:t_2', path: '/topics/t_2', title: 'T2', kind: 'topic', preview: true });
  assert.equal(store.getShellUi().tabs.length, 2);
  assert.equal(store.getShellUi().tabs[1].id, 'topic:t_2');

  store.promoteWorkTab('topic:t_2');
  assert.equal(store.getShellUi().tabs[1].preview, false);

  for (let i = 3; i <= 20; i += 1) {
    store.openWorkTab({
      id: `topic:t_${i}`,
      path: `/topics/t_${i}`,
      title: `T${i}`,
      kind: 'topic',
      preview: false,
    });
  }
  const tabs = store.getShellUi().tabs;
  assert.equal(tabs.length, MAX_WORK_TABS);
  assert.equal(tabs[0].id, 'cockpit');
});

test('窄桌面降级浮层下 closeRightRailOverlay(false) 允许关闭，openRightRail 不隐式继承旧 splitMode', () => {
  const store = new EntityStore();
  store.openRightRail('branch', 't_9', { splitMode: true, title: '共创分屏' });
  assert.equal(store.getRightRail().splitMode, true);
  // 宽屏并排态 Esc 保留
  assert.equal(store.closeRightRailOverlay(true), false);
  assert.equal(store.getRightRail().slot, 'branch');
  // 768–1023px 降级浮层态（effectiveSplit=false）Esc 必须关闭
  assert.equal(store.closeRightRailOverlay(false), true);
  assert.equal(store.getRightRail().slot, null);

  // 先开并排槽位，再直接切换打开另一普通槽位且不传 splitMode，不得继承 splitMode: true
  store.openRightRail('branch', 't_9', { splitMode: true });
  store.openRightRail('runtime', 'global', { title: '运行监视' });
  assert.equal(store.getRightRail().splitMode, false);
});

test('EntityStore 分域隔离与引用稳定性：delta 不唤醒 conn、未变索引保持 Object.is、turn 高频与同序 updated_at 零重算', () => {
  const store = new EntityStore();
  const topics = Array.from({ length: 2360 }, (_, i) => makeTopic(i + 1));
  store.applyBootstrap({
    generation: 'gen-perf',
    head_seq: 100,
    desk_topics: topics,
    projects_summary: [
      {
        id: 'p_1',
        title: '专项一',
        mode: 'project',
        status: 'active',
        tone: 'idle',
        pending_count: 0,
        running_count: 0,
        updated_at: 1000,
        rev: 1,
      },
    ],
    active_runs: [
      {
        id: 'turn_1',
        job_key: 'job_1',
        topic_id: 't_1',
        track: 0,
        status: 'running',
        started_at: 1000,
        rev: 1,
      },
    ],
  });

  const prevDeskRef = store.getDeskTopicIds();
  const prevProjectsRef = store.getProjectIds();
  const prevRunsRef = store.getActiveRunIds();

  let connHits = 0;
  let cursorHits = 0;
  let deskHits = 0;
  store.subscribeKey('conn', () => {
    connHits += 1;
  });
  store.subscribeKey('cursor', () => {
    cursorHits += 1;
  });
  store.subscribeKey('index:desk', () => {
    deskHits += 1;
  });

  // 1) 顶部话题 t_2360 持续刷新 updated_at（顺序未变）：零触碰 conn 与 index:desk，保持数组引用恒等
  store.applyDelta({
    t: 'delta',
    generation: 'gen-perf',
    seq: 101,
    entity: 'topic',
    id: 't_2360',
    op: 'upsert',
    rev: 2,
    patch: { updated_at: 1_700_009_999 },
  });
  // 2) 高频 turn.tool_step_count 更新：不重算话题与侧栏索引
  store.applyDelta({
    t: 'delta',
    generation: 'gen-perf',
    seq: 102,
    entity: 'turn',
    id: 'turn_1',
    op: 'upsert',
    rev: 2,
    patch: { tool_step_count: 15 },
  });
  store.flush();

  assert.equal(connHits, 0, '高频 delta 不得唤醒低频 conn 监听者');
  assert.equal(cursorHits, 1);
  assert.equal(deskHits, 0, '同序 updated_at 与 turn 非结构字段不得触发侧栏重算');
  assert.equal(Object.is(store.getDeskTopicIds(), prevDeskRef), true);
  assert.equal(Object.is(store.getProjectIds(), prevProjectsRef), true);
  assert.equal(Object.is(store.getActiveRunIds(), prevRunsRef), true);

  // 3) 中段话题 t_10 活跃时间跃升至最前：仅重排话题列表，projects 与 activeRuns 引用仍严格恒等
  store.applyDelta({
    t: 'delta',
    generation: 'gen-perf',
    seq: 103,
    entity: 'topic',
    id: 't_10',
    op: 'upsert',
    rev: 2,
    patch: { updated_at: 1_900_000_000 },
  });
  store.flush();

  assert.equal(store.getDeskTopicIds()[0], 't_10');
  assert.equal(Object.is(store.getProjectIds(), prevProjectsRef), true);
  assert.equal(Object.is(store.getActiveRunIds(), prevRunsRef), true);
});

test('EntityStore 防未知实体/删除 tombstone/新建默认字段/旧 rev 仍推 seq，跨代清 turnLive/turnSteps 与 topic_desk 键统一', () => {
  const store = new EntityStore();
  store.applyBootstrap({
    generation: 'g1',
    head_seq: 10,
    min_seq: 5,
    desk_topics: [makeTopic(1)],
    topic_desks: [
      {
        id: 'desk_row_99',
        topic_id: 't_1',
        in_desk: false,
        custody: 'owner',
        unread: false,
        closed: false,
        updated_at: 100,
        rev: 2,
      },
    ],
  });

  // topic_desk 即使后端 id !== topic_id，也能按 topic_id 查表并作用于 isTopicInDesk
  assert.equal(store.getEntity('topic_desk', 't_1')?.in_desk, false);
  assert.deepEqual(store.getDeskTopicIds(), []);

  // 未知实体类型安全忽略不抛错
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g1',
      seq: 11,
      entity: 'unknown_entity',
      id: 'x_1',
      op: 'upsert',
      rev: 1,
    }),
    false,
  );

  // 新建实体缺 tone/updated_at 补齐安全默认值，避免渲染查表崩溃
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g1',
      seq: 12,
      entity: 'topic',
      id: 't_new',
      op: 'upsert',
      rev: 5,
      patch: { title: '缺字段话题' },
    }),
    true,
  );
  assert.equal(store.getEntity('topic', 't_new')?.tone, 'idle');
  assert.equal(store.getEntity('topic', 't_new')?.updated_at, 0);

  // 旧 rev 的 delete 不得误删 rev=5 实体，但 seq 游标仍推进至 13
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g1',
      seq: 13,
      entity: 'topic',
      id: 't_new',
      op: 'delete',
      rev: 2,
    }),
    false,
  );
  assert.ok(store.getEntity('topic', 't_new'));
  assert.equal(store.getSeq(), 13);

  // rev=6 合法删除后写入 tombstone，后续 rev=5/6 upsert 不得僵尸复活
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g1',
      seq: 14,
      entity: 'topic',
      id: 't_new',
      op: 'delete',
      rev: 6,
    }),
    true,
  );
  assert.equal(store.getEntity('topic', 't_new'), undefined);
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g1',
      seq: 15,
      entity: 'topic',
      id: 't_new',
      op: 'upsert',
      rev: 6,
      patch: { title: '僵尸复活' },
    }),
    false,
  );
  assert.equal(store.getEntity('topic', 't_new'), undefined);
  assert.equal(store.getSeq(), 15);

  // turnLive / turnSteps 在跨代 bootstrap 后全部清空，minSeq 漏传归 0；跨代 hello_ok 不污染旧游标
  store.applyTurnLive({
    t: 'turn_live',
    topic_id: 't_1',
    job_key: 'job_old',
    track: 0,
    live_state: { stage: 'streaming', stage_since: 1, started_at: 1 },
  });
  store.applyTurnStep({
    t: 'turn_step',
    job_key: 'job_old',
    step_seq: 1,
    kind: 'tool',
    status: 'done',
    payload: {},
  });
  store.applyHelloOk({
    t: 'hello_ok',
    generation: 'g-unexpected',
    head_seq: 1,
    min_seq: 1,
    server_time: 1,
  });
  assert.equal(store.getMeta().generation, 'g1');

  store.applyBootstrap({
    generation: 'g2',
    head_seq: 2,
    desk_topics: [makeTopic(1)],
  });
  assert.equal(store.getTurnLive('job_old'), undefined);
  assert.equal(store.getTurnSteps('job_old').length, 0);
  assert.equal(store.getMeta().minSeq, 0);
});

test('EntityStore 区分同步 UI 通知与流式 rAF+50ms 后台兜底，并隔离订阅异常', async (t) => {
  const origRaf = globalThis.requestAnimationFrame;
  const origCancelRaf = globalThis.cancelAnimationFrame;
  // 模拟后台标签页 rAF 挂起永不触发
  globalThis.requestAnimationFrame = () => 12345;
  globalThis.cancelAnimationFrame = () => {};
  t.after(() => {
    globalThis.requestAnimationFrame = origRaf;
    globalThis.cancelAnimationFrame = origCancelRaf;
  });

  const store = new EntityStore('light');
  t.after(() => store.dispose());
  store.applyBootstrap({ generation: 'g1', head_seq: 1, desk_topics: [makeTopic(1)] });

  // 同步 UI 切换立即通知，不滞后一帧
  let uiHits = 0;
  store.subscribeKey('ui', () => {
    uiHits += 1;
  });
  store.setTheme('dark');
  assert.equal(uiHits, 1);

  // 流式 delta 即使 rAF 暂停，也在 50ms 兜底定时器内冲刷且隔离坏监听者
  let goodHits = 0;
  const origErr = console.error;
  console.error = () => {};
  t.after(() => {
    console.error = origErr;
  });
  store.subscribeEntity('topic', 't_1', () => {
    throw new Error('broken subscriber');
  });
  store.subscribeEntity('topic', 't_1', () => {
    goodHits += 1;
  });
  store.applyDelta({
    t: 'delta',
    generation: 'g1',
    seq: 2,
    entity: 'topic',
    id: 't_1',
    op: 'upsert',
    rev: 2,
    patch: { title: '后台标签到达' },
  });
  await new Promise((resolve) => setTimeout(resolve, 90));
  assert.equal(goodHits, 1);
});

test('同代 applyBootstrap 清空 tombstones、无原始 topic_desk 行支持乐观叠加，且防原型键与 NaN rev 投毒', () => {
  const store = new EntityStore();
  store.applyBootstrap({
    generation: 'g-same',
    head_seq: 10,
    desk_topics: [
      makeTopic(1),
      { ...makeTopic(2), custody: 'lead' },
    ],
  });

  // 1) 同代 delete(rev=6) -> 同代 applyBootstrap(head_seq=50, rev=2) -> delta(seq=51, rev=3) 必须成功生效
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-same',
      seq: 11,
      entity: 'topic',
      id: 't_1',
      op: 'delete',
      rev: 6,
    }),
    true,
  );
  store.applyBootstrap({
    generation: 'g-same',
    head_seq: 50,
    desk_topics: [{ ...makeTopic(1), title: '重同步复活', rev: 2 }, { ...makeTopic(2), custody: 'lead' }],
  });
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-same',
      seq: 51,
      entity: 'topic',
      id: 't_1',
      op: 'upsert',
      rev: 3,
      patch: { title: '重同步后新增量' },
    }),
    true,
  );
  assert.equal(store.getEntity('topic', 't_1')?.title, '重同步后新增量');

  // 2) 无既有 tables.topic_desk 行时，topic_desk 乐观操作仍能即时驱动 getEntity 与 deskTopicIds
  assert.equal(store.getEntity('topic_desk', 't_1'), undefined);
  assert.deepEqual(store.getDeskTopicIds(), ['t_1']);

  const opOut = store.enqueueOp({
    kind: 'topic_desk',
    target: { topic_id: 't_1' },
    payload: { in_desk: false },
  });
  const desk1a = store.getEntity('topic_desk', 't_1');
  const desk1b = store.getEntity('topic_desk', 't_1');
  assert.equal(desk1a?.in_desk, false);
  assert.equal(Object.is(desk1a, desk1b), true, '合成叠加对象须保持引用稳定');
  assert.deepEqual(store.getDeskTopicIds(), []);

  const opIn = store.enqueueOp({
    kind: 'topic_desk',
    target: { topic_id: 't_2' },
    payload: { in_desk: true },
  });
  assert.equal(store.getEntity('topic_desk', 't_2')?.in_desk, true);
  assert.deepEqual(store.getDeskTopicIds(), ['t_2']);

  store.failOp(opOut.opId, { code: 'bad_request', message: '回滚' });
  store.failOp(opIn.opId, { code: 'bad_request', message: '回滚' });
  assert.equal(store.getEntity('topic_desk', 't_1'), undefined);
  assert.equal(store.getEntity('topic_desk', 't_2'), undefined);
  assert.deepEqual(store.getDeskTopicIds(), ['t_1']);

  // 3) 原型链键名与 NaN rev 防护、空队列 clearOps 零通知
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-same',
      seq: 52,
      entity: 'toString',
      id: 'x',
      op: 'upsert',
      rev: 1,
    }),
    false,
  );
  assert.equal(
    store.applyDelta({
      t: 'delta',
      generation: 'g-same',
      seq: 53,
      entity: 'topic',
      id: 't_1',
      op: 'delete',
      rev: Number.NaN,
    }),
    false,
  );
  assert.ok(store.getEntity('topic', 't_1'));
  store.dismissFailedOps();
  let emptyClearHits = 0;
  store.subscribeKey('inflight', () => {
    emptyClearHits += 1;
  });
  store.clearOps();
  assert.equal(emptyClearHits, 0);
});

test('第一步协议扩展：checkpoint/page_op、waiting_workspace、pendingQuestionIds 含 submitting/uncertain 排 held、同代 bootstrap 清 turnSteps 与 topicTone 派生', () => {
  const store = new EntityStore('light');
  const now = 1_700_000_000;
  store.applyBootstrap({
    bot_id: 'bot_alpha',
    generation: 'gen-step1',
    head_seq: 10,
    min_seq: 1,
    bridge: { online: true, at: now, reconcile_degraded: false },
    desk_topics: [
      makeTopic(1),
      makeTopic(2),
      makeTopic(3),
      makeTopic(4),
      makeTopic(5),
    ],
    active_runs: [
      {
        id: '1001',
        job_key: 'jk_wait_ws',
        topic_id: 't_1',
        track: 0,
        status: 'waiting_workspace',
        started_at: now - 20,
        rev: 1,
      },
      {
        id: '1002',
        job_key: 'jk_queued',
        topic_id: 't_2',
        track: 0,
        status: 'queued',
        started_at: 0,
        rev: 1,
      },
      {
        id: '1003',
        job_key: 'jk_done',
        topic_id: 't_3',
        track: 0,
        status: 'done',
        started_at: now - 100,
        finished_at: now - 50,
        rev: 1,
      },
      {
        id: '1004',
        job_key: 'jk_supp',
        topic_id: 't_3',
        track: 0,
        status: 'failed',
        merged_into_job_id: 1003,
        started_at: now - 80,
        rev: 1,
      },
      {
        id: '1005',
        job_key: 'jk_withdrawn',
        topic_id: 't_3',
        track: 0,
        status: 'cancelled',
        never_started: true,
        started_at: now - 10,
        rev: 1,
      },
      {
        id: '1006',
        job_key: 'jk_unknown',
        topic_id: 't_5',
        track: 0,
        status: 'retrying_upstream',
        started_at: now - 5,
        rev: 1,
      },
    ],
    pending_questions: [
      {
        id: 'q_open',
        token: 'tok_open',
        topic_id: 't_4',
        project_id: null,
        title: '开放问题',
        status: 'open',
        created_at: now - 30,
        rev: 1,
      },
      {
        id: 'q_submitting',
        token: 'tok_sub',
        topic_id: 't_2',
        project_id: null,
        title: '提交中问题',
        status: 'submitting',
        created_at: now - 25,
        rev: 1,
      },
      {
        id: 'q_uncertain',
        token: 'tok_unc',
        topic_id: 't_1',
        project_id: null,
        title: '不确定问题',
        status: 'uncertain',
        created_at: now - 20,
        rev: 1,
      },
      {
        id: 'q_held',
        token: 'tok_held',
        topic_id: 't_3',
        project_id: null,
        title: '120秒缓冲专项卡',
        status: 'held',
        created_at: now - 10,
        rev: 1,
      },
    ],
    checkpoints: [
      {
        id: 't_1',
        topic_id: 't_1',
        phase: '正在核对构建产物',
        steps: [{ text: '跑单测', status: 'done' }, { text: '查构建', status: 'doing' }],
        updated_at: now - 5,
        rev: 1,
      },
    ],
    page_ops: [
      {
        id: 'op_init_1',
        op_id: 'op_init_1',
        topic_id: 't_1',
        kind: 'say',
        state: 'accepted',
        created_at: now - 3,
        updated_at: now - 3,
        rev: 1,
      },
    ],
  });
  store.flush();

  // 1) waiting_workspace 与 queued 均须入 activeRunIds
  assert.deepEqual([...store.getActiveRunIds()].sort(), ['1001', '1002']);

  // 2) pendingQuestionIds 包含 open/submitting/uncertain，排除 held
  assert.deepEqual(
    [...store.getPendingQuestionIds()].sort(),
    ['q_open', 'q_submitting', 'q_uncertain'],
  );
  assert.deepEqual(store.getTopicQuestionIds('t_3'), [], 'held 状态卡不得展示');

  // 3) checkpoint 与 page_op 实体读写及索引
  assert.equal(store.getEntity('checkpoint', 't_1')?.phase, '正在核对构建产物');
  assert.deepEqual(store.getTopicPageOpIds('t_1'), ['op_init_1']);
  assert.equal(store.getCursorMeta().botId, 'bot_alpha');

  // 4) topicTone 派生严格对齐附录 A4（open/uncertain -> waiting；submitting 不阻塞排队态；跳过 merged_into_job_id 与 never_started；未知态不误归 done）
  assert.equal(store.getTopicTone('t_4'), 'waiting');
  assert.equal(store.getTopicTone('t_2'), 'queued', 'submitting 已在提交中，队列任务呈现 queued 且卡片保留于 pendingQuestionIds');
  assert.equal(store.getTopicTone('t_1'), 'waiting', 'uncertain 问题优先于 running');
  assert.equal(store.getTopicTone('t_3'), 'done', '跳过 merged_into_job_id 与 never_started 后取 1003 done');
  assert.notEqual(store.getTopicTone('t_5'), 'done', '未知 turn.status 绝不得静默映射为 done');

  // 5) setTurnSteps 写入与增量合并，且同代 applyBootstrap 也必须清空 turnSteps 并通知订阅者
  let stepHits = 0;
  store.subscribeKey('turnSteps:jk_wait_ws', () => {
    stepHits += 1;
  });
  store.setTurnSteps(
    'jk_wait_ws',
    [
      { job_key: 'jk_wait_ws', step_seq: 2, kind: 'tool', status: 'done', payload: { name: '第二步' } },
      { job_key: 'jk_wait_ws', step_seq: 1, kind: 'tool', status: 'done', payload: { name: '第一步' } },
    ],
    'replace',
  );
  store.flush();
  assert.deepEqual(
    store.getTurnSteps('jk_wait_ws').map((s) => s.step_seq),
    [1, 2],
  );
  assert.equal(stepHits, 1);

  const epochBefore = store.getCursorMeta().bootstrapEpoch;
  store.applyBootstrap({
    bot_id: 'bot_alpha',
    generation: 'gen-step1',
    head_seq: 15,
    min_seq: 1,
    desk_topics: [makeTopic(1)],
  });
  store.flush();
  assert.equal(store.getTurnSteps('jk_wait_ws').length, 0, '同代重取 bootstrap 也必须清 turnSteps 缓存');
  assert.ok(stepHits >= 2, '同代清 turnSteps 必须通知订阅者重新拉取');
  assert.equal(store.getCursorMeta().bootstrapEpoch, epochBefore + 1);

  // 6) applyBridge 更新主进程状态并通知 bridge 监听者
  let bridgeHits = 0;
  store.subscribeKey('bridge', () => {
    bridgeHits += 1;
  });
  store.applyBridge({
    t: 'bridge',
    online: false,
    at: now - 120,
    reconcile_degraded: true,
  });
  store.flush();
  assert.equal(bridgeHits, 1);
  assert.equal(store.getBridgeMeta().bridge?.online, false);
  assert.equal(store.getBridgeMeta().bridge?.reconcile_degraded, true);

  // 7) hydrateTopicBundle 合并 REST 返回但不篡改 WS seq
  const seqBefore = store.getSeq();
  store.hydrateTopicBundle({
    turns: [
      {
        id: '2001',
        job_key: 'jk_rest_1',
        topic_id: 't_1',
        track: 0,
        status: 'done',
        started_at: now - 10,
        finished_at: now - 1,
        text: 'REST 补齐轮次',
        rev: 2,
      },
    ],
    checkpoints: [
      {
        id: 't_1',
        topic_id: 't_1',
        phase: 'REST 补齐阶段',
        updated_at: now,
        rev: 2,
      },
    ],
    questions: [
      {
        id: 'q_rest_1',
        token: 'tok_rest_1',
        topic_id: 't_1',
        project_id: null,
        title: 'REST 补齐问题',
        status: 'open',
        created_at: now,
        rev: 2,
      },
    ],
  });
  store.flush();
  assert.equal(store.getSeq(), seqBefore, 'hydrateTopicBundle 绝不得篡改 WS seq');
  assert.equal(store.getEntity('turn', '2001')?.text, 'REST 补齐轮次');
  assert.equal(store.getEntity('checkpoint', 't_1')?.phase, 'REST 补齐阶段');
  assert.equal(store.getEntity('question', 'q_rest_1')?.title, 'REST 补齐问题');
});
