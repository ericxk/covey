import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import * as U from '../client/src/cv/unread.ts';
import { buildRoom, filterActivityRows, targetRoomForTopic } from '../client/src/cv/room.ts';
import { buildMobileLobby, computeMobileBoardCounts } from '../client/src/cv/mobileLobby.ts';
import { isWorkPathValid, parseStoredTabs, parseWorkRoute, pruneTabs, tabPath } from '../client/src/cv/workTabs.ts';
import { paneMoreCapabilities, paneSlotKey, parsePaneTarget, targetToWorkTab, workTabToTarget } from '../client/src/cv/splitLayout.ts';
import { hidePhoneTabs } from '../client/src/cv/pageMotion.ts';
import { roomKey } from '../client/src/hooks/query-shared.ts';
import { mergeRoomInc, turnAt } from '../client/src/data/feedPage.ts';
import { changedTopicSignals, mergeSnapshot, pollPage } from '../client/src/data/snapshotMerge.ts';
import { buildResendPlan } from '../client/src/cv/recallState.ts';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(__dirname, '..');
const readSrc = (rel) => fs.readFileSync(path.join(WEB_ROOT, 'client/src', rel), 'utf8');

function memoryStore(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => { map.set(k, String(v)); },
    removeItem: (k) => { map.delete(k); },
    dump: () => Object.fromEntries(map.entries()),
  };
}

function makeSnap(overrides = {}) {
  return {
    butler_key: 'b-main',
    topics: [
      { key: 'b-main', kind: 'butler', number: null, title: '管家', state: '空闲', tone: 'idle', updated_at: 1000, project_key: null, latest: '好的，已记下' },
      { key: 'l-alpha', kind: 'lead', number: null, title: 'Alpha 负责人', state: '在做', tone: 'running', updated_at: 1200, project_key: 'alpha', latest: '正在跑 Alpha 测试' },
      { key: 't-18', kind: 'topic', number: 18, title: '查网关超时', state: '做完', tone: 'done', updated_at: 1150, project_key: null, latest: '根因已找到', unseen: false },
      { key: 't-19', kind: 'topic', number: 19, title: 'Alpha 子任务', state: '在做', tone: 'running', updated_at: 1180, project_key: 'alpha', latest: '写单测中', unseen: false },
    ],
    projects: [
      { key: 'alpha', title: 'Alpha 专项', status: '在做', lead_topic_key: 'l-alpha', started_at: 900, updated_at: 1200, avatar: 'fox' },
    ],
    questions: [],
    synced_at: '2026-12-08T09:00:00Z',
    room_reads: {
      butler: { key: 'bt-1', at: 1000 },
      'lead:alpha': { key: 'lt-1', at: 1100 },
      activity: { key: 'bt-1', at: 1000 },
    },
    room_unread: {
      butler: 2,
      'lead:alpha': 3,
      activity: 7,
    },
    ...overrides,
  };
}

