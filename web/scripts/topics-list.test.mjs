// 手机的「话题」页（T1022，client/src/cv/topicsList.ts）：底部标签「话题」打开的一整页，列全部话题（专项里的也在），
// 先是要你处理、在做两组（和侧栏、看板同一口径），再是其余按最近；筛选和搜索。跑：npm run test:topics
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FILTERS, matches, recentSub, topicsView } from '../client/src/cv/topicsList.ts';

const topic = (key, n, tone, extra = {}) => ({ key, kind: 'topic', number: n, title: `话题${n}`, tone, state: tone, unseen: false, latest: '', updated_at: 1000 + n, project_key: null, ...extra });
const projects = [{ key: 'p1', title: '账单专项', avatar: 'fox', status_reason: '', updated_at: 900 }];
const waiting = topic('k7', 7, 'waiting', { title: '给 demo-app 加登录页' });
const stopped = topic('k5', 5, 'stopped', { latest_failure: { title: '额度用完了；换个模型' } });
const running = topic('k8', 8, 'running', { progress: { phase: '跑全量测试' } });
const inProject = topic('k9', 9, 'done', { project_key: 'p1', latest: '**结论**：邮件模板做完了', updated_at: 2000 });
const result = topic('k3', 3, 'result', { unseen: true, latest: '压测报告写好了', updated_at: 1500 });
const old = topic('k2', 2, 'done', { updated_at: 10 });
const butler = { key: 'b0', kind: 'butler', number: null, title: '管家', tone: 'idle', state: 'idle', unseen: false, updated_at: 990 };
const snap = { projects, questions: [{ topic_key: 'k7', state: 'open', asked_at: 800, questions: [{ question: '登录后跳到哪？' }] }], topics: [waiting, stopped, running, inProject, result, old, butler] };
const a = { waiting: [waiting], stopped: [stopped], stuck: [], projects: [], proposals: [] };
const toneOf = (t) => t.tone;
const wordOf = (t) => ({ done: '做完', result: '有结果', running: '在做', waiting: '等你', stopped: '停住了' })[t.tone] ?? '';
const view = (filter = 'all', q = '') => topicsView(snap, a, [running], filter, q, toneOf, wordOf);

test('全部：要你处理 → 在做 → 其余话题（按最近），每个普通话题只出现一次，专项里的也在', () => {
  const v = view();
  assert.deepEqual(v.sections.map((s) => s.key), ['act', 'running', 'recent']);
  assert.deepEqual(v.sections[0].rows.map((r) => r.key), ['k7', 'k5']);
  assert.deepEqual(v.sections[1].rows.map((r) => r.key), ['k8']);
  assert.deepEqual(v.sections[2].rows.map((r) => r.key), ['k9', 'k3', 'k2'], '按最近活动排；管家不在其余话题里');
  const all = v.sections.flatMap((s) => s.rows.map((r) => r.key));
  assert.equal(new Set(all).size, all.length);
  assert.equal(v.sections[2].label, '其余话题');
});

test('数：全部是普通话题的个数，要你处理和看板同一口径，有结果是做完还没看的', () => {
  assert.deepEqual(view().counts, { all: 6, act: 2, running: 1, result: 1 });
});

test('第二行：要你处理写要你定什么、停在哪；其余话题写状态词 · 专项 · 最新一句（去掉 Markdown 记号）', () => {
  const by = Object.fromEntries(view().sections.flatMap((s) => s.rows).map((r) => [r.key, r]));
  assert.equal(by.k7.sub, '要你定：登录后跳到哪？');
  assert.equal(by.k5.sub, '停住了：额度用完了');
  assert.equal(by.k8.sub, '跑全量测试');
  assert.equal(by.k9.sub, '做完 · 账单专项 · 结论：邮件模板做完了');
  assert.equal(by.k3.sub, '有结果 · 压测报告写好了');
  assert.equal(by.k3.unseen, true);
  assert.equal(by.k8.at, undefined, '在做的右边不写时间');
  assert.equal(by.k9.to, '/topics/k9');
});

test('筛选：要你处理、在做、有结果各只出一组；空了也出组（页面写一句没有）', () => {
  assert.deepEqual(view('act').sections.map((s) => [s.key, s.rows.length]), [['act', 2]]);
  assert.deepEqual(view('running').sections.map((s) => [s.key, s.rows.length]), [['running', 1]]);
  assert.deepEqual(view('result').sections.map((s) => s.rows.map((r) => r.key)), [['k3']]);
  const none = topicsView(snap, { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, [], 'act', '', toneOf, wordOf);
  assert.deepEqual(none.sections.map((s) => [s.key, s.rows.length]), [['act', 0]]);
  assert.deepEqual(FILTERS.map((f) => f.label), ['全部', '要你处理', '在做', '有结果']);
});

test('没有要你处理和在做时，只有一组「全部话题」', () => {
  const v = topicsView({ ...snap, topics: [old, inProject] }, { waiting: [], stopped: [], stuck: [], projects: [], proposals: [] }, [], 'all', '', toneOf, wordOf);
  assert.deepEqual(v.sections.map((s) => [s.key, s.label]), [['recent', '全部话题']]);
});

test('搜索：标题里的字或 T 号（t9、T9、9 都算），只出一组「找到的话题」，不看筛选', () => {
  assert.deepEqual(view('running', '登录').sections.map((s) => [s.key, s.rows.map((r) => r.key)]), [['found', ['k7']]]);
  assert.deepEqual(view('all', 'T9').sections[0].rows.map((r) => r.key), ['k9']);
  assert.ok(matches(inProject, 't9') && matches(inProject, '9') && matches(inProject, '话题'));
  assert.ok(!matches(inProject, 'T19'));
  assert.equal(view('all', '   ').sections.length, 3, '只有空格不算搜索');
});

test('recentSub：没有专项、没有最新一句时只写状态词', () => {
  assert.equal(recentSub(old, projects, '做完'), '做完');
});
