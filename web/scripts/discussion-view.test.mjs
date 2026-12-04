// 讨论组在网页上怎么画、怎么发（client/src/cv/discussionView.ts，数据约定 v66）：入口开关、状态词、认领标签和改派、接力进度、
// @ 成员的顺序和上限、几个操作的 payload；顶部工作标签认讨论组；发件回执后补取讨论组。跑：npm run test:discussion-view
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as V from '../client/src/cv/discussionView.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as K from '../client/src/cv/opTrack.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

const ID = '0123456789abcdef';
const A = { key: 'proja1', kind: 'lead', name: '小林', avatar: 'G-3', scope: '网页前端', standing: true, project: '网页工作台' };
const Bm = { key: 'projb2', kind: 'lead', name: '网关 负责人', avatar: 'sea-crab', scope: '', standing: false, project: '网关' };
const H = { key: 'butler', kind: 'butler', name: '管家', avatar: 'butler', scope: '', standing: false, project: '' };
const round = (extra = {}) => ({ number: 1, root: 'm1', state: 'open', hops: 0, total: 0, speaks: [], reason: '', at: 1, limits: { hops: 3, per_member: 2, per_round: 6 }, ...extra });
const leg = (member, state, hop = false) => ({ member, state, hop, queued_at: 1, ended_at: state === 'queued' ? 0 : 2, reason: '' });
const chain = (state, legs, order = ['proja1', 'projb2', 'butler']) => ({ id: 'c1', root: 'm1', message_id: 'm1', state, reason: '', order, legs, at: 1 });
const summary = (extra = {}) => ({
  id: ID, title: '发版前对齐', state: 'active', host: 'proja1', members: [A, Bm, H], created_at: 10, updated_at: 20,
  last: null, baton: null, round: round(), ...extra,
});
const claim = (extra = {}) => ({ message_id: 'm1', members: ['proja1'], by: 'rule', rule: 'only_one', reason: '只有一位对口', confidence: null, code: '', at: 1, previous: [], ...extra });
const name = V.namer([A, Bm, H]);

test('入口：讨论组开着、Covey 也认 discuss_create 才画；关着时界面和原来一样', () => {
  const sw = (on) => ({ on, baton: false, lead_mentions: false, claim_model: { env: 'COVEY_CLAIM_MODEL', set: '', models: {}, editable: false } });
  assert.equal(V.discussionsOn(sw(true), ['say', 'discuss_create']), true);
  assert.equal(V.discussionsOn(sw(false), ['say', 'discuss_create']), false);
  assert.equal(V.discussionsOn(sw(true), ['say']), false);
  assert.equal(V.discussionsOn(undefined, undefined), false);
  assert.equal(V.discussionTo(ID), `/discussions/${ID}`);
  assert.equal(V.isDiscussionId(ID), true);
  assert.equal(V.isDiscussionId('XYZ'), false);
});

test('状态：已暂停 ＞ 接力中 ＞ 到上限等你回 ＞ 开着', () => {
  assert.deepEqual(V.stateOf(summary()), { tone: 'idle', word: '开着' });
  assert.deepEqual(V.stateOf(summary({ baton: chain('running', [leg('proja1', 'queued')]) })), { tone: 'running', word: '接力中' });
  assert.deepEqual(V.stateOf(summary({ round: round({ state: 'paused', reason: 'hops' }) })), { tone: 'waiting', word: '到上限，等你回' });
  assert.deepEqual(V.stateOf(summary({ state: 'stopped', baton: chain('running', []) })), { tone: 'cancelled', word: '已暂停' });
  assert.equal(V.previewOf(summary()), '小林、网关 负责人、管家');
  assert.equal(V.previewOf(summary({ last: { name: '小林', speaker: 'member', text: '好的\n我来看', at: 3 } })), '小林：好的 我来看');
});

