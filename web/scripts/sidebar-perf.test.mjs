// 侧栏前端提速与 6 专项截断修复回归测试：
// 覆盖 overlaySnapshot 跨订阅共享缓存、WeakMap 索引、已结束专项拖出前置拦截、
// sideTree 未变专项与集合引用稳定、排序键预计算一致性与长列表虚拟滚动/窄订阅接线守卫。
// 跑：npm run test:sidebar-perf
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { isOpenQuestion } from '../shared/topicView.ts';
import { DONE_HOLD_MS, PENDING_OP_TTL_MS, overlaySnapshot } from '../client/src/data/pendingOps.ts';
import { applySideStoppedRetire, sideView } from '../client/src/cv/sideTree.ts';
import { candidates } from '../client/src/cv/collab.ts';
import { compareTopicsByRecent, selectTopicView, sortTopicsByRecent, sortTopicsByViewStatus } from '../client/src/cv/topicSelectors.ts';
import { compareSideTopics, sortSideTopics } from '../client/src/cv/sidePrefs.ts';
import { asks } from '../client/src/cv/projectData.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', 'client', 'src');
const readSrc = (rel) => readFileSync(join(SRC, rel), 'utf8');

function loadTsx(rel, stubs = {}) {
  const src = readSrc(rel);
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    throw new Error(`未提供 stub 的依赖：${id}`);
  };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(fakeRequire, mod, mod.exports);
  return mod.exports;
}

const useSnapMod = loadTsx('hooks/use-snapshot.ts', {
  '@tanstack/react-query': { keepPreviousData: () => {}, useQuery: () => ({}), useQueryClient: () => ({}) },
  react: { useCallback: (f) => f, useEffect: () => {}, useMemo: (f) => f(), useRef: (v) => ({ current: v }), useSyncExternalStore: () => false },
  '@shared/topicView': { isOpenQuestion },
  '@shared/api.interface': { isSnapshotUnchanged: () => false },
  '@client/src/api/workbench': {},
  '@client/src/data/snapCache': {},
  '@client/src/data/snapshotMerge': { calibStart: () => ({}) },
  '@client/src/lib/syncMeta': { setSyncedAt: () => {} },
  '@client/src/lib/topicIndex': { syncTopicIndex: () => {} },
  './use-catalog': { adoptDroppedTopics: () => {} },
  '@client/src/data/pendingOps': { DONE_HOLD_MS, PENDING_OP_TTL_MS, overlaySnapshot, pendingOps: { snapshotOps: () => [] } },
  '@client/src/cv/unread': { overlayPendingRoomReads: (s) => s },
  '@client/src/lib/keepAlive': { usePaneActive: () => true },
  '@client/src/lib/compactSnap': { isCompactSnap: () => false, markCompactSnap: () => {}, subscribeCompactSnap: () => () => {} },
  './query-shared': { KEEP_MS: 0, SNAPSHOT_KEY: ['snapshot'], quietWhenHidden: () => ({}), ROOM_KEY: ['room'], ACTIVITY_ROOM_KEY: ['activity'], projectKey: () => [], roomKey: () => [], turnsKey: () => [] },
});
const { cachedOverlaySnapshot, openQuestionsByTopicOf, projectMapOf, topicMapOf } = useSnapMod;

const NOW = 1_765_000_000;

function mkTopic(key, number, extra = {}) {
  return {
    key,
    kind: 'topic',
    number,
    title: `话题 ${key}`,
    project_key: null,
    state: '做完',
    tone: 'done',
    board: '',
    unseen: false,
    round: 1,
    started_at: NOW - 3600,
    updated_at: NOW - 600,
    harness: 'claude',
    model: 'opus',
    latest: '摘要',
    latest_role: 'agent',
    context: null,
    running: null,
    ...extra,
  };
}

function mkProject(key, title, extra = {}) {
  return {
    key,
    title,
    goal: '',
    status: '在做',
    updated_at: NOW - 100,
    topic_keys: [],
    ...extra,
  };
}

function mkSnap({ projects = [], topics = [], questions = [] } = {}) {
  return {
    synced_at: '2026-12-18T18:00:00Z',
    butler_key: 'butler',
    projects,
    topics,
    questions,
  };
}