test('跨端分房未读引擎：水位键校验、单调合并、v2 本地隔离与原房已读扣除', () => {
  assert.equal(U.roomReadKeyOf('butler'), 'butler');
  assert.equal(U.roomReadKeyOf('activity'), 'activity');
  assert.equal(U.roomReadKeyOf('lead', 'alpha_1'), 'lead:alpha_1');
  assert.equal(U.roomReadKeyOf('lead', ''), null);
  assert.equal(U.roomReadKeyOf('lead', 'bad space'), null);

  assert.deepEqual(U.mergeReadMark({ key: 'k1', at: 100 }, { key: 'k2', at: 120 }), { key: 'k2', at: 120 });
  assert.deepEqual(U.mergeReadMark({ key: 'k1', at: 150 }, { key: 'k2', at: 120 }), { key: 'k1', at: 150 });
  assert.deepEqual(U.mergeReadMark({ key: '', at: 120 }, { key: 'k2', at: 120 }), { key: 'k2', at: 120 });

  const st = memoryStore();
  U.saveRoomMark('butler', { key: 'b2', at: 200 }, st);
  U.saveRoomMark('butler', { key: 'b1', at: 100 }, st); // 旧水位不得回退
  assert.deepEqual(U.loadRoomMark('butler', st), { key: 'b2', at: 200 });
  U.saveRoomMark('lead:alpha', { key: 'l1', at: 300 }, st);
  assert.deepEqual(U.loadRoomMark('lead:alpha', st), { key: 'l1', at: 300 });
  assert.deepEqual(U.loadRoomMark('butler', st), { key: 'b2', at: 200 });

  // 全部动态中原房已读项不计入未读红点与分界线
  const rows = [
    { key: 'r1', role: 'agent', room_at: 100, home_room: 'butler' },
    { key: 'r2', role: 'agent', room_at: 150, home_room: 'lead:alpha' }, // 已在 lead:alpha 读过（<= 160）
    { key: 'r3', role: 'owner', room_at: 165, home_room: 'butler' }, // 自己说的，不计
    { key: 'r4', role: 'agent', room_at: 180, home_room: 'lead:alpha' }, // 未读
  ];
  const homeReads = { butler: { key: 'r1', at: 100 }, 'lead:alpha': { key: 'r2', at: 160 } };
  assert.equal(U.isHomeRead(rows[1], homeReads, 'activity'), true);
  assert.equal(U.isHomeRead(rows[3], homeReads, 'activity'), false);
  assert.equal(U.isHomeRead(rows[1], homeReads, 'lead:alpha'), false);

  const actUnread = U.unreadOf(rows, { key: 'r1', at: 100 }, { homeReads, currentRoomKey: 'activity' });
  assert.deepEqual(actUnread, { first: 3, n: 1 });
  assert.equal(U.lineBefore(rows, { key: 'r1', at: 100 }, { homeReads, currentRoomKey: 'activity' }), 3);
});

test('跨端水位上报调度：1.5s 防抖合并与切后台 keepalive 批量冲刷', () => {
  U.resetRoomReadSyncForTest();
  const sentImmediate = [];
  const sentKeepalive = [];

  // 防抖期间连续推进同一房间，flush 时只发出最高水位
  U.scheduleRoomReadSync('butler', { key: 'k1', at: 100 }, { debounceMs: 5000, send: async (r) => sentImmediate.push(r) });
  U.scheduleRoomReadSync('butler', { key: 'k2', at: 150 }, { debounceMs: 5000, send: async (r) => sentImmediate.push(r) });
  U.scheduleRoomReadSync('butler', { key: 'k0', at: 90 }, { debounceMs: 5000, send: async (r) => sentImmediate.push(r) });
  U.scheduleRoomReadSync('activity', { key: 'a1', at: 200 }, { debounceMs: 5000, send: async (r) => sentImmediate.push(r) });
  assert.equal(sentImmediate.length, 0);

  const flushed = U.flushRoomReadSync({ sendKeepalive: (r) => sentKeepalive.push(r) });
  assert.equal(flushed.length, 2);
  assert.equal(sentKeepalive.length, 1);
  assert.deepEqual(sentKeepalive[0], {
    items: [
      { room_key: 'butler', turn_key: 'k2', read_at: 150 },
      { room_key: 'activity', turn_key: 'a1', read_at: 200 },
    ],
  });

  // immediate=true 立刻发送单条
  U.scheduleRoomReadSync('activity', { key: 'a2', at: 260 }, { immediate: true, send: async (r) => sentImmediate.push(r) });
  assert.deepEqual(sentImmediate, [{ room_key: 'activity', turn_key: 'a2', read_at: 260 }]);
  U.resetRoomReadSyncForTest();
});