test('认领标签：四层各自的说法，认领路由带把握，谁都不用回写明；改派前的决定一条一行', () => {
  assert.deepEqual(V.claimTag(claim(), name), { by: 'rule', layer: '规则', to: '小林', sure: '', reason: '只有一位对口', before: 0 });
  const routed = V.claimTag(claim({ by: 'router', confidence: 0.823, members: ['projb2'] }), name);
  assert.deepEqual([routed.layer, routed.sure, routed.to], ['认领路由', '把握 82%', '网关 负责人']);
  const fallback = V.claimTag(claim({ by: 'fallback', confidence: 0.4, code: 'low_confidence', reason: '路由拿不准，交给牵头人' }), name);
  assert.deepEqual([fallback.layer, fallback.sure], ['牵头人兜底', '']);
  assert.equal(V.claimTag(claim({ by: 'router', members: [], confidence: 0.9 }), name).to, '谁都不用回');
  const moved = claim({
    by: 'reassigned', members: ['projb2'], reason: '用户改派',
    previous: [{ members: ['proja1'], by: 'router', reason: '对口前端', confidence: 0.55, at: 1 }],
  });
  const tag = V.claimTag(moved, name);
  assert.deepEqual([tag.layer, tag.before], ['已改派', 1]);
  assert.equal(V.claimTag({ ...moved, reason: 'owner 改派' }, name).reason, '你改派的');
  assert.deepEqual(V.previousLines(moved, name), ['认领路由 · 小林 · 把握 55% · 对口前端']);
  // 多位按顺序
  assert.equal(V.claimTag(claim({ members: ['projb2', 'proja1'] }), name).to, '网关 负责人 → 小林');
  // 改派候选：只有一位在接时不列它自己
  assert.deepEqual(V.reassignChoices(claim(), [A, Bm, H]).map((m) => m.key), ['projb2', 'butler']);
  assert.deepEqual(V.reassignChoices(claim({ members: ['proja1', 'projb2'] }), [A, Bm, H]).length, 3);
  // 移出了的成员照样有名字
  assert.equal(name('gone99'), 'gone99');
});

test('接力进度：几位里接完了几位、现在谁在回、后面排着谁；在走的那条；大厅在走的', () => {
  const c = chain('running', [leg('proja1', 'ended'), leg('projb2', 'queued', true)]);
  assert.deepEqual(V.chainProgress(c), { done: 1, total: 3, now: 'projb2', next: ['butler'] });
  const done = chain('done', [leg('proja1', 'ended'), leg('projb2', 'failed', true), leg('butler', 'ended', true)]);
  assert.deepEqual(V.chainProgress(done), { done: 3, total: 3, now: '', next: [] });
  assert.equal(V.chainLive(c), true);
  assert.equal(V.chainLive(done), false);
  assert.equal(V.chainLive(chain('waiting', [])), true);
  assert.equal(V.chainLive(null), false);
  assert.equal(V.liveChain({ chains: [done, c] }), c);
  assert.equal(V.liveChain({ chains: [done] }), null);
  assert.deepEqual(V.roomLive([done, c, chain('stopped', [])]), [c]);
  assert.deepEqual(V.roomLive(undefined), []);
});

test('轮次到上限：三种原因照 Covey 的说法写，开着时是空串；接力提示', () => {
  assert.equal(V.roundWords({ round: round() }, name), '');
  assert.match(V.roundWords({ round: round({ state: 'paused', reason: 'hops', hops: 3 }) }, name), /接了 3 次.*你回一句就接着来/u);
  assert.match(V.roundWords({ round: round({ state: 'paused', reason: 'member_limit', speaks: [{ member: 'proja1', times: 2 }, { member: 'projb2', times: 1 }] }) }, name), /^小林 这一轮已经说了 2 次/u);
  assert.match(V.roundWords({ round: round({ state: 'paused', reason: 'round_limit', total: 6 }) }, name), /说了 6 次/u);
  assert.equal(V.legWords(undefined), '');
  assert.equal(V.legWords({ chain: 'c1', index: 0, hop: false, state: 'ended' }), '接力第 1 位');
  assert.equal(V.legWords({ chain: 'c1', index: 1, hop: true, state: 'expired' }), '接力第 2 位 · 转交 · 超时');
  // 只有一位接的不写；不知道几位（接力太旧不在 chains 里）照写
  assert.equal(V.legWords({ chain: 'c1', index: 0, hop: false, state: 'ended' }, 1), '');
  assert.equal(V.legWords({ chain: 'c1', index: 0, hop: false, state: 'ended' }, 2), '接力第 1 位');
  assert.deepEqual([...V.chainSizes([chain('done', [leg('proja1', 'ended')], ['proja1'])])], [['c1', 1]]);
});

