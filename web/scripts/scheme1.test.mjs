// 方案 1（常驻专项树 + 顶部多话题标签页）核心纯函数与 4 项痛点修复单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/scheme1.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as WT from '../client/src/cv/workTabs.ts';
import { dateDividerLabel } from '../client/src/cv/format.ts';
import * as K from '../client/src/cv/opTrack.ts';
import * as U from '../client/src/cv/upgrade.ts';
import * as G from '../client/src/cv/groups.ts';
import * as P from '../client/src/cv/sidePrefs.ts';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('工作标签栏：解析路由、增删标签、关闭激活标签回落相邻项、上限裁剪与快照清理', () => {
  assert.deepEqual(WT.parseWorkRoute('/topics/t1'), { type: 'topic', key: 't1' });
  assert.deepEqual(WT.parseWorkRoute('/projects/p1/memory'), { type: 'project', key: 'p1' });
  assert.equal(WT.parseWorkRoute('/'), null);
  assert.equal(WT.parseWorkRoute('/settings/workspace'), null);
  assert.equal(WT.isSettingsPath('/settings/workspace'), true);
  assert.equal(WT.isSettingsPath('/topics/t1'), false);

  let tabs = [];
  tabs = WT.addTab(tabs, { type: 'topic', key: 't1' });
  tabs = WT.addTab(tabs, { type: 'project', key: 'p1' });
  tabs = WT.addTab(tabs, { type: 'topic', key: 't2' });
  // 重复加入不改原顺序
  assert.deepEqual(WT.addTab(tabs, { type: 'project', key: 'p1' }), tabs);
  // 关闭非当前标签不跳页
  const r1 = WT.removeTab(tabs, { type: 'project', key: 'p1' }, '/topics/t2');
  assert.equal(r1.nextPath, null);
  assert.deepEqual(r1.tabs.map(WT.tabId), ['topic:t1', 'topic:t2']);
  // 关闭当前标签切到相邻项，全关后回看板 /
  const r2 = WT.removeTab(r1.tabs, { type: 'topic', key: 't2' }, '/topics/t2');
  assert.equal(r2.nextPath, '/topics/t1');
  const r3 = WT.removeTab(r2.tabs, { type: 'topic', key: 't1' }, '/topics/t1');
  assert.equal(r3.nextPath, '/');
  assert.deepEqual(r3.tabs, []);
  // 上限裁剪
  let many = [];
  for (let i = 1; i <= 15; i += 1) many = WT.addTab(many, { type: 'topic', key: `t${i}` }, 12);
  assert.equal(many.length, 12);
  assert.equal(many[0].key, 't4');
  // 清理不存在项与持久化解析
  const pruned = WT.pruneTabs([{ type: 'topic', key: 't1' }, { type: 'topic', key: 'gone' }, { type: 'project', key: 'p1' }], new Set(['t1']), new Set(['p1']));
  assert.deepEqual(pruned.map(WT.tabId), ['topic:t1', 'project:p1']);
  assert.deepEqual(WT.parseStoredTabs(JSON.stringify([{ type: 'topic', key: 't1' }, { type: 'bad', key: 'x' }, { type: 'topic', key: 't1' }])), [{ type: 'topic', key: 't1' }]);
});

test('跨天日期分隔线：今天 / 昨天 / 同年月-日 / 跨年完整日期（上海时区）', () => {
  const now = Date.parse('2026-12-04T14:00:00+08:00') / 1000;
  assert.equal(dateDividerLabel(Date.parse('2026-12-04T09:10:00+08:00') / 1000, now), '今天 12-04');
  assert.equal(dateDividerLabel(Date.parse('2026-12-03T22:30:00+08:00') / 1000, now), '昨天 12-03');
  assert.equal(dateDividerLabel(Date.parse('2026-11-28T11:00:00+08:00') / 1000, now), '11-28');
  assert.equal(dateDividerLabel(Date.parse('2025-12-31T23:59:00+08:00') / 1000, now), '2025-12-31');
});

test('乐观更新与失败回滚：stop 立即标 stopping，answer 立即移走待答问题并切状态，失败时无损恢复', () => {
  const runningTopic = { key: 't1', kind: 'topic', tone: 'running', progress: { phase: '跑单测' } };
  const snap1 = { topics: [runningTopic], projects: [], questions: [] };
  const optStop = K.applyOptimistic(snap1, { kind: 'stop', topic_key: 't1', payload: {} });
  assert.ok(optStop);
  assert.equal(optStop.snap.topics[0].progress?.stopping, true);
  const rolled1 = K.undoOptimistic(optStop.snap, optStop.mark);
  assert.equal(rolled1?.topics[0], runningTopic);

  const waitTopic = { key: 't2', kind: 'topic', tone: 'waiting' };
  const q = { token: 'tk-1', topic_key: 't2', state: 'open', questions: [] };
  const snap2 = { topics: [waitTopic], projects: [], questions: [q] };
  const optAns = K.applyOptimistic(snap2, { kind: 'answer', topic_key: 't2', payload: { token: 'tk-1', answers: { a: '1' } } });
  assert.ok(optAns);
  assert.equal(optAns.snap.topics[0].tone, 'running');
  assert.equal(optAns.snap.questions.length, 0);
  const rolled2 = K.undoOptimistic(optAns.snap, optAns.mark);
  assert.equal(rolled2?.topics[0], waitTopic);
  assert.deepEqual(rolled2?.questions, [q]);
});