test('room.ts：O(1) handoff_ref 精确去重、无 6 小时子串误杀、source_op 精确回收与成员/未读筛选', () => {
  const snap = makeSnap();
  const turns = [
    {
      key: 'b-u1', topic_key: 'b-main', seq: 1, role: 'owner', status: 'done', body: '帮我查一下 Alpha',
      job_id: null, started_at: 1000, ended_at: 1000, room_at: 1000, message_id: 'msg-100', artifacts: [],
    },
    {
      key: 'b-a1', topic_key: 'b-main', seq: 2, role: 'agent', status: 'done', body: '已转交 Alpha 负责人',
      job_id: '42', started_at: 1001, ended_at: 1002, room_at: 1002,
      handed: [{ kind: 'lead', key: 'l-alpha', project_key: 'alpha', title: 'Alpha 专项' }], artifacts: [],
    },
    // 带 handoff_ref 指向 msg-100 的转交副本：必须被 O(1) 精确去重
    {
      key: 'l-u1', topic_key: 'l-alpha', seq: 1, role: 'owner', status: 'done', body: '帮我查一下 Alpha',
      job_id: null, started_at: 1003, ended_at: 1003, room_at: 1003, via: 'butler',
      handoff_ref: { kind: 'project_send', from_room: 'butler', to_room: 'lead:alpha', source_message_id: 'msg-100', from_job_key: 'b-main:42' },
      artifacts: [],
    },
    // 另一条不带匹配 handoff_ref 的独立转交副本（管家原话已滚出窗口）：必须保留并标明路由
    {
      key: 'l-u2', topic_key: 'l-alpha', seq: 2, role: 'owner', status: 'done', body: '帮我查一下 Alpha',
      job_id: null, started_at: 1050, ended_at: 1050, room_at: 1050, via: 'butler',
      handoff_ref: { kind: 'project_send', from_room: 'butler', to_room: 'lead:alpha', source_message_id: 'msg-missing' },
      artifacts: [],
    },
    {
      key: 'l-a1', topic_key: 'l-alpha', seq: 3, role: 'agent', status: 'done', body: 'Alpha 排查结果如下',
      job_id: '99', started_at: 1055, ended_at: 1060, room_at: 1060, home_room: 'lead:alpha', artifacts: [],
    },
  ];
  const outbox = [
    { op_id: 'op-1', kind: 'say', state: 'done', topic_key: 't-18', created_at: '2026-12-08T01:00:00Z', payload: { text: '继续查一下' } },
  ];

  const built = buildRoom({ turns, outbox, snap, butler: 'b-main' });
  assert.equal(built.some((r) => r.key === 'l-u1'), false, 'handoff_ref 命中管家原话时应精确去重');
  const keptFallback = built.find((r) => r.key === 'l-u2');
  assert.ok(keptFallback, '原话不在当前窗口时保留负责人侧副本，不被 6 小时子串模糊误杀');
  assert.match(keptFallback.route ?? '', /管家.*Alpha/u);
  assert.equal(built.some((r) => r.key === 'ob-op-1'), true, '未在 turns 中按 source_op 回显的普通话题发件应保留');

  // 当 turns 中存在同 source_op 回显时，outbox 补行被精确回收
  const builtEchoed = buildRoom({
    turns: [...turns, { key: 't18-u1', topic_key: 't-18', seq: 5, role: 'owner', status: 'done', body: '其他文本', source_op: 'op-1', job_id: null, started_at: 1100, ended_at: 1100, artifacts: [] }],
    outbox,
    snap,
    butler: 'b-main',
  });
  assert.equal(builtEchoed.some((r) => r.key === 'ob-op-1'), false, '命中 source_op 后 outbox 补行应被精确回收');

  // targetRoomForTopic 精确映射
  assert.equal(targetRoomForTopic('b-main', 'b-main', snap), 'butler');
  assert.equal(targetRoomForTopic('l-alpha', 'b-main', snap), 'lead:alpha');
  assert.equal(targetRoomForTopic('t-18', 'b-main', snap), 'topic:t-18');

  // filterActivityRows：按 lead:alpha 与只看未读筛选
  const onlyAlpha = filterActivityRows(built, { memberKey: 'lead:alpha', butlerKey: 'b-main', snap });
  assert.equal(onlyAlpha.some((r) => r.key === 'b-a1'), false);
  assert.equal(onlyAlpha.some((r) => r.key === 'l-a1'), true);

  const unreadAct = filterActivityRows(built, {
    butlerKey: 'b-main',
    snap,
    unreadOnly: true,
    activityMark: { key: 'b-a1', at: 1002 },
    homeReads: { 'lead:alpha': { key: 'l-a1', at: 1060 } },
  });
  assert.equal(unreadAct.some((r) => r.key === 'l-a1'), false, '原房已读条目在只看未读筛选中应被扣除');
});

