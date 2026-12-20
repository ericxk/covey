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