test('cachedOverlaySnapshot：同一 (snap, opsList) 跨组件严格命中缓存复用引用，操作变更或过期后自动重算', () => {
  const snap = mkSnap({
    projects: [mkProject('p1', '专项一'), mkProject('p2', '专项二')],
    topics: [mkTopic('t1', 101, { project_key: 'p1', title: '原标题' })],
  });
  const emptyOps = [];
  const t0 = 1_765_000_000_000;

  // 空 opsList 多次读取命中同一缓存引用（含头像补齐后的对象）
  const rEmpty1 = cachedOverlaySnapshot(snap, emptyOps, t0);
  const rEmpty2 = cachedOverlaySnapshot(snap, emptyOps, t0 + 1000);
  assert.equal(rEmpty1, rEmpty2, '空 opsList 下多次订阅必须复用同一叠加结果引用');

  // 含乐观改名操作：有效期内严格复用引用
  const renameOp = {
    opId: 'op-1',
    kind: 'topic_rename',
    outboxKind: 'topic_rename',
    topicKey: 't1',
    phase: 'sending',
    message: '',
    createdAt: t0,
    updatedAt: t0,
    settled: false,
    intent: { type: 'topic_rename', title: '新标题' },
  };
  const ops1 = [renameOp];
  const r1 = cachedOverlaySnapshot(snap, ops1, t0 + 500);
  const r2 = cachedOverlaySnapshot(snap, ops1, t0 + 1000);
  assert.equal(r1, r2, '未过期前同 (snap, opsList) 必须命中共享缓存');
  assert.equal(r1.topics[0].title, '新标题');

  // 超过 PENDING_OP_TTL_MS 过期后自动失效重算并恢复原值
  const rExpired = cachedOverlaySnapshot(snap, ops1, t0 + PENDING_OP_TTL_MS + 1);
  assert.notEqual(rExpired, r1);
  assert.equal(rExpired.topics[0].title, '原标题');

  // done 态操作按 DONE_HOLD_MS 失效
  const doneOp = {
    ...renameOp,
    opId: 'op-2',
    phase: 'done',
    doneAt: t0 + 200,
    updatedAt: t0 + 200,
    settled: true,
  };
  const opsDone = [doneOp];
  const rDone1 = cachedOverlaySnapshot(snap, opsDone, t0 + 300);
  const rDone2 = cachedOverlaySnapshot(snap, opsDone, t0 + 400);
  assert.equal(rDone1, rDone2);
  assert.equal(rDone1.topics[0].title, '新标题');
  const rDoneExpired = cachedOverlaySnapshot(snap, opsDone, t0 + 200 + DONE_HOLD_MS + 1);
  assert.notEqual(rDoneExpired, rDone1);
  assert.equal(rDoneExpired.topics[0].title, '原标题');
});

test('topicMapOf / projectMapOf / openQuestionsByTopicOf：按数组引用 WeakMap 共享 O(1) 索引', () => {
  const topics = [mkTopic('t1', 1), mkTopic('t2', 2)];
  const projects = [mkProject('p1', '一'), mkProject('p2', '二')];
  const questions = [
    { token: 'q1', topic_key: 't1', state: 'open', questions: [] },
    { token: 'q2', topic_key: 't1', state: 'answered', questions: [] },
    { token: 'q3', topic_key: 't2', state: 'open', questions: [] },
  ];

  const tm1 = topicMapOf(topics);
  const tm2 = topicMapOf(topics);
  assert.equal(tm1, tm2, '同一 topics 数组必须命中共享 topicMap');
  assert.equal(tm1.get('t2')?.number, 2);

  const pm1 = projectMapOf(projects);
  const pm2 = projectMapOf(projects);
  assert.equal(pm1, pm2, '同一 projects 数组必须命中共享 projectMap');
  assert.equal(pm1.get('p1')?.title, '一');

  const qm1 = openQuestionsByTopicOf(questions);
  const qm2 = openQuestionsByTopicOf(questions);
  assert.equal(qm1, qm2, '同一 questions 数组必须命中共享 openQuestions 索引');
  assert.equal(qm1.get('t1')?.length, 1, '已答问题不应计入 open 索引');
  assert.equal(qm1.get('t1')?.[0].token, 'q1');
  assert.equal(qm1.get('t2')?.length, 1);
});