test('数据层：roomKey 三路隔离、turnAt 优先 room_at、mergeRoomInc 不吞 room_read、pollPage 识别 /activity', () => {
  assert.deepEqual(roomKey({ scope: 'butler' }), ['room', 'butler']);
  assert.deepEqual(roomKey({ scope: 'lead', project: 'alpha' }), ['room', 'project', 'alpha']);
  assert.deepEqual(roomKey({ scope: 'activity', role: 'all', unreadOnly: false }), ['room', 'activity', 'all', 'all']);
  assert.deepEqual(roomKey({ scope: 'activity', role: 'lead', unreadOnly: true }), ['room', 'activity', 'lead', 'unread']);

  assert.equal(turnAt({ key: 't1', seq: 1, role: 'agent', status: 'done', body: '', job_id: null, started_at: 10, ended_at: 20, room_at: 99, artifacts: [] }), 99);

  const prev = { butler_key: 'b-main', turns: [], outbox: [], cursor: 'c1', room_read: { key: 'k1', at: 100 } };
  const next = mergeRoomInc(prev, { butler_key: 'b-main', turns: [], outbox: [], cursor: 'c2', room_read: { key: 'k2', at: 200 } });
  assert.notEqual(next, prev, '零轮次变更但 room_read 更新时不得走短路返回旧引用');
  assert.deepEqual(next.room_read, { key: 'k2', at: 200 });

  assert.equal(pollPage('/activity'), 'conv');
  assert.equal(pollPage('/butler'), 'conv');

  const s1 = makeSnap();
  const s2 = makeSnap({ room_reads: { ...s1.room_reads, butler: { key: 'bt-2', at: 1250 } } });
  const diff = changedTopicSignals(s1, s2);
  assert.equal(diff.butlerChanged, true);
  assert.equal(diff.activityChanged, true);

  const merged = mergeSnapshot(s1, { ...s2, partial: false, projects_partial: false, room_reads: undefined, room_unread: undefined });
  assert.deepEqual(merged?.room_reads, s1.room_reads, '缺失 room_reads 的兼容响应应保留上一份水位');
});

test('手机大厅方案 B：顶部双行（管家 + 全部动态）、纯管家不被活跃负责人污染、底栏消息红点不叠加全部动态', () => {
  const snap = makeSnap();
  const counts = computeMobileBoardCounts(snap, 1300, true);
  assert.equal(counts.lobbyUnread, 0, '全部动态 room_unread.activity=7 绝不叠加到底栏「消息」红点');

  const view = buildMobileLobby(snap, 1300, true, 'all');
  const butlerRow = view.feed[0];
  const activityRow = view.feed[1];
  assert.equal(butlerRow.kind, 'butler');
  assert.equal(butlerRow.to, '/butler');
  assert.equal(butlerRow.unread, 2);
  assert.equal(butlerRow.unreadTone, 'blue');
  assert.doesNotMatch(butlerRow.preview, /位负责人在做/u, '纯管家预览不得被无关活跃负责人污染');

  assert.equal(activityRow.kind, 'activity');
  assert.equal(activityRow.to, '/activity');
  assert.equal(activityRow.name, '全部动态');
  assert.equal(activityRow.unread, 7);
  assert.equal(activityRow.unreadTone, 'muted');

  const alphaRow = view.feed.find((x) => x.key === 'project:alpha');
  assert.ok(alphaRow && alphaRow.unread >= 3, '活跃专项行应纳入跨端 lead:alpha 未读');
});

