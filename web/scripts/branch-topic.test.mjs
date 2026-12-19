// 网页「带上下文另开话题 + 结论带回原话题」纯函数、发件校验、快照整形与词汇边界单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/branch-topic.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  BRANCH_EXCERPT_MAX,
  CONTRACT_VERSION,
} from '../shared/api.interface.ts';
import * as B from '../client/src/cv/branchContext.ts';
import * as R from '../client/src/cv/launchRepos.ts';
import { buildBringBackPayload } from '../client/src/cv/shareFormat.ts';
import { withTurnsConfig } from '../client/src/data/feedPage.ts';
import { branchedFromOf } from '../server/modules/workbench/workbench.shapes.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';

const NEW_LAUNCH = {
  models: [
    {
      key: 'claude:sonnet',
      harness: 'claude',
      harness_title: 'Claude Code',
      provider: '',
      provider_title: '自带',
      label: 'Sonnet',
      budgets: [{ value: 'high', text: '高' }],
      default_budget: 'high',
      start_budget: 'high',
      work_modes: [],
    },
  ],
  supports_project: true,
  preselect: { model: 'claude:sonnet', effort: 'high', work_mode: '' },
};

test('CONTRACT_VERSION 保持 v112 不递增，向后兼容', () => {
  assert.equal(CONTRACT_VERSION, 112);
});

test('branchContext：URL 构造、解析、摘录截断与可见性判定', () => {
  const url = B.buildBranchNewPath({ topicKey: 'a1b2c3d4e5f60000', seq: 6, projectKey: 'grp111aa' });
  assert.equal(url, '/new?from=a1b2c3d4e5f60000&seq=6&project=grp111aa');

  const parsed = B.parseBranchParams('?from=a1b2c3d4e5f60000&seq=6&project=grp111aa');
  assert.deepEqual(parsed, {
    fromTopic: 'a1b2c3d4e5f60000',
    fromSeq: 6,
    projectKey: 'grp111aa',
    excerptParam: '',
  });
  assert.equal(B.parseBranchParams('?from=abc&seq=0').fromSeq, null);
  assert.equal(B.parseBranchParams('?from=abc&seq=-3').fromSeq, null);
  assert.equal(B.parseBranchParams('?from=abc&seq=notnum').fromSeq, null);

  assert.equal(B.branchOriginLabel({ number: 123, title: '主线' }), 'T123');
  assert.equal(B.branchOriginLabel({ number: null, title: '未编号' }), '原话题');

  const longText = '测'.repeat(BRANCH_EXCERPT_MAX + 50);
  const clipped = B.clipBranchExcerpt(longText);
  assert.equal(Array.from(clipped).length, BRANCH_EXCERPT_MAX);
  assert.ok(clipped.endsWith('…'));

  const ordinary = { key: 't1', kind: 'topic' };
  assert.equal(B.canBranchFromTopic(ordinary, true), true);
  assert.equal(B.canBranchFromTopic(ordinary, false), false);
  assert.equal(B.canBranchFromTopic({ key: 'b1', kind: 'butler' }, true), false);
  assert.equal(B.canBranchFromTopic({ key: 'l1', kind: 'lead' }, true), false);
  assert.equal(B.canBranchFromTopic({ key: 'g1', kind: 'topic', chat: { key: 'c1', name: '群' } }, true), false);
  assert.equal(B.canBranchFromTopic({ key: 'o1', kind: 'topic', outside: { title: '外部', chat_type: 'p2p' } }, true), false);

  B.saveBranchDraft({ from_topic: 't1', from_seq: 3, excerpt: '关键片段', source: { key: 't1', number: 12, title: '原题' } });
  assert.equal(B.readBranchDraft('t1', 3)?.excerpt, '关键片段');
  B.clearBranchDraft('t1', 3);
  assert.equal(B.readBranchDraft('t1', 3), null);
});

test('launchPayload：带上下文另开时附加可选字段，普通新话题不污染键集合', () => {
  const plain = R.launchPayload(NEW_LAUNCH, NEW_LAUNCH.preselect, '新任务', [], false, null);
  assert.deepEqual(Object.keys(plain).sort(), ['effort', 'model', 'text', 'work_mode']);

  const branched = R.launchPayload(
    NEW_LAUNCH,
    NEW_LAUNCH.preselect,
    '单独排查缓存',
    [],
    false,
    'grp111aa',
    { from_topic: 'a1b2c3d4e5f60000', from_seq: 4, excerpt: '  这段结论需要单独核对  ' },
  );
  assert.deepEqual(branched, {
    model: 'claude:sonnet',
    effort: 'high',
    work_mode: '',
    text: '单独排查缓存',
    project_key: 'grp111aa',
    from_topic: 'a1b2c3d4e5f60000',
    from_seq: 4,
    excerpt: '这段结论需要单独核对',
  });

  // 专项关闭时，普通分组通过 allowGroupProject=true 依然可带 project_key
  const groupLaunch = R.launchPayload(
    { ...NEW_LAUNCH, supports_project: false },
    NEW_LAUNCH.preselect,
    '放进普通分组',
    [],
    false,
    'grp111aa',
    { from_topic: 'a1b2c3d4e5f60000' },
    true,
  );
  assert.equal(groupLaunch.project_key, 'grp111aa');
  assert.equal(groupLaunch.from_topic, 'a1b2c3d4e5f60000');
});