test('TitleEdit.moveTopicToProject：从已结束专项（做完/已取消）移出或拖入已结束专项时前置拦截提示，且乐观重开后按叠加快照放行', () => {
  const toasts = [];
  const sent = [];
  let activeOps = [];
  const titleEdit = loadTsx('cv/TitleEdit.tsx', {
    react: { default: {}, useEffect: () => {}, useRef: (v) => ({ current: v }), useState: (v) => [v, () => {}] },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    sonner: {
      toast: {
        error: (m) => toasts.push(['error', m]),
        success: (m) => toasts.push(['success', m]),
        message: (m) => toasts.push(['message', m]),
      },
    },
    '@shared/api.interface': { PROJECT_TITLE_MAX: 60, TOPIC_TITLE_MAX: 100 },
    '@client/src/hooks/use-workbench': {
      cachedOverlaySnapshot,
      newOpId: () => 'op-test',
      SNAPSHOT_KEY: ['snapshot'],
      useSettings: () => ({ data: undefined }),
      useTurns: () => ({ data: undefined }),
    },
    '@client/src/data/pendingOps': {
      pendingOps: { snapshotOps: () => activeOps },
    },
    '@client/src/data/topicRename': { RENAME_MS: 5000 },
    './opWords': { AWAITING_CONFIRM_WORD: '等确认' },
    './sendOp': {
      sendOp: (req) => {
        sent.push(req);
        return Promise.resolve({ phase: 'done' });
      },
    },
    './webOps': { canDo: () => true },
    './groups': { topicAllows: () => true },
    './topicSelectors': {
      selectProjectStatus: (p) => ({
        canCreateTopic: p.status !== '做完' && p.status !== '已取消',
      }),
    },
    './topicText': { topicDisplayTitle: (t) => t.title },
  });

  const snapData = mkSnap({
    projects: [
      mkProject('p-live', '活跃专项', { status: '在做' }),
      mkProject('p-folded', '收起专项', { status: '收起' }),
      mkProject('p-done', '已做完专项', { status: '做完' }),
      mkProject('p-cancel', '已取消专项', { status: '已取消' }),
    ],
  });
  const qc = { getQueryData: () => snapData };

  // 1. 从「做完」专项拖出 -> 拦截提示，不发 sendOp
  const okDone = titleEdit.moveTopicToProject(qc, mkTopic('t-done', 1, { project_key: 'p-done' }), null);
  assert.equal(okDone, false);
  assert.equal(sent.length, 0);
  assert.equal(toasts.at(-1)[1], titleEdit.ENDED_PROJECT_MOVE_ERROR);

  // 2. 从「已取消」专项拖入活跃专项 -> 拦截提示，不发 sendOp
  const okCancel = titleEdit.moveTopicToProject(qc, mkTopic('t-cancel', 2, { project_key: 'p-cancel' }), 'p-live', '活跃专项');
  assert.equal(okCancel, false);
  assert.equal(sent.length, 0);
  assert.equal(toasts.at(-1)[1], titleEdit.ENDED_PROJECT_MOVE_ERROR);

  // 3. 独立话题拖入「做完」专项 -> 拦截提示，不发 sendOp
  const okIntoDone = titleEdit.moveTopicToProject(qc, mkTopic('t-loose', 3, { project_key: null }), 'p-done', '已做完专项');
  assert.equal(okIntoDone, false);
  assert.equal(sent.length, 0);

  // 4. 从「收起」专项移出 -> 放行并发出 topic_move
  const okFolded = titleEdit.moveTopicToProject(qc, mkTopic('t-folded', 4, { project_key: 'p-folded' }), null);
  assert.equal(okFolded, true);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].kind, 'topic_move');
  assert.equal(sent[0].payload.project_key, null);

  // 5. P0-2 回归：原始快照仍为「做完」，但 pendingOps 有生效中的 project_reopen 乐观重开意图 -> 移入与移出均应放行
  const nowMs = Date.now();
  activeOps = [{
    opId: 'op-reopen-1',
    kind: 'project_reopen',
    outboxKind: 'project_reopen',
    projectKey: 'p-done',
    phase: 'sending',
    message: '',
    createdAt: nowMs,
    updatedAt: nowMs,
    settled: false,
    intent: { type: 'project_reopen' },
  }];
  const okIntoReopened = titleEdit.moveTopicToProject(qc, mkTopic('t-loose', 3, { project_key: null }), 'p-done', '已做完专项');
  assert.equal(okIntoReopened, true, '乐观重开后的专项应允许立即移入话题');
  const okOutReopened = titleEdit.moveTopicToProject(qc, mkTopic('t-done', 1, { project_key: 'p-done' }), null);
  assert.equal(okOutReopened, true, '乐观重开后的专项应允许立即移出话题');
  assert.equal(sent.length, 3);
  activeOps = [];
});

