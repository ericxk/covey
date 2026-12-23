// 网页「带上下文另开话题 + 结论带回原话题」纯函数、发件校验、快照整形与词汇边界单测。
// 跑：node --import ./scripts/alias.mjs --test scripts/branch-topic.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  BRANCH_DISCARD_REASON_MAX,
  BRANCH_EXCERPT_MAX,
  BRANCH_MERGE_TEXT_MAX,
  CONTRACT_VERSION,
} from '../shared/api.interface.ts';
import * as B from '../client/src/cv/branchContext.ts';
import * as R from '../client/src/cv/launchRepos.ts';
import * as S from '../client/src/cv/splitLayout.ts';
import { buildBringBackPayload } from '../client/src/cv/shareFormat.ts';
import { withTurnsConfig } from '../client/src/data/feedPage.ts';
import {
  branchDistillResultOf,
  branchedFromOf,
  branchMetaOf,
  pendingBranchNotesOf,
} from '../server/modules/workbench/workbench.shapes.ts';
import { snapTopic } from '../server/modules/workbench/workbench.snapshot.ts';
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

test('CONTRACT_VERSION 至少为 v114，向后兼容', () => {
  assert.ok(CONTRACT_VERSION >= 114);
});

test('branchContext：URL 构造、解析、摘录截断与可见性判定', () => {
  const url = B.buildBranchNewPath({ topicKey: 'a1b2c3d4e5f60000', seq: 6, projectKey: 'grp111aa' });
  assert.equal(url, '/new?from=a1b2c3d4e5f60000&seq=6&project=grp111aa');

  const parsed = B.parseBranchParams('?from=a1b2c3d4e5f60000&seq=6&project=grp111aa&excerpt=injected');
  assert.deepEqual(parsed, {
    fromTopic: 'a1b2c3d4e5f60000',
    fromSeq: 6,
    projectKey: 'grp111aa',
  });
  // URL 不接受 excerpt 传参，且非法/大写/过短 from 一律置空并忽略 seq
  assert.equal('excerptParam' in parsed, false);
  assert.equal(B.parseBranchParams('?from=A1B2C3D4E5F60000&seq=2').fromTopic, '');
  assert.equal(B.parseBranchParams('?from=abc&seq=2').fromTopic, '');
  assert.equal(B.parseBranchParams('?from=abc&seq=2').fromSeq, null);
  assert.equal(B.parseBranchParams('?from=a1b2c3d4e5f60000&seq=0').fromSeq, null);
  assert.equal(B.parseBranchParams('?from=a1b2c3d4e5f60000&seq=-3').fromSeq, null);
  assert.equal(B.parseBranchParams('?from=a1b2c3d4e5f60000&seq=notnum').fromSeq, null);

  assert.equal(B.branchOriginLabel({ number: 123, title: '主线' }), 'T123');
  assert.equal(B.branchOriginLabel({ number: null, title: '未编号' }), '原话题');

  const longText = '测'.repeat(BRANCH_EXCERPT_MAX + 50);
  const clipped = B.clipBranchExcerpt(longText);
  assert.equal(Array.from(clipped).length, BRANCH_EXCERPT_MAX);
  assert.ok(clipped.endsWith('…'));

  const ordinary = { key: 'a1b2c3d4e5f60000', kind: 'topic' };
  const now = { supports_branch: true, branch_sources: ['topic', 'butler', 'lead'] };
  assert.equal(B.canBranchFromTopic(ordinary, now), true);
  assert.equal(B.canBranchFromTopic(ordinary, { supports_branch: false, branch_sources: ['topic'] }), false);
  assert.equal(B.canBranchFromTopic(ordinary, undefined), false);
  assert.equal(B.canBranchFromTopic({ ...ordinary, caps: { readonly_reason: 'desk' } }, now), false);
  assert.equal(B.canBranchFromTopic({ ...ordinary, caps: { readonly_reason: 'harness' } }, now), false);
  assert.equal(B.canBranchFromTopic({ key: 'g1', kind: 'topic', chat: { key: 'c1', name: '群' } }, now), false);
  assert.equal(B.canBranchFromTopic({ key: 'o1', kind: 'topic', outside: { title: '外部', chat_type: 'p2p' } }, now), false);
  // 管家和负责人的对话：新 Covey 写明了才给入口，旧 Covey 只有 supports_branch，仍只许普通话题
  for (const kind of ['butler', 'lead']) {
    assert.equal(B.canBranchFromTopic({ key: 'b1', kind }, now), true);
    assert.equal(B.canBranchFromTopic({ key: 'b1', kind }, { supports_branch: true }), false);
    assert.equal(B.canBranchFromTopic({ key: 'b1', kind, caps: { readonly_reason: 'harness' } }, now), false);
  }
  assert.equal(B.canBranchFromTopic(ordinary, { supports_branch: true }), true);
  // 新话题页按来源问同一条规则：链接直接打开时，旧 Covey 也不能收管家、负责人的
  for (const [kind, old, ...rest] of [['topic', true], ['butler', false], ['lead', false]]) {
    assert.equal(rest.length, 0);
    assert.equal(B.canBranchFromKind(now, kind), true, kind);
    assert.equal(B.canBranchFromKind({ supports_branch: true }, kind), old, kind);
    assert.equal(B.canBranchFromKind({ supports_branch: false, branch_sources: [kind] }, kind), false, kind);
    assert.equal(B.canBranchFromKind(undefined, kind), false, kind);
  }

  B.saveBranchDraft({
    from_topic: 'a1b2c3d4e5f60000',
    from_seq: 3,
    excerpt: '关键片段',
    source: { key: 'a1b2c3d4e5f60000', number: 12, title: '原题', repos: [{ name: 'covey', mode: 'read' }] },
  });
  const saved = B.readBranchDraft('a1b2c3d4e5f60000', 3);
  assert.equal(saved?.excerpt, '关键片段');
  assert.deepEqual(saved?.source?.repos, [{ name: 'covey', mode: 'read' }]);
  B.clearBranchDraft('a1b2c3d4e5f60000', 3);
  assert.equal(B.readBranchDraft('a1b2c3d4e5f60000', 3), null);
});