test('buildBringBackPayload：构造带回原话题正文、勾选原提问与复用历史图片', () => {
  const round = {
    key: 'r1',
    seq: 2,
    who: 'T88 支线',
    owner: [{ key: 'u1', seq: 1, role: 'owner', status: 'done', body: '核对一下超时阈值', images: [{ id: 'aabbccdd11223344', kind: 'sent' }] }],
    agent: { key: 'a1', seq: 2, role: 'agent', status: 'done', body: '建议把超时改成 30 秒。', images: [{ id: '11223344aabbccdd', kind: 'shown' }] },
  };
  const withoutOwner = buildBringBackPayload([round], '主线按这个结论往下走', 'T88 超时排查', false);
  assert.ok(withoutOwner.text.includes('主线按这个结论往下走'));
  assert.ok(withoutOwner.text.includes('【带回自支线话题：T88 超时排查】'));
  assert.ok(withoutOwner.text.includes('建议把超时改成 30 秒。'));
  assert.ok(!withoutOwner.text.includes('核对一下超时阈值'));
  assert.deepEqual(withoutOwner.reuseImages, ['11223344aabbccdd']);

  const withOwner = buildBringBackPayload([round], '', 'T88 超时排查', true);
  assert.ok(withOwner.text.includes('用户：核对一下超时阈值'));
  assert.deepEqual(withOwner.reuseImages, ['aabbccdd11223344', '11223344aabbccdd']);
});

test('branchedFromOf 与 withTurnsConfig：合法透出、非法丢弃、轻快照补齐', () => {
  assert.deepEqual(
    branchedFromOf({ key: 'a1b2c3d4e5f60000', number: 42, title: '  原话题标题  ', extra: 'ignore' }),
    { key: 'a1b2c3d4e5f60000', number: 42, title: '原话题标题' },
  );
  assert.deepEqual(
    branchedFromOf({ key: 'a1b2c3d4e5f60000', number: 0, title: '' }),
    { key: 'a1b2c3d4e5f60000', number: null, title: '' },
  );
  assert.equal(branchedFromOf({ key: '../bad', number: 1, title: 'x' }), undefined);
  assert.equal(branchedFromOf(null), undefined);

  const hydrated = withTurnsConfig(
    { config: undefined },
    { branched_from: { key: 'a1b2c3d4e5f60000', number: 42, title: '原话题' } },
  );
  assert.deepEqual(hydrated?.branched_from, { key: 'a1b2c3d4e5f60000', number: 42, title: '原话题' });
});

test('checkOutbox(launch)：放行合法支线字段并拦截异常形状', () => {
  const base = { text: '另开排查', model: 'claude:sonnet', effort: 'high', work_mode: '' };
  const ok = { ...base, from_topic: '  a1b2c3d4e5f60000  ', from_seq: 3, excerpt: '  关键片段  ' };
  checkOutbox('launch', ok, { op_id: 'o1', kind: 'launch', payload: ok });
  assert.equal(ok.from_topic, 'a1b2c3d4e5f60000');
  assert.equal(ok.excerpt, '关键片段');

  const emptyExcerpt = { ...base, from_topic: 'a1b2c3d4e5f60000', excerpt: '   ' };
  checkOutbox('launch', emptyExcerpt, { op_id: 'o2', kind: 'launch', payload: emptyExcerpt });
  assert.equal('excerpt' in emptyExcerpt, false);

  assert.throws(
    () => checkOutbox('launch', { ...base, from_seq: 2 }, { op_id: 'b1', kind: 'launch', payload: {} }),
    /from_topic/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, excerpt: '孤立摘录' }, { op_id: 'b2', kind: 'launch', payload: {} }),
    /from_topic/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, from_topic: '../bad' }, { op_id: 'b3', kind: 'launch', payload: {} }),
    /from_topic/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, from_topic: 'a1b2c3d4e5f60000', from_seq: 0 }, { op_id: 'b4', kind: 'launch', payload: {} }),
    /正整数/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, from_topic: 'a1b2c3d4e5f60000', excerpt: 'x'.repeat(BRANCH_EXCERPT_MAX + 1) }, { op_id: 'b5', kind: 'launch', payload: {} }),
    /最多 4000 字/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, from_topic: 'a1b2c3d4e5f60000', excerpt: 'a\0b' }, { op_id: 'b6', kind: 'launch', payload: {} }),
    /纯文字/u,
  );
});

test('界面文案守卫：不引入 fork/sidecar/分支树/轻分组 等底层或禁用词', () => {
  const files = [
    '../client/src/cv/AnswerFoot.tsx',
    '../client/src/cv/TopicHeadMore.tsx',
    '../client/src/cv/TopicPage.tsx',
    '../client/src/cv/NewTopic.tsx',
    '../client/src/cv/ForwardLeadModal.tsx',
    '../client/src/cv/branchContext.ts',
  ];
  for (const rel of files) {
    const src = readFileSync(new URL(rel, import.meta.url), 'utf8');
    assert.doesNotMatch(src, /分支树|轻分组|\bsidecar\b|\bfork\b/iu, `${rel} 不得引入底层或禁用词`);
  }
});