test('路由、工作标签、分屏与手机二级页：全面支持 /activity 且纯管家分屏去成员菜单', () => {
  assert.deepEqual(parseWorkRoute('/activity'), { type: 'activity', key: 'activity' });
  assert.equal(tabPath({ type: 'activity', key: 'activity' }), '/activity');
  assert.deepEqual(parseStoredTabs(JSON.stringify([{ type: 'activity', key: 'activity' }, { type: 'butler', key: 'butler' }])), [
    { type: 'activity', key: 'activity' },
    { type: 'butler', key: 'butler' },
  ]);
  assert.equal(isWorkPathValid('/activity', new Set(), new Set(), undefined, false), true);
  assert.equal(pruneTabs([{ type: 'activity', key: 'activity' }], new Set(), new Set(), undefined, false).length, 1);

  assert.deepEqual(parsePaneTarget('/activity'), { kind: 'activity' });
  assert.equal(paneSlotKey({ kind: 'activity' }), '/activity');
  assert.deepEqual(targetToWorkTab({ kind: 'activity' }), { type: 'activity', key: 'activity' });
  assert.deepEqual(workTabToTarget({ type: 'activity', key: 'activity' }), { kind: 'activity' });

  const actCaps = paneMoreCapabilities({ kind: 'activity', hasMembers: true, canCopyLink: true });
  assert.equal(actCaps.showButton, true);
  assert.deepEqual(actCaps.items, ['members', 'copyLink']);

  const butlerCaps = paneMoreCapabilities({ kind: 'butler', hasMembers: false, canNewTopic: true, hasSession: true, canCopyLink: true });
  assert.equal(butlerCaps.items.includes('members'), false);

  assert.equal(hidePhoneTabs('/activity'), true);
  assert.equal(hidePhoneTabs('/butler'), true);
  assert.equal(hidePhoneTabs('/lobby'), false);
  assert.equal(hidePhoneTabs('/'), false);
});