test('来源是管家或负责人对话：叫法、链接和带给新话题页的提示只有一份规则', () => {
  const butler = { key: 'a1b2c3d4e5f60000', number: null, title: '', kind: 'butler' };
  const lead = { key: 'b1b2c3d4e5f60000', number: null, title: '产品与体验', kind: 'lead', project_key: 'p1' };
  const topic = { key: 'c1b2c3d4e5f60000', number: 12, title: '原题' };
  assert.deepEqual([butler, lead, topic].map(B.branchOriginLabel), ['管家对话', '负责人对话', 'T12']);
  assert.deepEqual([butler, lead, topic].map(B.branchOriginWord), ['管家对话', '负责人对话', '原话题']);
  assert.deepEqual([butler, lead, topic].map(B.branchOriginPath), ['/butler', '/projects/p1/chat', '/topics/c1b2c3d4e5f60000']);
  for (const origin of [butler, lead, topic]) assert.ok(S.parsePaneTarget(B.branchOriginPath(origin)), '分屏要认得这个地址');

  // 负责人对话跟着专项走：专项结束或取消后不能再并回；别的来源不看专项；快照里没有这个专项时由“不在当前列表中”那句管
  const project = (status) => [{ key: 'p1', status, lead_topic_key: lead.key }];
  assert.deepEqual(['推进中', '停住', '收起', '做完', '已取消'].map((status) => B.branchOriginEnded(lead, project(status))), [false, false, false, true, true]);
  assert.equal(B.branchOriginEnded({ key: lead.key, kind: 'lead' }, project('做完')), true);
  for (const origin of [butler, topic]) assert.equal(B.branchOriginEnded(origin, project('做完')), false);
  assert.equal(B.branchOriginEnded(lead, []), false);
  assert.equal(B.branchOriginEnded(lead, undefined), false);

  // 管家的话题记录有标题、有仓库，都不带过去：后端只带它声明用的仓库，页面不能说多
  const repos = [{ name: 'covey', mode: 'read', rules_read: false }];
  assert.deepEqual(B.branchSourceOf({ key: 'k', number: null, title: '管家', kind: 'butler', project_key: null, repos }), { key: 'k', number: null, title: '', kind: 'butler' });
  assert.deepEqual(B.branchSourceOf({ key: 'k', number: null, title: 'x', kind: 'lead', project_key: 'p1', repos }), { key: 'k', number: null, title: '', kind: 'lead', project_key: 'p1' });
  assert.deepEqual(B.branchSourceOf({ key: 'k', number: 3, title: '题', kind: 'topic', project_key: null, repos }), { key: 'k', number: 3, title: '题', repos });

  // 来源链接只从 branchOriginPath 出：手写 /topics/<来源> 会把管家、负责人的支线带到一个打不开的话题页
  for (const rel of ['TopicPage.tsx', 'NewTopic.tsx', 'SplitPaneMoreMenu.tsx', 'ForwardLeadModal.tsx']) {
    const src = readFileSync(new URL(`../client/src/cv/${rel}`, import.meta.url), 'utf8');
    assert.doesNotMatch(src, /\/topics\/\$\{encodeURIComponent\((?:t\.branched_from|origin|target|sourceHint|parsed\.fromTopic)\b/u, rel);
    assert.match(src, /branchOriginPath\(/u, rel);
  }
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
  // 管家、负责人对话的来源带 kind（负责人再带专项）；别的值不认，当普通话题
  assert.deepEqual(
    branchedFromOf({ key: 'a1b2c3d4e5f60000', number: null, title: '', kind: 'butler', project_key: 'p1' }),
    { key: 'a1b2c3d4e5f60000', number: null, title: '', kind: 'butler' },
  );
  assert.deepEqual(
    branchedFromOf({ key: 'a1b2c3d4e5f60000', number: null, title: '专项', kind: 'lead', project_key: 'p1' }),
    { key: 'a1b2c3d4e5f60000', number: null, title: '专项', kind: 'lead', project_key: 'p1' },
  );
  assert.deepEqual(
    branchedFromOf({ key: 'a1b2c3d4e5f60000', number: 4, title: 'x', kind: 'group' }),
    { key: 'a1b2c3d4e5f60000', number: 4, title: 'x' },
  );
  assert.equal(branchedFromOf({ key: '../bad', number: 1, title: 'x' }), undefined);
  assert.equal(branchedFromOf({ key: 'A1B2C3D4E5F60000', number: 1, title: '大写拒绝' }), undefined);
  assert.equal(branchedFromOf({ key: 'short123', number: 1, title: '过短拒绝' }), undefined);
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
    () => checkOutbox('launch', { ...base, from_topic: 'A1B2C3D4E5F60000' }, { op_id: 'b3u', kind: 'launch', payload: {} }),
    /from_topic/u,
  );
  assert.throws(
    () => checkOutbox('launch', { ...base, from_topic: 'short_key' }, { op_id: 'b3s', kind: 'launch', payload: {} }),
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

test('界面文案与复审回归守卫：能力门控、等待态排队带回、分屏入口与移动端热区', () => {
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
  const newTopicSrc = readFileSync(new URL('../client/src/cv/NewTopic.tsx', import.meta.url), 'utf8');
  assert.match(newTopicSrc, /canBranchFromKind\(launchCatalog/u);
  assert.match(newTopicSrc, /new-topic-branch-unsupported/u);
  assert.match(newTopicSrc, /useTurns\(parsed\.fromTopic/u);
  assert.match(newTopicSrc, /归入该专项，新建时不打扰负责人/u);
  assert.match(newTopicSrc, /归入该分组/u);
  assert.doesNotMatch(newTopicSrc, /excerptParam/u);

  const modalSrc = readFileSync(new URL('../client/src/cv/ForwardLeadModal.tsx', import.meta.url), 'utf8');
  assert.match(modalSrc, /isWaiting\(originTopic\)/u);
  assert.match(modalSrc, /delivery:\s*'queue'/u);
  assert.match(modalSrc, /originMissing/u);
  assert.match(modalSrc, /readonly_reason/u);
  assert.match(modalSrc, /usePaneNavigate/u);

  const splitSrc = readFileSync(new URL('../client/src/cv/SplitPaneMoreMenu.tsx', import.meta.url), 'utf8');
  assert.match(splitSrc, /split-more-branched-from/u);
  assert.match(splitSrc, /split-more-branch/u);

  const launchCss = readFileSync(new URL('../client/src/cv/launch.css', import.meta.url), 'utf8');
  assert.match(launchCss, /\.cv \.lx-from-link\{min-height:var\(--hit\)\}/u);
  assert.match(launchCss, /\.cv \.lx-from-excerpt-x\{[^}]*padding:0/u);

  const desktopCss = readFileSync(new URL('../client/src/cv/desktop-v4.css', import.meta.url), 'utf8');
  assert.match(desktopCss, /\.a-hfrom\s*\{[^}]*height:\s*auto;/u);

  const topicPageSrc = readFileSync(new URL('../client/src/cv/TopicPage.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(topicPageSrc, /m-conv-sub-from/u);
});

test('桌面右侧分屏另开支线与发射后关闭旧草稿签（openBranchInRightPanePure / replaceTargetInGroupPure）', () => {
  const originKey = 'a1b2c3d4e5f60000';
  const branchKey = 'b2c3d4e5f6070001';
  const originTarget = S.parsePaneTarget(`/topics/${originKey}`);
  const newBranchTarget = S.parsePaneTarget(`/new?from=${originKey}&seq=2`);
  const createdBranchTarget = S.parsePaneTarget(`/topics/${branchKey}`);
  assert.ok(originTarget && newBranchTarget && createdBranchTarget);

  // 1. 单屏下打开原话题 -> 宽屏点「带上下文另开话题」在右侧劈出新窗格
  const single = S.openTargetPure(S.createInitialPaneLayout(), originTarget, { preview: false }).state;
  const split = S.openBranchInRightPanePure(single, newBranchTarget, single.focusedGroupId);
  const leaves = S.leavesOf(split.root);
  assert.equal(leaves.length, 2);
  assert.equal(leaves[0].activeTabId, `topic:${originKey}`);
  assert.equal(leaves[1].activeTabId, 'new:new');
  assert.equal(split.focusedGroupId, leaves[1].id);
  assert.equal(leaves[1].tabs.find((t) => t.type === 'new')?.route?.search, `?from=${originKey}&seq=2`);

  // 2. 右侧窗格已存在时复用右窗格而不继续裂出第三栏
  const newBranchTarget2 = S.parsePaneTarget(`/new?from=${originKey}&seq=5`);
  assert.ok(newBranchTarget2);
  const reused = S.openBranchInRightPanePure(split, newBranchTarget2, leaves[0].id);
  assert.equal(S.leavesOf(reused.root).length, 2);
  assert.equal(reused.focusedGroupId, leaves[1].id);
  assert.equal(
    S.leavesOf(reused.root)[1].tabs.find((t) => t.type === 'new')?.route?.search,
    `?from=${originKey}&seq=5`,
  );

  // 3. 新话题发射完成后 replace 导航：右窗格落为新支线话题，旧 new:new 草稿签被干净关闭，左窗格原话题保留
  const landed = S.replaceTargetInGroupPure(reused, 'new:new', createdBranchTarget, { groupId: leaves[1].id });
  const afterLeaves = S.leavesOf(landed.state.root);
  assert.equal(afterLeaves.length, 2);
  assert.equal(afterLeaves[0].activeTabId, `topic:${originKey}`);
  assert.equal(afterLeaves[1].activeTabId, `topic:${branchKey}`);
  assert.equal(S.findGroupOfTab(landed.state, 'new:new'), undefined);
});

test('branch_distill / branch_merge / branch_discard 校验与快照字段整形', () => {
  const tk = 'a1b2c3d4e5f60000';
  // branch_distill
  const dPayload = {};
  checkOutbox('branch_distill', dPayload, { op_id: 'd1', kind: 'branch_distill', topic_key: tk, payload: dPayload });
  assert.throws(
    () => checkOutbox('branch_distill', { bad: 1 }, { op_id: 'd2', kind: 'branch_distill', topic_key: tk, payload: {} }),
    /不认识/u,
  );
  assert.throws(
    () => checkOutbox('branch_distill', {}, { op_id: 'd3', kind: 'branch_distill', topic_key: '', payload: {} }),
    /topic_key/u,
  );

  // branch_merge
  const mPayload = { text: '  结论草稿：采用方案 A  ', mode: 'next_turn' };
  checkOutbox('branch_merge', mPayload, { op_id: 'm1', kind: 'branch_merge', topic_key: tk, payload: mPayload });
  assert.equal(mPayload.text, '结论草稿：采用方案 A');
  assert.equal(mPayload.mode, 'next_turn');
  assert.throws(
    () => checkOutbox('branch_merge', { text: '   ', mode: 'next_turn' }, { op_id: 'm2', kind: 'branch_merge', topic_key: tk, payload: {} }),
    /不能为空/u,
  );
  assert.throws(
    () => checkOutbox('branch_merge', { text: 'ok', mode: 'bad_mode' }, { op_id: 'm3', kind: 'branch_merge', topic_key: tk, payload: {} }),
    /next_turn 或 immediate/u,
  );
  assert.throws(
    () => checkOutbox('branch_merge', { text: 'x'.repeat(BRANCH_MERGE_TEXT_MAX + 1), mode: 'immediate' }, { op_id: 'm4', kind: 'branch_merge', topic_key: tk, payload: {} }),
    /最多 4000 字/u,
  );

  // branch_discard
  const xPayload = { reason: '  方案 B 改动过大  ' };
  checkOutbox('branch_discard', xPayload, { op_id: 'x1', kind: 'branch_discard', topic_key: tk, payload: xPayload });
  assert.equal(xPayload.reason, '方案 B 改动过大');
  assert.throws(
    () => checkOutbox('branch_discard', { reason: 'x'.repeat(BRANCH_DISCARD_REASON_MAX + 1) }, { op_id: 'x2', kind: 'branch_discard', topic_key: tk, payload: {} }),
    /最多 300 字/u,
  );

  // shapes & withTurnsConfig hydration
  assert.deepEqual(
    branchMetaOf({ state: 'merged', updated_at: 1700000000, mode: 'next_turn' }),
    { state: 'merged', updated_at: 1700000000, mode: 'next_turn' },
  );
  assert.equal(branchMetaOf({ state: 'invalid' }), undefined);

  const notes = pendingBranchNotesOf([
    { id: 'n1', kind: 'merge', source_key: tk, source_number: 11, source_title: '支线', preview: '摘要', text: '完整结论', at: 100 },
  ]);
  assert.equal(notes?.length, 1);
  assert.equal(notes?.[0].source_number, 11);

  const distilled = branchDistillResultOf({ ok: true, text: '提炼后的结论', fallback: false, rounds: 2, chars: 6, ms: 300 });
  assert.equal(distilled?.text, '提炼后的结论');
  assert.equal(branchDistillResultOf({ ok: true, text: '   ' }), undefined);

  const hydrated = withTurnsConfig(
    { config: undefined },
    { branch: { state: 'exploring' }, pending_branch_notes: notes },
  );
  assert.deepEqual(hydrated?.branch, { state: 'exploring' });
  assert.equal(hydrated?.pending_branch_notes?.length, 1);
});

test('快照：待带进下一轮的支线背景，话题、管家和负责人的对话都有', () => {
  const note = { id: 'n1', kind: 'merge', source_key: 'a1b2c3d4e5f60000', source_number: 11, source_title: '支线', preview: '摘要', text: '完整结论', at: 100 };
  for (const kind of ['topic', 'butler', 'lead']) {
    const row = snapTopic({ key: 'f'.repeat(32), kind, title: '对话', state: '空闲', updated_at: 200, pending_branch_notes: [note] });
    assert.deepEqual(row.pending_branch_notes?.map((n) => n.text), ['完整结论'], kind);
  }
});

test('T2907 遗留边界：launchOnly 支线在旧版后端缺 supports_branch 时显式阻断发送与回车', () => {
  assert.equal(
    B.canLaunchSubmit({ text: '排查子问题', sending: false, attachmentsReady: true, canSubmit: false }),
    false,
  );
  assert.equal(
    B.canLaunchSubmit({ text: '排查子问题', sending: false, attachmentsReady: true, canSubmit: undefined }),
    true,
  );
  assert.equal(
    B.canLaunchSubmit({ text: '   ', sending: false, attachmentsReady: true, canSubmit: true }),
    false,
  );

  const composerSrc = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.match(composerSrc, /if\s*\(canSubmit === false\)\s*return;/u);
  assert.match(composerSrc, /canLaunchSubmit\(/u);

  const newTopicSrc = readFileSync(new URL('../client/src/cv/NewTopic.tsx', import.meta.url), 'utf8');
  assert.match(newTopicSrc, /const branchUnsupported:\s*boolean\s*=\s*Boolean\(parsed\.fromTopic && !supportsBranch\)/u);
  assert.match(newTopicSrc, /canSubmit=\{branchUnsupported \? false : undefined\}/u);
});

test('T2931 前端与服务端返修守卫：锁定签强关、URL 同步、&& 门控、超 4000 字拦截、提炼竞态与 44px 触控', () => {
  const originKey = 'a1b2c3d4e5f60011';
  const branchKey = 'b2c3d4e5f6070022';

  // P0-6: 锁定支线签传 { force: true } 能彻底关闭并聚焦回左格原话题
  const single = S.openTargetPure(S.createInitialPaneLayout(), S.parsePaneTarget(`/topics/${originKey}`), { preview: false }).state;
  const splitDraft = S.openBranchInRightPanePure(single, S.parsePaneTarget(`/new?from=${originKey}`), single.focusedGroupId);
  const rightId = S.leavesOf(splitDraft.root)[1].id;
  const splitBranch = S.replaceTargetInGroupPure(splitDraft, 'new:new', S.parsePaneTarget(`/topics/${branchKey}`), { groupId: rightId }).state;
  const pinnedBranch = S.setTabPinnedPure(splitBranch, `topic:${branchKey}`, true);
  assert.equal(S.closeTabPure(pinnedBranch, `topic:${branchKey}`, rightId), pinnedBranch, '未传 force 时锁定签不误关');
  const forceClosed = S.closeTabPure(pinnedBranch, `topic:${branchKey}`, rightId, { force: true });
  assert.notEqual(forceClosed, pinnedBranch, '舍弃传 force:true 时强制关闭锁定支线签');
  assert.equal(S.paneTargetPath(S.focusedPaneOf(forceClosed).target), `/topics/${originKey}`);

  // P1-9: 右格已聚焦同 URL 草稿时再次点另开返回新状态（轻闪聚焦），不返回同引用误报 12 签上限
  const leftId = S.leavesOf(splitDraft.root)[0].id;
  const repeatSameUrl = S.openBranchInRightPanePure(splitDraft, S.parsePaneTarget(`/new?from=${originKey}`), leftId);
  assert.notEqual(repeatSameUrl, splitDraft);
  assert.equal(repeatSameUrl.flashGroupId, rightId);
  assert.equal(repeatSameUrl.flashSeq, splitDraft.flashSeq + 1);

  // P2-3: branch_distill 严格拦截 job_id:"0"/0/null 与 seq:null，shapes 截断带省略号
  assert.throws(
    () => checkOutbox('branch_distill', { job_id: '0' }, { op_id: 'd-zero', kind: 'branch_distill', topic_key: branchKey, payload: {} }),
    /job_id/u,
  );
  assert.throws(
    () => checkOutbox('branch_distill', { seq: null }, { op_id: 'd-seq-null', kind: 'branch_distill', topic_key: branchKey, payload: {} }),
    /seq/u,
  );
  const longNote = pendingBranchNotesOf([
    { id: 'n-long', kind: 'merge', source_key: branchKey, source_title: '长标题'.repeat(60), text: '正'.repeat(BRANCH_MERGE_TEXT_MAX + 50), at: 100 },
  ]);
  assert.ok(longNote?.[0].text.endsWith('…'));
  assert.ok(longNote?.[0].source_title?.endsWith('…'));

  // 源码守卫：P0-6 / P0-7 / P0-8 / P1-8 / P1-9 / P2-2 / P2-3
  const topicPageSrc = readFileSync(new URL('../client/src/cv/TopicPage.tsx', import.meta.url), 'utf8');
  assert.match(topicPageSrc, /closePaneTab\(`topic:\$\{t\.key\}`, paneId, \{ force: true, recordHistory: false \}\)/u);
  assert.match(topicPageSrc, /routerNav\(paneTargetPath\(focusedPaneOf\(next\)\.target\), \{ replace: true \}\)/u);
  assert.match(topicPageSrc, /replaceTargetInGroup\(`topic:\$\{t\.key\}`, destTarget/u);
  assert.match(topicPageSrc, /canDo\(webOps, 'branch_merge'\) && topicAllows\(t, 'branch_merge'\)/u);
  assert.match(topicPageSrc, /canDo\(webOps, 'branch_discard'\) && topicAllows\(t, 'branch_discard'\)/u);
  assert.match(topicPageSrc, /data-fold="branch_merge"/u);
  assert.match(topicPageSrc, /data-fold="branch_discard"/u);

  const headMoreSrc = readFileSync(new URL('../client/src/cv/TopicHeadMore.tsx', import.meta.url), 'utf8');
  assert.match(headMoreSrc, /folded\.has\('branch_merge'\)/u);
  assert.match(headMoreSrc, /folded\.has\('branch_discard'\)/u);

  const modalSrc = readFileSync(new URL('../client/src/cv/ForwardLeadModal.tsx', import.meta.url), 'utf8');
  assert.match(modalSrc, /canDo\(settingsOps, 'branch_distill'\) && topicAllows\(sourceTopic, 'branch_distill'\)/u);
  assert.match(modalSrc, /const tooLong: boolean = draftChars > BRANCH_MERGE_TEXT_MAX;/u);
  assert.match(modalSrc, /disabled=\{originReadOnly \|\| !canSubmitBringBack \|\| sending \|\| distilling \|\| !trimmedDraft \|\| tooLong\}/u);
  assert.match(modalSrc, /distillSeqRef/u);
  assert.match(modalSrc, /manualEditDuringDistillRef/u);
  assert.match(modalSrc, /75_000/u);

  const splitSrc = readFileSync(new URL('../client/src/cv/splitLayout.ts', import.meta.url), 'utf8');
  assert.match(splitSrc, /commit\(withPendingTitle\(res\.state, target\), 'all'\)/u);

  const newTopicSrc = readFileSync(new URL('../client/src/cv/NewTopic.tsx', import.meta.url), 'utf8');
  assert.match(newTopicSrc, /prevUrlProjectRef/u);

  const shareCss = readFileSync(new URL('../client/src/cv/share.css', import.meta.url), 'utf8');
  assert.match(shareCss, /\.shm-label\s*\{[^}]*flex-wrap:\s*wrap;/u);
  assert.match(shareCss, /\.cv\.m \.shm-foot \.shm-btn\s*\{[^}]*min-height:\s*var\(--hit\);/u);

  const syncSvcSrc = readFileSync(new URL('../server/modules/workbench/workbench.sync.service.ts', import.meta.url), 'utf8');
  assert.match(syncSvcSrc, /'branch_distill'/u);
});

test('T2931 二轮复审三轮补修守卫：单轮带回权限、满 12 签舍弃、job_id 整数化、晚到提炼保护与历史清零', () => {
  const originKey = 'a1b2c3d4e5f60099';
  const branchKey = 'b2c3d4e5f6070099';

  // R2-P1-3: branch_distill 归一化 job_id 为 number（接受 number 或纯数字字符串）
  const dpNum = { job_id: 42 };
  checkOutbox('branch_distill', dpNum, { op_id: 'd-num', kind: 'branch_distill', topic_key: branchKey, payload: dpNum });
  assert.equal(dpNum.job_id, 42);
  assert.equal(typeof dpNum.job_id, 'number');
  const dpStr = { job_id: '42' };
  checkOutbox('branch_distill', dpStr, { op_id: 'd-str', kind: 'branch_distill', topic_key: branchKey, payload: dpStr });
  assert.equal(dpStr.job_id, 42);
  assert.equal(typeof dpStr.job_id, 'number');

  // R2-P1-6: 单格已满 12 张锁定签 / 12 张普通签（board + 10 个话题 + 1 个支线 = 12）时，舍弃支线替换原话题先强关旧签不卡死也不驱逐无关标签
  let stPinned = S.createInitialPaneLayout();
  let stNormal = S.createInitialPaneLayout();
  const fillerIds = ['board'];
  for (let i = 1; i <= 10; i++) {
    const k = `a1b2c3d4e5f601${String(i).padStart(2, '0')}`;
    fillerIds.push(`topic:${k}`);
    const target = S.parsePaneTarget(`/topics/${k}`);
    stPinned = S.openTargetPure(stPinned, target, { preview: false }).state;
    stNormal = S.openTargetPure(stNormal, target, { preview: false }).state;
    stPinned = S.setTabPinnedPure(stPinned, `topic:${k}`, true);
  }
  stPinned = S.setTabPinnedPure(stPinned, 'board', true);
  stPinned = S.openTargetPure(stPinned, S.parsePaneTarget(`/topics/${branchKey}`), { preview: false }).state;
  stPinned = S.setTabPinnedPure(stPinned, `topic:${branchKey}`, true);
  stNormal = S.openTargetPure(stNormal, S.parsePaneTarget(`/topics/${branchKey}`), { preview: false }).state;
  assert.equal(S.leavesOf(stPinned.root)[0].tabs.length, 12);
  assert.equal(S.leavesOf(stNormal.root)[0].tabs.length, 12);
  assert.ok(S.findGroupOfTab(stPinned, `topic:${branchKey}`));
  assert.ok(S.findGroupOfTab(stNormal, `topic:${branchKey}`));

  const pinnedRes = S.replaceTargetInGroupPure(
    stPinned, `topic:${branchKey}`, S.parsePaneTarget(`/topics/${originKey}`), { groupId: stPinned.focusedGroupId },
  );
  assert.equal(Boolean(pinnedRes.blocked), false);
  assert.equal(S.findGroupOfTab(pinnedRes.state, `topic:${branchKey}`), undefined);
  assert.ok(S.findGroupOfTab(pinnedRes.state, `topic:${originKey}`));
  for (const id of fillerIds) {
    assert.ok(S.findGroupOfTab(pinnedRes.state, id), `12 锁定签替换不应误删 ${id}`);
  }

  const normalRes = S.replaceTargetInGroupPure(
    stNormal, `topic:${branchKey}`, S.parsePaneTarget(`/topics/${originKey}`), { groupId: stNormal.focusedGroupId },
  );
  assert.equal(Boolean(normalRes.blocked), false);
  assert.equal(S.findGroupOfTab(normalRes.state, `topic:${branchKey}`), undefined);
  assert.ok(S.findGroupOfTab(normalRes.state, `topic:${originKey}`));
  for (const id of fillerIds) {
    assert.ok(S.findGroupOfTab(normalRes.state, id), `12 普通签替换不应误驱逐 ${id}`);
  }

  // R2-P0-3: Conversation 单轮「带回」与 ForwardLeadModal 严格权限与已舍弃拦截
  const convSrc = readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(convSrc, /topic\.kind === 'topic'/u);
  assert.match(convSrc, /topic\.branch\?\.state !== 'discarded'/u);
  assert.match(convSrc, /!topic\.caps\?\.readonly_reason/u);
  assert.match(convSrc, /\(canDo\(webOps, 'branch_merge'\) && topicAllows\(topic, 'branch_merge'\)\)/u);
  assert.match(convSrc, /\(!canDo\(webOps, 'branch_merge'\) && canDo\(webOps, 'say'\) && topicAllows\(topic, 'say'\)\)/u);

  const modalSrc = readFileSync(new URL('../client/src/cv/ForwardLeadModal.tsx', import.meta.url), 'utf8');
  assert.match(modalSrc, /const sourceBlocked: boolean = Boolean\(\s*sourceTopicKey\s*&& \(!sourceTopic \|\|/u);
  assert.match(modalSrc, /const legacySayFallback: boolean = Boolean\(\s*!sourceBlocked && !canDo\(settingsOps, 'branch_merge'\) && canDo\(settingsOps, 'say'\) && topicAllows\(sourceTopic, 'say'\)/u);
  assert.match(modalSrc, /const canSubmitBringBack: boolean = supportsMerge \|\| legacySayFallback;/u);
  // R2-P1-7 & R2-P2-1 & R2-P2-3: 晚到自动提炼跳过 + 手动编辑保护覆盖 auto/manual + 附带图片提示
  assert.match(modalSrc, /if \(!editedRef\.current\) \{\s*void runDistill\('auto'\);/u);
  assert.match(modalSrc, /if \(manualEditDuringDistillRef\.current\)/u);
  assert.doesNotMatch(modalSrc, /if \(source === 'auto' && manualEditDuringDistillRef\.current\)/u);
  assert.match(modalSrc, /将自动附带 \$\{imgCount\} 张历史图片/u);

  // R2-P1-7 & R2-P2-5 & R3-P2-2: TopicPage 旧版回退带 canDo(webOps, 'say')，NewTopic 仅 URL 变更时置 internalNavRef，splitLayout recordHistory:false
  const topicPageSrc = readFileSync(new URL('../client/src/cv/TopicPage.tsx', import.meta.url), 'utf8');
  assert.match(topicPageSrc, /!canDo\(webOps, 'branch_merge'\) && canDo\(webOps, 'say'\) && topicAllows\(t, 'say'\)/u);
  const newTopicSrc = readFileSync(new URL('../client/src/cv/NewTopic.tsx', import.meta.url), 'utf8');
  assert.match(newTopicSrc, /if \(nextSearch !== curSearch\) \{\s*internalNavRef\.current = true;/u);
  const splitSrc = readFileSync(new URL('../client/src/cv/splitLayout.ts', import.meta.url), 'utf8');
  assert.match(splitSrc, /opts\?: \{ force\?: boolean; recordHistory\?: boolean \}/u);
  assert.match(splitSrc, /opts\?\.recordHistory === false \? commit\(next\) : commitClose\(next\)/u);

  // R2-P2-2: workbench.history-search INBOX_FRESH 过滤超 90 秒过期 branch_distill
  const searchSrc = readFileSync(new URL('../server/modules/workbench/workbench.history-search.ts', import.meta.url), 'utf8');
  assert.match(searchSrc, /const BRANCH_DISTILL_EXPIRE_S = 90;/u);
  assert.match(searchSrc, /kind = 'branch_distill' and _created_at <= now\(\) - make_interval\(secs => \$\{BRANCH_DISTILL_EXPIRE_S\}\)/u);
});

test('只读页不给另开入口、不挂支线横幅；来源怎么称呼不写死', () => {
  const read = (name) => readFileSync(new URL(`../client/src/cv/${name}`, import.meta.url), 'utf8');
  const conversation = read('Conversation.tsx');
  assert.match(conversation, /const branchEligible: boolean = !readonly && /u);
  assert.match(conversation, /isActivityRoom \|\| readonly \? null : <PendingBranchBanner /u);
  assert.match(read('NewTopic.tsx'), /const supportsBranch: boolean = canBranchFromKind\(launchCatalog, /u);

  const modal = read('ForwardLeadModal.tsx');
  assert.match(modal, /const originReadOnly: boolean = [^;]*originEnded/u);
  assert.match(modal, /专项已经结束，\$\{originWord\}只读，不能并回/u);
  assert.match(modal, /supportsMerge && !originEnded \?/u);
  // 不能并回的原因要整句看得到：手机上这一行曾被省略号截掉后半句
  assert.match(modal, /className="shm-row-sub is-whole" data-testid="bring-back-status"/u);
  assert.match(read('share.css'), /\.shm-row-sub\.is-whole\s*\{\s*white-space:\s*normal;/u);

  // 管家、负责人对话开出来的支线也用这些菜单：写死“原话题”就叫错了，只许 branchOriginWord 给
  for (const name of ['AnswerFoot.tsx', 'TopicHeadMore.tsx', 'SplitPaneMoreMenu.tsx', 'TopicPage.tsx']) {
    const spoken = read(name).split('\n').filter((line) => !/^\s*(?:\/\/|\*|\/\*)/u.test(line) && /[带并]回原话题|发回原话题|附入原话题|给原话题/u.test(line));
    assert.deepEqual(spoken, [], name);
  }
});