test('sideTree.ts：单个无关话题后台心跳更新时，未变专项与管家集合严格复用原对象引用', () => {
  const projects = Array.from({ length: 12 }, (_, i) => mkProject(`p-${i + 1}`, `专项 ${i + 1}`, { updated_at: NOW - i * 10 }));
  const projTopics = projects.map((p, i) => mkTopic(`tp-${i + 1}`, 200 + i, {
    project_key: p.key,
    state: i === 0 ? '在做' : '做完',
    tone: i === 0 ? 'running' : 'done',
    running: i === 0 ? { started_at: NOW - 120, step_label: '编译', step_kind: 'command', plan_done: 1, plan_total: 4 } : null,
    updated_at: NOW - 50 - i,
  }));
  const looseTopics = Array.from({ length: 40 }, (_, i) => mkTopic(`tl-${i + 1}`, 1000 + i, {
    updated_at: NOW - 200 - i,
  }));
  const butlerTopic = mkTopic('butler', null, { kind: 'butler', title: '管家' });

  const snap1 = mkSnap({ projects, topics: [butlerTopic, ...projTopics, ...looseTopics] });
  const base1 = sideView(snap1, NOW, undefined, true);
  const view1 = applySideStoppedRetire(base1, NOW, true, {});

  // 第 2 次轮询：只改变 p-1 下 tp-1 的心跳 updated_at 与进度，其余 11 个专项与 40 个管家话题完全不动
  const updatedTp1 = {
    ...projTopics[0],
    updated_at: NOW - 1,
    running: { started_at: NOW - 120, step_label: '测试', step_kind: 'command', plan_done: 2, plan_total: 4 },
  };
  const snap2 = mkSnap({
    projects,
    topics: [butlerTopic, updatedTp1, ...projTopics.slice(1), ...looseTopics],
  });
  const base2 = sideView(snap2, NOW, undefined, true);
  const view2 = applySideStoppedRetire(base2, NOW, true, {});

  // p-1 已变，产生新对象；p-2..p-12 必须全部严格复用上一轮 SideProject 与 topics 数组引用
  const g1ByKey = new Map(view1.groups.map((g) => [g.p.key, g]));
  const g2ByKey = new Map(view2.groups.map((g) => [g.p.key, g]));
  assert.notEqual(g2ByKey.get('p-1'), g1ByKey.get('p-1'), '发生变动的专项应更新引用');
  for (let i = 2; i <= 12; i += 1) {
    const k = `p-${i}`;
    assert.equal(g2ByKey.get(k), g1ByKey.get(k), `未变专项 ${k} 必须复用原 SideProject 对象引用`);
    assert.equal(g2ByKey.get(k).topics, g1ByKey.get(k).topics, `未变专项 ${k} 必须复用原 topics 数组引用`);
  }

  // 共享 Set 与未变管家列表引用保持稳定
  assert.equal(view2.qKeys, view1.qKeys, '未变 qKeys Set 须复用原引用');
  assert.equal(view2.stoppedKeys, view1.stoppedKeys, '未变 stoppedKeys Set 须复用原引用');
  assert.equal(view2.alertStoppedKeys, view1.alertStoppedKeys, '未变 alertStoppedKeys Set 须复用原引用');
  assert.equal(view2.retiredStoppedKeys, view1.retiredStoppedKeys, '未变 retiredStoppedKeys Set 须复用原引用');
  assert.equal(view2.loose, view1.loose, '未变 loose 数组须复用原引用');
  assert.equal(view2.looseMain, view1.looseMain, '未变 looseMain 数组须复用原引用');
  assert.equal(view2.looseHot, view1.looseHot, '未变 looseHot 数组须复用原引用');
  assert.equal(view2.looseHotKeys, view1.looseHotKeys, '未变 looseHotKeys Set 须复用原引用');
  assert.equal(view2.pins, view1.pins, '未变 pins 数组须复用原引用');
});

