// 数据约定 v66（covey docs/web.md「数据约定 v66」）：负责人资料、网页新建专项、讨论组。发件 project_create、lead_profile_set、
// discuss_* 的形状校验，设置条目 discussions、discussion:<id> 认不认，和 Covey 推来的形状怎么理。跑：npm run test:discussions
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as D from '../server/modules/workbench/workbench.discussions.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { CONTRACT_VERSION, DISCUSSION_KEY_RE, OUTBOX_KINDS, SETTINGS_KEYS, isOutboxKind, isSettingsKey } from '../shared/api.interface.ts';

const ID = '0123456789abcdef';
const P1 = 'abc123def456';
const P2 = 'fed654cba321';
const err = (shape) => ('error' in shape ? shape.error : '');

test('v66 的操作和设置条目网页认得；操作名都不超过发件箱 kind 列的 16 个字符', () => {
  assert.equal(CONTRACT_VERSION, 66);
  for (const k of ['project_create', 'lead_profile_set', 'discuss_create', 'discuss_update', 'discuss_remove', 'discuss_say', 'discuss_reassign', 'discuss_stop']) {
    assert.ok(isOutboxKind(k), k);
  }
  for (const k of OUTBOX_KINDS) assert.ok(k.length <= 16, k);
  assert.ok(SETTINGS_KEYS.includes('discussions'));
  assert.ok(isSettingsKey('discussions'));
  assert.ok(isSettingsKey(`discussion:${ID}`));
  for (const bad of ['discussion:', 'discussion:XYZ', `discussion:${ID}0`, `discussions:${ID}`]) {
    assert.equal(isSettingsKey(bad), false, bad);
    assert.equal(DISCUSSION_KEY_RE.test(bad), false, bad);
  }
});

test('project_create：名字必填，目标和负责人资料可选，资料按 Covey 的上限核；不带话题和专项', () => {
  const ok = D.projectCreateShape({ name: '  网关  稳定 ', goal: ' 把网关做稳 ', profile: { name: '小网', standing: true, avatar: 'G-3' } }, '', '');
  assert.deepEqual(ok, { payload: { name: '网关 稳定', goal: '把网关做稳', profile: { name: '小网', standing: true, avatar: 'G-3' } } });
  assert.deepEqual(D.projectCreateShape({ name: '只有名字' }, '', ''), { payload: { name: '只有名字' } });
  assert.match(err(D.projectCreateShape({ name: ' ' }, '', '')), /要有名字/u);
  assert.match(err(D.projectCreateShape({ name: 'x'.repeat(41) }, '', '')), /最多 40/u);
  assert.match(err(D.projectCreateShape({ name: 'a' }, 't'.repeat(32), '')), /不带/u);
  assert.match(err(D.projectCreateShape({ name: 'a', color: 'red' }, '', '')), /不认识 color/u);
  assert.match(err(D.projectCreateShape({ name: 'a', profile: { name: '「坏」' } }, '', '')), /「」/u);
  assert.match(err(D.projectCreateShape({ name: 'a', profile: { scope: 's'.repeat(201) } }, '', '')), /最多 200/u);
  assert.match(err(D.projectCreateShape({ name: 'a', profile: { standing: 'yes' } }, '', '')), /true 或 false/u);
  assert.match(err(D.projectCreateShape({ name: 'a', profile: { avatar: '🙂' } }, '', '')), /头像/u);
  assert.match(err(D.projectCreateShape({ name: 'a', profile: { mood: 'x' } }, '', '')), /没有 mood/u);
});

test('lead_profile_set：要 project_key、不带 topic_key，至少改一项；空串是恢复默认', () => {
  assert.deepEqual(D.leadProfileSetShape({ profile: { name: '' } }, '', P1), { payload: { profile: { name: '' } } });
  assert.match(err(D.leadProfileSetShape({ profile: {} }, '', P1)), /没有要改/u);
  assert.match(err(D.leadProfileSetShape({ profile: { name: 'a' } }, '', '')), /要 project_key/u);
  assert.match(err(D.leadProfileSetShape({ profile: { name: 'a' } }, 't'.repeat(32), P1)), /不带 topic_key/u);
});