test('源码结构守护：纯管家去 MemberMenu、桌面侧栏方案 B 树顶管家、Shell 保活与进层 CSS 零裸色', () => {
  const butlerSrc = readSrc('cv/ButlerPage.tsx');
  assert.doesNotMatch(butlerSrc, /MemberMenu/u, '纯管家页不得再挂载全员 MemberMenu');
  assert.match(butlerSrc, /scope:\s*'butler'/u);

  const sideSrc = readSrc('cv/Sidebar.tsx');
  assert.match(sideSrc, /<SideActivity\b/u);
  assert.match(sideSrc, /对话 · 管家与专项/u);
  assert.doesNotMatch(sideSrc, /<span className="a-gtitle">普通话题（最近）<\/span>/u, '移除底部重复的普通话题（最近）跳 /butler 入口');

  const shellSrc = readSrc('cv/Shell.tsx');
  assert.match(shellSrc, /path:\s*'\/activity'/u, '桌面 KEEP_DESKTOP 须保活 /activity');

  const css = readSrc('cv/room-split.css');
  assert.match(css, /@layer ui\s*\{/u);
  assert.match(css, /@layer phone\s*\{/u);
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'room-split.css 禁止裸十六进制色值');
  assert.doesNotMatch(css, /var\(--accent\)/u, 'room-split.css 禁止使用 --accent');

  // 边界守卫：过滤态暂停自动推已读、纯管家信任历史 feed_scopes、web_only 无 relayed_at 保留结论、全部动态可操作空态
  const scrollSrc = readSrc('cv/useFeedScroll.ts');
  assert.match(scrollSrc, /suspendAutoRead/u, '过滤态须暂停滚底自动推进全局已读水位');
  const convSrc = readSrc('cv/Conversation.tsx');
  assert.match(convSrc, /Array\.isArray\(r\.feed_scopes\)\)\s*return\s*r\.feed_scopes\.includes\('butler'\)/u, '纯管家页须优先按冻结的 feed_scopes 保留历史归属');
  assert.match(convSrc, /const suspendAutoRead: boolean = Boolean\(isActivityRoom/u);
  const actSrc = readSrc('cv/ActivityPage.tsx');
  assert.match(actSrc, /data-testid="activity-empty-unread"/u, '只看未读空态须提供一键切回全部按钮');
  assert.match(actSrc, /data-testid="activity-empty-all"/u, '零动态空态须提供清晰引导');
  const lobbySrc = readSrc('cv/MobileLobbyPage.tsx');
  assert.match(lobbySrc, /lobby-activity-mark-read/u, '手机大厅全部动态行须支持长按操作抽屉');
});

test('边界回归：web_only 无 relayed_at 但有 feed_scopes 的话题结论照常进入时间线；手机专项未读不与等待题重复叠加', () => {
  const snap = makeSnap({
    questions: [
      { token: 'q-1', topic_key: 'l-alpha', state: 'open', asked_at: 1210, questions: [{ id: '1', question: '确认？', options: [] }] },
    ],
  });
  const webOnlyTurns = [
    {
      key: 't18:2', topic_key: 't-18', seq: 2, role: 'agent', status: 'done', body: 'web_only 结论已出',
      job_id: '7', started_at: 1140, ended_at: 1150, room_at: 1150,
      feed_scopes: ['butler', 'activity'], home_room: 'topic:t-18', turn_project_key: '', artifacts: [],
    },
  ];
  const built = buildRoom({ turns: webOnlyTurns, outbox: [], snap, butler: 'b-main' });
  assert.equal(built.some((r) => r.key === 't18:2'), true, 'web_only 模式无 relayed_at 但带 feed_scopes 的话题结论必须保留');

  // 专项已有 1 个等待题 + room_unread['lead:alpha']=3（后端已将开放问题计入 room_unread），不得叠加成 4
  const view = buildMobileLobby(snap, 1300, true, 'all');
  const alphaRow = view.feed.find((x) => x.key === 'project:alpha');
  assert.equal(alphaRow?.unread, 3, '专项行未读取等待/新结果与跨端 room_unread 的最大值，不重复累加');

  // 独立话题仅更新 updated_at 而不改变状态/结论时，不误触发管家房间失效刷新
  const snap2 = makeSnap({
    topics: snap.topics.map((t) => (t.key === 't-18' ? { ...t, updated_at: 1299, ver: 9 } : t)),
  });
  const sig = changedTopicSignals(snap, snap2);
  assert.equal(sig.butlerChanged, false, '独立话题元数据跳动不误触纯管家刷新');
});

test('乐观已读防回弹：防抖窗口内快照轮询不得把未读数弹回旧值，服务端追平或超时后自动放行', () => {
  U.resetRoomReadSyncForTest();
  let cached = makeSnap();
  const fakeQc = {
    setQueryData: (_key, updater) => {
      cached = updater(cached);
    },
  };

  U.applyOptimisticRoomRead(fakeQc, 'activity', { key: 'a-new', at: 1500 }, 0);
  assert.equal(cached.room_unread.activity, 0);
  assert.deepEqual(cached.room_reads.activity, { key: 'a-new', at: 1500 });

  // 服务端尚未落库（room_reads.activity.at=1000, room_unread.activity=7）：轮询快照应被乐观水位护住
  const stalePoll = makeSnap();
  const shielded = U.overlayPendingRoomReads(stalePoll, Date.now() + 1000);
  assert.equal(shielded.room_unread.activity, 0, '防抖窗口内轮询不得把未读数弹回 7');
  assert.deepEqual(shielded.room_reads.activity, { key: 'a-new', at: 1500 });

  // 服务端落库追平后（at >= 1500）立即释放乐观覆写，恢复以服务端为准（哪怕又来了 1 条新未读）
  const caughtUp = makeSnap({
    room_reads: { ...stalePoll.room_reads, activity: { key: 'a-new', at: 1500 } },
    room_unread: { ...stalePoll.room_unread, activity: 1 },
  });
  const released = U.overlayPendingRoomReads(caughtUp, Date.now() + 2000);
  assert.equal(released.room_unread.activity, 1, '服务端追平水位后应交还服务端真实未读数');

  // 超时（超过 10s 且无待发请求）也自动过期，不永久锁死未读数
  U.applyOptimisticRoomRead(fakeQc, 'butler', { key: 'b-new', at: 1600 }, 0);
  const expired = U.overlayPendingRoomReads(makeSnap(), Date.now() + 15_000);
  assert.equal(expired.room_unread.butler, 2, '无在途同步且超过宽限期后应自动释放');
  U.resetRoomReadSyncForTest();
});

test('审校回归：topic:* 原房映射对齐后端、失败重发保留 target_room/from_activity、同水位防抖不饿死与关键结构守卫', async () => {
  const snap = makeSnap();
  const homeReads = { butler: { key: 'bt-2', at: 1200 }, 'lead:alpha': { key: 'lt-2', at: 1300 } };
  const ctx = { butlerKey: 'b-main', projects: snap.projects, topics: snap.topics };

  // 独立话题 topic:t-18（turn_project_key=''）映射到 butler，在 butler 读过即算原房已读
  assert.equal(
    U.resolveEffectiveHomeRoom({ home_room: 'topic:t-18', topic_key: 't-18', turn_project_key: '' }, ctx),
    'butler',
  );
  assert.equal(
    U.isHomeRead({ home_room: 'topic:t-18', topic_key: 't-18', turn_project_key: '', room_at: 1150 }, homeReads, 'activity', ctx),
    true,
  );
  // 专项子话题 topic:t-19（turn_project_key='alpha'）映射到 lead:alpha
  assert.equal(
    U.resolveEffectiveHomeRoom({ home_room: 'topic:t-19', topic_key: 't-19', turn_project_key: 'alpha' }, ctx),
    'lead:alpha',
  );
  assert.equal(
    U.isHomeRead({ home_room: 'topic:t-19', topic_key: 't-19', turn_project_key: 'alpha', room_at: 1250 }, homeReads, 'activity', ctx),
    true,
  );
  // 开放问题行（无 home_room，仅 topic_key）按所属专项/管家解析原房
  assert.equal(
    U.isHomeRead({ topic_key: 't-19', room_at: 1250 }, homeReads, 'activity', ctx),
    true,
  );

  // maxSnapRoomAt 覆盖本机时钟慢于服务端快照的场景
  assert.equal(U.maxSnapRoomAt(snap, 500), 1200);

  // buildResendPlan 必须透传 targetRoom 与 fromActivity
  const resend = buildResendPlan(
    {
      id: 'op-fail',
      text: '重试发送给负责人',
      at: 1000,
      baseSeq: 1,
      phase: 'failed',
      targetTopicKey: 'l-alpha',
      room: true,
      targetRoom: 'lead:alpha',
      fromActivity: true,
    },
    { viewTopicKey: 'activity', inRoom: true, roomLead: false, running: false, stopping: false, queuedNow: false, queuedJobsCount: 0, canQueueSend: false },
  );
  assert.equal(resend?.payload.target_room, 'lead:alpha');
  assert.equal(resend?.payload.from_activity, true);
  assert.equal(resend?.targetRoom, 'lead:alpha');
  assert.equal(resend?.fromActivity, true);

  // 同水位反复调用 scheduleRoomReadSync 不重置 timer，避免 1s 轮询饿死 PUT /api/room/read
  U.resetRoomReadSyncForTest();
  const sent = [];
  U.scheduleRoomReadSync('butler', { key: 'k9', at: 900 }, { debounceMs: 40, send: async (r) => sent.push(r) });
  await new Promise((r) => setTimeout(r, 25));
  U.scheduleRoomReadSync('butler', { key: 'k9', at: 900 }, { debounceMs: 40, send: async (r) => sent.push(r) });
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(sent.length, 1, '同水位重复排程不得重置原定时器导致饿死');
  U.resetRoomReadSyncForTest();

  // 关键源码防线检查
  assert.match(readSrc('api/workbench.ts'), /X-Suda-Csrf-Token/u, 'keepalive 必须附带托管态 CSRF 头');
  assert.match(readSrc('cv/Shell.tsx'), /registerRoomReadTransport/u, '入口壳必须尽早注册跨端上报传输层');
  assert.match(readSrc('cv/useConvRoute.tsx'), /bodyPicksRef/u, '正文 @ 胶囊同步不得误清底栏选中目标');
  assert.match(readSrc('cv/ActivityPage.tsx'), /act-split-toolbar/u, '桌面分屏打开全部动态须保留筛选与标已读工具栏');
  assert.doesNotMatch(readSrc('cv/room-split.css'), /--line-strong/u, '不得引用未定义的 --line-strong 令牌');
});