test('排序键预计算：sortTopicsByRecent / sortSideTopics / sortTopicsByViewStatus 与原比较器完全等价', () => {
  const sample = [
    mkTopic('t-done-old', 10, { updated_at: NOW - 500 }),
    mkTopic('t-wait', 11, { state: '等你', tone: 'waiting', board: 'waiting', updated_at: NOW - 900 }),
    mkTopic('t-stop', 12, { state: '停住了', tone: 'stopped', board: 'stopped', updated_at: NOW - 400 }),
    mkTopic('t-stop-ret', 13, { state: '停住了', tone: 'stopped', board: 'stopped', updated_at: NOW - 30 }),
    mkTopic('t-run-a', 14, { state: '在做', tone: 'running', running: { started_at: NOW - 300 }, updated_at: NOW - 2 }),
    mkTopic('t-run-b', 15, { state: '在做', tone: 'running', running: { started_at: NOW - 100 }, updated_at: NOW - 50 }),
    mkTopic('t-queued', 16, { state: '排队中', tone: 'queued', started_at: NOW - 50, updated_at: NOW - 40 }),
    mkTopic('t-unseen', 17, { state: '做完', tone: 'done', unseen: true, updated_at: NOW - 80 }),
    mkTopic('t-nonum', null, { state: '做完', tone: 'done', updated_at: NOW - 10 }),
  ];
  const ctx = {
    qKeys: new Set(['t-wait']),
    stoppedKeys: new Set(['t-stop']),
    retiredStoppedKeys: new Set(['t-stop-ret']),
    now: NOW,
    live: true,
  };

  // sortTopicsByRecent 与 compareTopicsByRecent 一致
  const recentFast = sortTopicsByRecent(sample, ctx).map((t) => t.key);
  const recentRef = [...sample].sort((a, b) => compareTopicsByRecent(a, b, ctx)).map((t) => t.key);
  assert.deepEqual(recentFast, recentRef);

  // sortSideTopics 四档排序与 compareSideTopics 一致
  for (const mode of ['status', 'recent', 'number_desc', 'number_asc']) {
    const fast = sortSideTopics(sample, mode, ctx).map((t) => t.key);
    const ref = [...sample].sort((a, b) => compareSideTopics(a, b, mode, ctx)).map((t) => t.key);
    assert.deepEqual(fast, ref, `sortSideTopics(${mode}) 必须与 compareSideTopics 结果完全一致`);
  }

  // sortTopicsByViewStatus 按视图状态排序稳定且无异常
  const byView = sortTopicsByViewStatus(sample, ctx);
  assert.equal(byView.length, sample.length);
  assert.equal(byView[0].key, 't-wait');

  // 单遍 asks() 传入预计算 qKeys 与不传一致
  const snap = mkSnap({ topics: sample, questions: [{ token: 'q1', topic_key: 't-wait', state: 'open', questions: [] }] });
  const a1 = asks(snap, NOW);
  const a2 = asks(snap, NOW, undefined, new Set(['t-wait']));
  assert.deepEqual(a2.waiting.map((t) => t.key), a1.waiting.map((t) => t.key));
  assert.deepEqual(a2.stopped.map((t) => t.key), a1.stopped.map((t) => t.key));
  assert.deepEqual(a2.stuck.map((t) => t.key), a1.stuck.map((t) => t.key));
});