test('discuss_create、discuss_update、discuss_remove：成员是专项 id 或 butler、不重复、最多 8 位，牵头人要是成员', () => {
  assert.deepEqual(D.discussionShape('discuss_create', { title: ' 周会 ', members: [P1, 'butler'], host: 'butler' }, '', ''),
    { payload: { title: '周会', members: [P1, 'butler'], host: 'butler' } });
  assert.match(err(D.discussionShape('discuss_create', { members: [] }, '', '')), /1–8/u);
  assert.match(err(D.discussionShape('discuss_create', { members: [P1, P1] }, '', '')), /重复/u);
  assert.match(err(D.discussionShape('discuss_create', { members: ['../x'] }, '', '')), /专项 id 或 butler/u);
  assert.match(err(D.discussionShape('discuss_create', { members: [P1], host: P2 }, '', '')), /牵头人/u);
  assert.match(err(D.discussionShape('discuss_create', { members: Array.from({ length: 9 }, (_, i) => `p${i}aaaaa`) }, '', '')), /1–8/u);
  assert.deepEqual(D.discussionShape('discuss_update', { discussion: ID, members: [P2, P1], host: P2, state: 'stopped' }, '', ''),
    { payload: { discussion: ID, members: [P2, P1], host: P2, state: 'stopped' } });
  assert.match(err(D.discussionShape('discuss_update', { discussion: ID }, '', '')), /没有要改/u);
  assert.match(err(D.discussionShape('discuss_update', { discussion: ID, state: 'paused' }, '', '')), /active 或 stopped/u);
  assert.match(err(D.discussionShape('discuss_update', { discussion: 'nope', title: 'x' }, '', '')), /讨论组 id/u);
  assert.deepEqual(D.discussionShape('discuss_remove', { discussion: ID }, '', ''), { payload: { discussion: ID } });
  assert.match(err(D.discussionShape('discuss_remove', { discussion: ID, hard: true }, '', '')), /只带 discussion/u);
  assert.match(err(D.discussionShape('discuss_remove', { discussion: ID }, '', P1)), /不带/u);
});

test('discuss_say：不 @ 也能发（交给认领），@ 按点的顺序，引用要 message_id，附件同 say；空话不收', () => {
  assert.deepEqual(D.discussionShape('discuss_say', { discussion: ID, text: '谁来看看' }, '', ''), { payload: { discussion: ID, text: '谁来看看' } });
  assert.deepEqual(D.discussionShape('discuss_say', { discussion: ID, text: '你俩', mentions: [P2, P1], quote: { message_id: 'web-12' } }, '', ''),
    { payload: { discussion: ID, text: '你俩', mentions: [P2, P1], quote: { message_id: 'web-12' } } });
  assert.deepEqual(D.discussionShape('discuss_say', { discussion: ID, text: 'x', mentions: [] }, '', ''), { payload: { discussion: ID, text: 'x' } });
  assert.match(err(D.discussionShape('discuss_say', { discussion: ID, text: '  ' }, '', '')), /不能为空/u);
  assert.match(err(D.discussionShape('discuss_say', { discussion: ID, text: 'x', quote: {} }, '', '')), /message_id/u);
  assert.match(err(D.discussionShape('discuss_say', { discussion: ID, text: 'x', mentions: [P1, P1] }, '', '')), /mentions 里有重复/u);
  assert.match(err(D.discussionShape('discuss_say', { discussion: ID, text: 'x'.repeat(20001) }, '', '')), /太长/u);
  const files = [{ id: 'f'.repeat(32), name: 'a.txt', size: 3 }];
  assert.deepEqual(D.discussionShape('discuss_say', { discussion: ID, text: '', files }, '', '', files), { payload: { discussion: ID, text: '', files } });
});