test('更新页 lastLine 与摘要：正常状态与 partial 不再误标红，真失败才标红', () => {
  const now = Date.parse('2026-12-04T13:00:00+08:00') / 1000;
  const base = { live: 'a', latest: 'b', available: false, bridge: true, web: { kind: 'miaoda', current: true, manual: false }, count: 2, changes: [
    { repo: 'covey', sha: '11112222', subject: '网页工作台重构', at: now },
    { repo: 'covey-internal', sha: '33334444', subject: '扩展修复', at: now },
  ], checked_at: now, checking: false, error: '', blocked: '', running: null, last: null };
  for (const st of ['done', 'ok', 'success', 'noop', 'current', 'up_to_date', 'skipped']) {
    const r = U.lastLine({ ...base, last: { state: st, message: '', at: now - 60, log: '', tail: [] } }, now);
    assert.equal(r?.bad, false, `状态 ${st} 不应标红`);
    assert.equal(r?.tone, 'ok');
  }
  const part = U.lastLine({ ...base, last: { state: 'partial', message: '网页待发布', at: now - 60, log: '', tail: [] } }, now);
  assert.equal(part?.bad, false);
  assert.equal(part?.tone, 'warn');
  const fail = U.lastLine({ ...base, last: { state: 'failed', message: '拉取失败', at: now - 60, log: '', tail: [] } }, now);
  assert.equal(fail?.bad, true);
  assert.equal(fail?.tone, 'bad');
  assert.match(U.summarizeChanges(base), /共 2 项更新.*核心 1 项 · 扩展 1 项.*网页工作台改动 1 项/u);
});

test('群聊权限（T1274 对齐）：活跃群话题省略 ops 全放行，退群后按 ops 限制并给出清晰文案', () => {
  const activeGroup = { chat: { key: 'c1', name: '推理群', left: false }, ops: undefined };
  assert.equal(G.isLeftGroup(activeGroup), false);
  assert.equal(G.topicAllows(activeGroup, 'say'), true);
  assert.equal(G.topicAllows(activeGroup, 'answer'), true);
  const leftGroup = { chat: { key: 'c1', name: '推理群', left: true }, ops: ['seen', 'dismiss', 'topic_pin', 'topic_rename'] };
  assert.equal(G.isLeftGroup(leftGroup), true);
  assert.equal(G.topicAllows(leftGroup, 'say'), false);
  assert.equal(G.topicAllows(leftGroup, 'topic_pin'), true);
  assert.match(G.readonlyWords(leftGroup), /机器人已不在该群/u);
});

test('专项默认视图偏好与侧栏拖拽排序纯函数（对话优先默认、简报可切换、自定义排序稳定）', () => {
  assert.equal(P.parseProjectDefaultView(null), 'chat');
  assert.equal(P.parseProjectDefaultView('chat'), 'chat');
  assert.equal(P.parseProjectDefaultView('brief'), 'brief');
  assert.equal(P.parseProjectDefaultView('other'), 'chat');
  const items = [{ k: 'a' }, { k: 'b' }, { k: 'c' }, { k: 'd' }];
  assert.deepEqual(P.applySavedOrder(items, (x) => x.k, ['c', 'a']).map((x) => x.k), ['c', 'a', 'b', 'd']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c', 'd'], 'd', 'b', 'before'), ['a', 'd', 'b', 'c']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c', 'd'], 'a', 'c', 'after'), ['b', 'c', 'a', 'd']);
  assert.deepEqual(P.reorderKeys(['a', 'b', 'c'], 'b', 'b', 'before'), ['a', 'b', 'c']);
  assert.deepEqual(P.parseKeyList('["p2","p1","p2","",123]'), ['p2', 'p1']);
  assert.deepEqual(P.parseTopicOrderMap('{"p1":["t2","t1"],"bad":1}'), { p1: ['t2', 't1'] });
});

test('专项页对话优先与偏好切换、侧栏 Orca 行内改名与拖拽接线', () => {
  const proj = readCv('ProjectPage.tsx');
  assert.match(proj, /useProjectDefaultView\(\)/u);
  assert.match(proj, /data-testid="project-default-view-toggle"/u);
  assert.match(proj, /data-testid="project-drawer-open"/u);
  assert.match(proj, /data-testid="project-drawer"/u);
  const st = readCv('Settings.tsx');
  assert.match(st, /data-testid="settings-project-default-view"/u);
  const side = readCv('Sidebar.tsx');
  assert.match(side, /onDoubleClick=\{canRename/u);
  assert.match(side, /data-testid="side-rename-btn"/u);
  assert.match(side, /saveProjectOrder\(reorderKeys\(/u);
  assert.match(side, /savePinOrder\(reorderKeys\(/u);
  assert.match(side, /saveTopicOrder\(/u);
  assert.match(side, /data-testid="side-pin-dropzone"/u);
});