test('@ 成员：只认本组成员、按点的顺序、去重；超过 4 位拦下；不 @ 不带 mentions', () => {
  assert.deepEqual(V.memberPicks(['projb2', 'x', 'proja1', 'projb2'], [A, Bm, H]), ['projb2', 'proja1']);
  assert.equal(V.mentionBlocked(['a', 'b', 'c', 'd']), '');
  assert.match(V.mentionBlocked(['a', 'b', 'c', 'd', 'e']), /最多点 4 位.*点了 5 位/u);
  assert.equal(V.MENTION_MAX, 4);
  assert.deepEqual(V.searchMembers([A, Bm, H], '前端').map((m) => m.key), ['proja1']);
  assert.deepEqual(V.searchMembers([A, Bm, H], '', ['proja1']).map((m) => m.key), ['projb2', 'butler']);
  assert.deepEqual(V.sayPayload(ID, '  看下这个 ', [], null), { discussion: ID, text: '看下这个' });
  assert.deepEqual(V.sayPayload(ID, '看下', ['projb2', 'proja1'], 'om_1', [{ id: 'u1', name: 'a.png', mime: 'image/png', size: 3 }]), {
    discussion: ID, text: '看下', mentions: ['projb2', 'proja1'], quote: { message_id: 'om_1' }, files: [{ id: 'u1', name: 'a.png', mime: 'image/png', size: 3 }],
  });
  assert.equal(V.quoteWords({ name: '小林', text: '一'.repeat(61) }), `小林：${'一'.repeat(60)}…`);
});

test('建组和管理：成员 1 到 8 位、牵头人默认第一位负责人、取消牵头人时退回；只发改了的几项', () => {
  const pool = [H, A, Bm];
  let f = { title: '', members: [], host: '' };
  assert.equal(V.groupError(f), '至少选一位成员');
  f = V.toggleMember(f, 'butler', pool);
  assert.equal(f.host, 'butler');
  f = V.toggleMember(f, 'proja1', pool);
  // 牵头人已经定了（管家）就不换
  assert.equal(f.host, 'butler');
  f = V.toggleMember(f, 'butler', pool);
  assert.deepEqual(f, { title: '', members: ['proja1'], host: 'proja1' });
  assert.equal(V.defaultHost(['butler', 'projb2'], pool), 'projb2');
  assert.equal(V.groupError({ title: 'x'.repeat(61), members: ['proja1'], host: 'proja1' }), '组名最多 60 个字');
  assert.equal(V.groupError({ title: '', members: 'abcdefghi'.split(''), host: 'a' }), '成员最多 8 位');
  assert.equal(V.groupError({ title: '', members: ['proja1'], host: 'projb2' }), '牵头人要在成员里');
  assert.equal(V.titleOf({ title: '', members: ['proja1', 'projb2'], host: '' }, name), '小林、网关 负责人');
  const d = summary();
  assert.equal(V.updatePayload(d, { title: '发版前对齐', members: ['proja1', 'projb2', 'butler'], host: 'proja1' }), null);
  assert.deepEqual(V.updatePayload(d, { title: '发版对齐', members: ['proja1', 'butler'], host: 'butler' }), {
    discussion: ID, title: '发版对齐', members: ['proja1', 'butler'], host: 'butler',
  });
  // 刚建好的：建之前没有、名字对得上的最新一个
  const old = summary({ id: 'aaaaaaaaaaaaaaaa', title: '发版前对齐', created_at: 1 });
  const fresh = summary({ id: 'bbbbbbbbbbbbbbbb', title: '发版前对齐', created_at: 5 });
  assert.equal(V.createdOne([old, fresh], new Set(['aaaaaaaaaaaaaaaa']), '发版前对齐'), fresh);
  assert.equal(V.createdOne([old], new Set(['aaaaaaaaaaaaaaaa']), ''), null);
});

test('成员的专项有题等你：只数开着的题，管家不算', () => {
  const snap = {
    topics: [{ key: 't1', project_key: 'proja1' }, { key: 't2', project_key: 'proja1' }, { key: 't3', project_key: null }],
    questions: [{ topic_key: 't1', state: 'open' }, { topic_key: 't2', state: 'open' }, { topic_key: 't2', state: 'answered' }, { topic_key: 't3', state: 'open' }],
  };
  assert.deepEqual(V.memberAsks([A, Bm, H], snap).map((a) => [a.project, a.n]), [['proja1', 2]]);
  assert.deepEqual(V.memberAsks([A], undefined), []);
});