test('discuss_reassign、discuss_stop：改派要成员和消息；停止带讨论组 id，或只带 room 停大厅的接力', () => {
  assert.deepEqual(D.discussionShape('discuss_reassign', { discussion: ID, message_id: 'web-1', member: 'butler' }, '', ''),
    { payload: { discussion: ID, message_id: 'web-1', member: 'butler' } });
  assert.match(err(D.discussionShape('discuss_reassign', { discussion: ID, message_id: 'web-1' }, '', '')), /一位成员/u);
  assert.deepEqual(D.discussionShape('discuss_stop', { room: true }, '', ''), { payload: { room: true } });
  assert.match(err(D.discussionShape('discuss_stop', { room: true, discussion: ID }, '', '')), /只带 room/u);
  assert.deepEqual(D.discussionShape('discuss_stop', { discussion: ID }, '', ''), { payload: { discussion: ID } });
  assert.match(err(D.discussionShape('discuss_stop', {}, '', '')), /讨论组 id/u);
});

test('checkOutbox：v66 的操作走这里的校验，存进发件箱的是理过的 payload；形状不对抛 400', () => {
  const payload = { name: '  网关 ', profile: { scope: ' 网关  与部署 ' } };
  checkOutbox('project_create', payload, { kind: 'project_create', op_id: 'o1', payload });
  assert.deepEqual(payload, { name: '网关', profile: { scope: '网关 与部署' } });
  const say = { discussion: ID, text: 'hi', mentions: [P1] };
  checkOutbox('discuss_say', say, { kind: 'discuss_say', op_id: 'o2', payload: say });
  assert.deepEqual(say, { discussion: ID, text: 'hi', mentions: [P1] });
  assert.throws(() => checkOutbox('discuss_say', { discussion: ID, text: 'x', files: 'nope' }, { kind: 'discuss_say', op_id: 'o3' }), /files/u);
  assert.throws(() => checkOutbox('lead_profile_set', { profile: { name: 'a' } }, { kind: 'lead_profile_set', op_id: 'o4' }), /project_key/u);
  const set = { profile: { standing: false } };
  checkOutbox('lead_profile_set', set, { kind: 'lead_profile_set', op_id: 'o5', project_key: P1, payload: set });
  assert.deepEqual(set, { profile: { standing: false } });
});

test('推来的设置条目：形状对才认，不对当没推过', () => {
  const list = { on: true, baton: false, candidates: [], items: [], room: { chains: [], round: null }, limits: { members: 8, title: 60, baton: 4 } };
  assert.deepEqual(D.discussionsOf(list), list);
  assert.equal(D.discussionsOf({ ...list, items: null }), undefined);
  assert.equal(D.discussionsOf('x'), undefined);
  const view = { discussion: { id: ID, title: '周会' }, timeline: [], omitted: 0, chains: [], round: {} };
  assert.deepEqual(D.discussionOf(view), view);
  assert.equal(D.discussionOf({ ...view, discussion: { id: 'bad' } }), undefined);
  assert.equal(D.discussionOf({ ...view, timeline: {} }), undefined);
});

test('快照里专项条目的 lead_profile：五项按类型读、文字按上限截，不是对象就不带', () => {
  assert.equal(D.leadProfileOf(undefined), undefined);
  assert.equal(D.leadProfileOf('x'), undefined);
  assert.deepEqual(D.leadProfileOf({ name: ' 小林 ', avatar: 'G-3', scope: '前端', persona: 'p', standing: true }),
    { name: '小林', avatar: 'G-3', persona: 'p', scope: '前端', standing: true });
  assert.deepEqual(D.leadProfileOf({ name: 'n'.repeat(30), avatar: '坏 头像', standing: 'yes' }),
    { name: 'n'.repeat(20), avatar: '', persona: '', scope: '', standing: false });
});