test('前端提速、搜索框激活、虚拟滚动与窄订阅源码守卫', () => {
  const actionsSrc = readSrc('cv/actions.ts');
  assert.doesNotMatch(actionsSrc, /maxMoveTargets\s*=\s*6\b/u, 'actions.ts 不得残留默认 6 个目标专项硬截断');

  // 四处归属调整菜单均具备 >= 8 搜索框
  assert.match(readSrc('cv/SideMenu.tsx'), /data-testid="side-menu-move-search"/u);
  assert.match(readSrc('cv/m/PhoneActionSheet.tsx'), /data-testid="phone-action-move-search"/u);
  assert.match(readSrc('cv/TopicPage.tsx'), /data-testid="topic-more-move-search"/u);
  assert.match(readSrc('cv/TopicHeadMore.tsx'), /data-testid="topic-head-more-move-search"/u);
  assert.match(readSrc('cv/SplitPaneMoreMenu.tsx'), /data-testid="split-more-move-search"/u);

  // Shell.tsx 窄订阅且清理标签移出渲染
  const shellSrc = readSrc('cv/Shell.tsx');
  assert.match(shellSrc, /useSnapshotStatus\(/u, 'Shell 应改用窄订阅 useSnapshotStatus');
  assert.doesNotMatch(shellSrc, /\buseSnapshot\(/u, 'Shell 不得再全量订阅 useSnapshot');
  assert.match(shellSrc, /getQueryCache\(\)\.subscribe\(/u, 'Shell 标签清理应移出渲染改为缓存订阅');

  // Sidebar.tsx 去掉重复 overlaySnapshot、独立分钟时钟、接入 VirtualRows
  const sidebarSrc = readSrc('cv/Sidebar.tsx');
  assert.match(sidebarSrc, /useRawSnapshot\(/u, 'Sidebar 应订阅原始快照避免双重乐观叠加');
  assert.match(sidebarSrc, /cachedOverlaySnapshot\(/u, 'Sidebar 应走共享缓存叠加');
  assert.doesNotMatch(sidebarSrc, /\boverlaySnapshot\(/u, 'Sidebar 不得直接调用无缓存的 overlaySnapshot');
  assert.match(sidebarSrc, /const now:\s*number\s*=\s*useTick\(60_000\)/u, 'Sidebar 相对时间应改用独立分钟时钟');
  assert.match(sidebarSrc, /<VirtualRows\b/u, 'Sidebar 管家与历史专项长列表须接入 VirtualRows 虚拟滚动');
  assert.match(sidebarSrc, /id="side-earlier-projects"/u, '历史专项列表须保留 #side-earlier-projects 锚点');

  // TopicPage.tsx 与 Conversation.tsx 窄切片订阅（房间与单话题分路，避免房间模式整份快照经 select 深比对克隆）
  const topicPageSrc = readSrc('cv/TopicPage.tsx');
  assert.match(topicPageSrc, /useSnapshotSelect\(/u, 'TopicPage 与 TopicHead 须使用窄切片订阅');
  assert.doesNotMatch(topicPageSrc, /\buseSnapshot\(/u, 'TopicPage.tsx 不得残留全量 useSnapshot');
  assert.doesNotMatch(topicPageSrc, /if\s*\(!tFlags\.move\)\s*return\s+null\s*;/u, 'P1-2：MobileTopicMovePanel 不可在 !tFlags.move 时直接 return null 造成空白抽屉');
  assert.match(topicPageSrc, /data-testid="topic-more-move-blocked"/u, 'P1-2：权限失效时须保留返回头部与明确说明');

  const convSrc = readSrc('cv/Conversation.tsx');
  assert.match(convSrc, /RoomConversation/u, 'P1-1：Conversation 须拆出 RoomConversation 直接复用 useSnapshot');
  assert.match(convSrc, /TopicConversation/u, 'P1-1：Conversation 须拆出 TopicConversation 走单话题 useSnapshotSelect');
  assert.doesNotMatch(convSrc, /\bfullSnap\b/u, 'P1-1：不得把整份 fullSnap 塞进 useSnapshotSelect 触发 replaceEqualDeep 克隆');
  assert.match(convSrc, /handoverMiniSnap/u, 'P1-3：单话题含 handover 行时须窄订阅引用目标态');
  assert.match(convSrc, /questionSourceSnapTopic/u, 'P1-3：questionSourceTopic 须窄订阅来源话题引用');
  assert.match(convSrc, /pendingOps\.subscribeSnapshot\(/u, 'P2-2：话题状态索引同步须订阅 pendingOps 乐观变化');

  // P0-1：历史专项虚拟列表与 CSS margin 归零对齐
  assert.match(sidebarSrc, /id="side-earlier-projects"[\s\S]{0,400}gap=\{4\}/u, 'P0-1：历史专项 VirtualRows 须设 gap={4}');
  assert.match(sidebarSrc, /allowVirtualTopics=\{false\}/u, 'P1-6：历史专项虚拟列表内须禁用嵌套 VirtualRows');
  assert.match(sidebarSrc, /SideCapsCtx/u, 'P1-5：Sidebar 须通过 SideCapsCtx 下传权限，消除 TopicRow 每行 QueryObserver');
  assert.doesNotMatch(sidebarSrc, /useSideMenuOn\(/u, 'P1-5：TopicRow 不得再直接调用 useSideMenuOn()');
  assert.match(sidebarSrc, /stopRenameIf\(/u, 'P1-6：虚拟滚动行卸载时须按 rid 安全清理改名状态');
  assert.match(sidebarSrc, /projectExpandMemo/u, 'P1-6：历史专项滚出视口再滚回时须保留组内展开条数');

  // P1-5：flip.ts 入口短路虚拟容器 + lib/virtual.tsx 跳过 .ui-glide-mark
  const flipSrc = readSrc('cv/flip.ts');
  assert.match(flipSrc, /data-virtual-list/u, 'flip.ts 须跳过虚拟滚动容器避免滚动重排风暴');
  assert.match(flipSrc, /allInVirtual/u, 'P1-5：flip.ts MutationObserver 回调须在入口短路虚拟容器内变更');
  assert.match(readSrc('lib/virtual.tsx'), /ui-glide-mark/u, 'P1-5：VirtualRows observeTree 须跳过 .ui-glide-mark');

  // P1-4：useConvRoute infoMap 窄订阅与 candidates WeakMap 缓存
  assert.match(readSrc('cv/useConvRoute.tsx'), /mentionSnapSig/u, 'P1-4：useConvRoute infoMap 在有 @ 胶囊时须随快照就绪刷新');

  // P1-7 & P2-5：打磨规范（桌面清空热区 >=24px、圆角令牌、focus-within、手机移动列表独立滚动与左右齐边、Escape 组字守卫）
  const desktopCss = readSrc('cv/desktop-v4.css');
  assert.match(desktopCss, /\[data-virtual-list="1"\]\s+\.a-grp\s*\{[^}]*margin:\s*0/u, 'P0-1：虚拟容器内 .a-grp 须归零 margin');
  assert.match(desktopCss, /\.tp-ctx-search:focus-within/u, 'P1-7：.tp-ctx-search 须补 :focus-within 焦点反馈');
  assert.match(desktopCss, /\.tp-ctx-search\s*\{[^}]*background:\s*var\(--ui-field\)/u, 'P1-7：.tp-ctx-search 须使用 var(--ui-field)');
  assert.match(desktopCss, /\.tp-ctx-search-x\s*\{[^}]*min-width:\s*24px;[^}]*min-height:\s*24px;[^}]*border-radius:\s*var\(--ui-r-chip\)/u, 'P1-7：.tp-ctx-search-x 热区须 >=24px 且使用 --ui-r-chip');
  const mobileCss = readSrc('cv/m/mobile-v4.css');
  assert.match(mobileCss, /\.m-move-search\s*\{[^}]*margin:\s*0;/u, 'P1-7：.m-move-search 须去掉左右 12px 缩进与 .tm-item 齐边');
  assert.match(mobileCss, /\.m-move-targets\s*\{[^}]*overflow-y:\s*auto;/u, 'P1-7：手机操作面板目标列表须有独立滚动区');
  assert.match(readSrc('cv/m/PhoneActionSheet.tsx'), /data-testid="phone-action-move-targets"/u, 'P1-7：PhoneActionSheet 目标专项须包进独立滚动容器');
  assert.match(readSrc('cv/SideMenu.tsx'), /e\.isComposing\s*\|\|\s*e\.keyCode\s*===\s*229/u, 'P2-5：SideMenu Escape 监听须带输入法组字守卫');
  assert.match(shellSrc, /const\s+ShellWarmup\b/u, 'P2-1：useWarmup 须隔离进零 DOM 子组件 ShellWarmup');
});

test('collab.candidates WeakMap 缓存命中与 selectTopicView 缓存字段守卫（P1-4 / P2-3）', () => {
  const snap = mkSnap({
    projects: [mkProject('p1', '专项一')],
    topics: [
      mkTopic('butler', null, { kind: 'butler', title: '管家' }),
      mkTopic('t1', 1, { title: '话题一', updated_at: NOW - 10 }),
      mkTopic('t2', 2, { title: '话题二', updated_at: NOW - 20 }),
    ],
  });
  const c1 = candidates(snap, ['t1']);
  const c2 = candidates(snap, ['t1']);
  const cAll = candidates(snap, []);
  assert.equal(c1, c2, '同 (snap, except) 连续调用 candidates 须严格命中 WeakMap 缓存');
  assert.notEqual(c1, cAll, '不同 except 须分开缓存');
  assert.ok(!c1.some((x) => x.key === 't1'));

  // P2-3：kind / started_by.by / updated_at 就地变化或无 board 旧快照带 now 时不得返回脏缓存
  const mutTopic = mkTopic('t-mut', 99, {
    state: '停住了',
    tone: 'stopped',
    board: 'stopped',
    updated_at: NOW - 100,
    started_by: { by: 'owner' },
  });
  const vOwner = selectTopicView(mutTopic);
  assert.equal(vOwner.pressing, true);
  mutTopic.started_by = { by: 'member' };
  const vMember = selectTopicView(mutTopic);
  assert.equal(vMember.pressing, false, 'started_by.by 就地变化后不得命中旧缓存');

  const legacyTopic = mkTopic('t-legacy', 100, {
    state: '停住了',
    tone: 'stopped',
    board: undefined,
    updated_at: NOW - 100,
  });
  const vRecent = selectTopicView(legacyTopic, { now: NOW });
  assert.equal(vRecent.tone, 'stopped');
  const vOld = selectTopicView(legacyTopic, { now: NOW + 7 * 86400 });
  assert.equal(vOld.tone, 'cancelled', '无 board 旧话题按新 now 超过停住窗须重算为 cancelled');
});

test('SideMenu.stopRenameIf：仅当 rid 匹配时复位改名态，避免虚拟行卸载误伤其他行（P1-6）', () => {
  let stateCalls = 0;
  const sideMenuMod = loadTsx('cv/SideMenu.tsx', {
    react: { default: {}, useEffect: () => {}, useLayoutEffect: () => {}, useRef: (v) => ({ current: v }), useState: (v) => [v, () => {}], useSyncExternalStore: (_sub, get) => get() },
    'react-dom': { createPortal: (x) => x },
    'react-router-dom': { useLocation: () => ({ pathname: '/' }), useNavigate: () => () => {} },
    '@tanstack/react-query': { useQueryClient: () => ({}) },
    'lucide-react': {},
    sonner: { toast: {} },
    '@shared/api.interface': {},
    '@client/src/data/topicPins': { isPinned: () => false },
    '@client/src/hooks/use-workbench': { newOpId: () => 'op', useSnapshot: () => ({ data: undefined }) },
    './actions': { butlerActionFlags: () => ({}), copyActionLink: () => {}, projectActionFlags: () => ({}), topicActionFlags: () => ({}), useActionCaps: () => ({}) },
    './PinBits': { usePinTopic: () => () => {} },
    './TitleEdit': { moveTopicToProject: () => true },
    './ProjectAvatarPicker': { openAvatarPicker: () => {} },
    './opWords': { AWAITING_CONFIRM_WORD: '', opWords: () => '' },
    './sendOp': { sendOp: () => Promise.resolve({ phase: 'done' }) },
    './sideGroupTopics': { quickRerunAction: () => null },
    './topicSelectors': { selectTopicView: () => ({ stopped: false }) },
    './useFloatingPop': { portalRoot: () => null },
    './projectmenu.css': {},
  });
  sideMenuMod.startRename('project:p1:t1');
  assert.equal(sideMenuMod.useRenaming('project:p1:t1'), true);
  sideMenuMod.stopRenameIf('project:p1:t2');
  assert.equal(sideMenuMod.useRenaming('project:p1:t1'), true, '其他行卸载不得清掉当前正在改名的行');
  sideMenuMod.stopRenameIf('project:p1:t1');
  assert.equal(sideMenuMod.useRenaming('project:p1:t1'), false, '当前改名行卸载必须安全复位改名态');
  stateCalls += 1;
  assert.equal(stateCalls, 1);
});