test('工作标签认讨论组：解析、路径、存取，列表取到了才清', () => {
  assert.deepEqual(WT.parseWorkRoute(`/discussions/${ID}`), { type: 'discussion', key: ID });
  assert.equal(WT.parseWorkRoute('/discussions/nothex'), null);
  assert.equal(WT.tabPath({ type: 'discussion', key: ID }), `/discussions/${ID}`);
  assert.deepEqual(WT.parseStoredTabs(JSON.stringify([{ type: 'discussion', key: ID }, { type: 'bogus', key: 'x' }])), [{ type: 'discussion', key: ID }]);
  const tabs = [{ type: 'topic', key: 't1' }, { type: 'discussion', key: ID }];
  assert.deepEqual(WT.pruneTabs(tabs, new Set(['t1']), new Set(), null), tabs);
  assert.deepEqual(WT.pruneTabs(tabs, new Set(['t1']), new Set(), new Set()), [{ type: 'topic', key: 't1' }]);
  assert.deepEqual(WT.pruneTabs(tabs, new Set(['t1']), new Set(), new Set([ID])), tabs);
  const r = WT.removeTab(tabs, { type: 'discussion', key: ID }, `/discussions/${ID}`);
  assert.deepEqual(r, { tabs: [{ type: 'topic', key: 't1' }], nextPath: '/topics/t1' });
});

test('发件回执后补取：discuss_* 取讨论组（大厅停接力连同大厅），建专项、改资料取快照和讨论组；回执随带的讨论组条目也认', () => {
  assert.deepEqual(K.pullPlan({ kind: 'discuss_say', payload: {} }), { all: [{ t: 'discussions' }], follow: [{ t: 'discussions' }] });
  assert.deepEqual(K.pullPlan({ kind: 'discuss_stop', payload: { room: true } }).all, [{ t: 'room' }, { t: 'discussions' }]);
  assert.deepEqual(K.pullPlan({ kind: 'project_create', payload: {} }).all, [{ t: 'snapshot' }, { t: 'discussions' }]);
  assert.deepEqual(K.pullPlan({ kind: 'lead_profile_set', project_key: 'p1', payload: {} }).all, [{ t: 'snapshot' }, { t: 'discussions' }]);
  assert.deepEqual(K.patchedPulls([{ type: 'settings', key: 'discussions' }, { type: 'settings', key: `discussion:${ID}` }]), [{ t: 'discussions' }]);
});

test('页面接线：讨论组页挂在 /discussions/:id，侧栏讨论组一节与群聊分开，大厅有停止接力，设置页只读开关', () => {
  const app = readFileSync(join(CV, '..', 'app.tsx'), 'utf8');
  assert.match(app, /path="discussions\/:id"/u);
  const side = readCv('Sidebar.tsx');
  assert.match(side, /id="side-discussions"/u);
  assert.ok(side.indexOf('<DiscussionSection') < side.indexOf('id="side-groups" title='), '讨论组一节在群聊上面');
  assert.match(side, /groupsOn \? <DiscussionSection/u);
  assert.match(side, /canNewLead \? <SideNewLead \/>/u);
  const page = readCv('DiscussionPage.tsx');
  for (const k of ["'discuss_say'", 'BatonBar', 'ClaimChip', 'AskHint', 'omitted']) assert.ok(page.includes(k), k);
  const bits = readCv('DiscussionBits.tsx');
  for (const k of ["'discuss_reassign'", "'discuss_stop'", "'discuss_create'", "'discuss_update'", "'discuss_remove'", '确认删除']) assert.ok(bits.includes(k), k);
  assert.match(readCv('ButlerPage.tsx'), /stop=\{canDo\(s\?\.ops, 'discuss_stop'\) \? \{ room: true \} : null\}/u);
  const settings = readCv('Settings.tsx');
  assert.match(settings, /DiscussionSwitchesCard/u);
  assert.match(settings, /重启服务生效/u);
});
