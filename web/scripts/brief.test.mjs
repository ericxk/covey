// 专项的「简报」标签（v41，client/src/cv/briefData.ts）：动作的五种状态、一个话题挂几个动作、话题在项目里的位置和影响、没挂条目的话题、
// 任务图（防环）、缺口挂到动作、没有简报字段不报错、服务端怎么过滤 Covey 推来的背景、动作、缺口。跑：npm run test:brief
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as B from '../client/src/cv/briefData.ts';
import * as G from '../client/src/cv/progressData.ts';
import * as S from '../server/modules/workbench/workbench.shapes.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const src = (f) => readFileSync(join(CV, f), 'utf8');
const NOW = Date.parse('2026-11-25T21:10:00+08:00') / 1000;
const at = (hm) => Date.parse(`2026-11-25T${hm}:00+08:00`) / 1000;
const item = (id, extra = {}) => ({ id, criterion: `标准 ${id}`, topic: '', needs: [], evidence: '', gap: '', state: 'open', at: 100, ...extra });
const topic = (n, tone, extra = {}) => ({ key: `k${n}`, number: n, title: `话题 ${n}`, kind: 'topic', project_key: 'p1', state: '', unseen: false, updated_at: 1000 + n, tone, latest: '', latest_role: 'agent', ...extra });
const action = (id, extra = {}) => ({ id, title: `动作 ${id}`, note: '', items: [], topics: [], state: 'open', at: 0, ...extra });
const proj = (extra = {}) => ({ key: 'p1', goal: '目标', ...extra });
const snap = (topics, questions = []) => ({ topics, questions });
const brief = (p, topics, questions = [], now = NOW) => B.briefOf(proj(p), snap(topics, questions), now);
const stateOf = (b, id) => b.actions.find((v) => v.action.id === id).state;

test('五种动作状态：等你 > 在做 > 做完 > 待核对 > 将要做，条目和话题一起看', () => {
  const b = brief(
    {
      checklist: [
        item('c1', { state: 'done' }),
        item('c2', { state: 'dropped' }),
        item('c3'),
        item('c4', { gap: '只差主人点头', topic: 'k4' }),
        item('c5', { state: 'done' }),
        item('c6'),
      ],
      actions: [
        action('a1', { items: ['c1', 'c2'], topics: ['k1'] }), // 条目都满足（不做了也算），话题结束了：做完
        action('a2', { items: ['c3'], topics: ['k2'] }), // 条目没满足，话题都结束了：待核对
        action('a3', { items: ['c6'] }), // 还没有话题：将要做
        action('a4', { items: ['c3'], topics: ['k3'] }), // 有话题在跑：在做
        action('a5', { items: ['c4'], topics: ['k3'] }), // 条目的缺口说只差主人（没写 waiting_on）：等你
        action('a6', { items: ['c5'], topics: ['k5'] }), // 条目都满足，可是有话题在跑：在做
        action('a7', { items: ['c5'], topics: ['k6'] }), // 条目都满足，可是有话题在等用户：等你
      ],
    },
    [topic(1, 'done'), topic(2, 'done'), topic(3, 'running'), topic(4, 'done'), topic(5, 'queued'), topic(6, 'waiting')],
  );
  assert.deepEqual(['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'].map((id) => stateOf(b, id)), ['done', 'check', 'next', 'doing', 'owner', 'doing', 'owner']);
  assert.deepEqual(b.counts, { owner: 2, doing: 2, check: 1, done: 1, next: 1 });
  assert.deepEqual(Object.values(B.ACT_WORD), ['等你', '在做', '待核对', '做完', '将要做']);
});

test('等你的几个来源：话题有题没答、检查点写了在等主人；条目 waiting_on 先于缺口文字，没写过才按文字推断', () => {
  const t = (n, extra) => topic(n, 'done', extra);
  const owner = (topics, questions = []) => stateOf(brief({ checklist: [item('c1')], actions: [action('a1', { items: ['c1'], topics: topics.map((x) => x.key) })] }, topics, questions), 'a1');
  assert.equal(owner([t(1)]), 'check');
  assert.equal(owner([t(1)], [{ topic_key: 'k1' }]), 'owner');
  assert.equal(owner([t(1, { progress: { waiting: '要不要换模型？' } })]), 'owner');
  const of = (it) => stateOf(brief({ checklist: [it], actions: [action('a1', { items: [it.id], topics: ['k1'] })] }, [t(1)]), 'a1');
  assert.equal(of(item('c1', { gap: '只差主人操作' })), 'owner'); // 没写过 waiting_on：按缺口文字
  assert.equal(of(item('c1', { gap: '只差主人操作', waiting_on: '' })), 'check'); // 写过空串：不在用户手上
  assert.equal(of(item('c1', { gap: '等 T74 回来', waiting_on: 'owner' })), 'owner'); // 写了 owner：不看文字
  assert.equal(of(item('c1', { gap: '只差主人操作', waiting_on: 'owner', state: 'done' })), 'done'); // 满足了的不算
  assert.equal(G.ownerWaits({ gap: '要主人点头' }), true);
  assert.equal(G.ownerWaits({ gap: '要主人点头', waiting_on: '' }), false);
});

test('动作没有条目：话题都结束了是待核对，还没有话题是将要做，都不算做完', () => {
  const b = brief({ actions: [action('a1', { topics: ['k1'] }), action('a2'), action('a3', { topics: ['k2'] })] }, [topic(1, 'done'), topic(2, 'running')]);
  assert.deepEqual(['a1', 'a2', 'a3'].map((id) => stateOf(b, id)), ['check', 'next', 'doing']);
});

test('“自动”那一行：在动的话题第几步、没在动的写最近哪个话题几点做了什么、没满足的条目、待核对请负责人核对', () => {
  const running = topic(91, 'running', { running: { step_label: '跑测试', step_kind: 'command', plan_doing: '跑全量', plan_done: 2, plan_total: 5, started_at: 1 } });
  const ended = topic(73, 'done', { updated_at: at('20:22') });
  const b = brief(
    {
      checklist: [item('c8', { state: 'done' }), item('c9', { gap: '只差主人', waiting_on: 'owner' }), item('c10', { state: 'blocked' }), item('c11')],
      actions: [action('a1', { items: ['c8', 'c11'], topics: ['k91'] }), action('a2', { items: ['c9', 'c10'], topics: ['k73'] }), action('a3', { items: ['c8'], topics: ['k73'] })],
    },
    [running, ended],
  );
  assert.equal(b.actions[0].auto, 'T91 在做 第 2/5 步 · 未完成 c11');
  assert.equal(b.actions[1].auto, '最近 T73 20:22 做完 · 未完成 c9（等你）、c10（卡住）');
  assert.equal(b.actions[2].auto, '最近 T73 20:22 做完 · 检查表 1 项均已达成');
  const check = brief({ checklist: [item('c9')], actions: [action('a1', { items: ['c9'], topics: ['k73'] })] }, [ended]);
  assert.equal(check.actions[0].auto, '最近 T73 20:22 做完 · 未完成 c9 · 话题已结束，待负责人核对');
  // 昨天的写月-日
  assert.equal(B.autoLine('check', [], [{ ...ended, updated_at: at('20:22') - 86400 }], new Set(), NOW), '最近 T73 11-24 20:22 做完 · 话题已结束，待负责人核对');
});

test('一个话题挂几个动作：每个动作下面都有它，话题 key、T 号、纯数字都认；dropped 动作不占活跃动作列表', () => {
  const b = brief(
    {
      checklist: [item('c1', { topic: 'k58', topics: ['T95', '64'] }), item('c2', { topic: 'k58' })],
      actions: [action('a1', { items: ['c1'], topics: ['k58', 'T64'] }), action('a2', { items: ['c2'], topics: ['58', 'k95'] })],
    },
    [topic(58, 'running'), topic(64, 'done'), topic(95, 'done')],
  );
  assert.deepEqual(b.actions.map((v) => v.topics.map((t) => t.number)), [[58, 64], [58, 95]]);
  assert.deepEqual(b.byTopic.get('k58').map((v) => v.n), [1, 2]);
  assert.deepEqual([...b.deliver.entries()].map(([k, v]) => [k, v]).sort(), [['k58', ['c1', 'c2']], ['k64', ['c1']], ['k95', ['c1']]]);
  assert.deepEqual(B.topicRefs(b.ctx.items.get('c1')), ['k58', 'T95', '64']);
  const d = brief({ actions: [action('a3', { title: '后' }), action('a1', { title: '前' }), action('a2', { state: 'dropped' })] }, []);
  assert.deepEqual(d.actions.map((v) => [v.n, v.action.title]), [[1, '前'], [3, '后']]);
});

test('缺口挂到包含这个话题的动作上（key 和 T 号都认）；没挂到条目的话题进 unmapped', () => {
  const b = brief(
    {
      checklist: [item('c1', { topic: 'k91' })],
      actions: [action('a1', { items: ['c1'], topics: ['k91'] }), action('a2', { topics: ['k92'] })],
      gaps: [{ id: 'g1', thread: 'k91', text: '缺 T86 的回执', at: 5 }, { id: 'g2', thread: 'T92', text: '缺凭据', at: 6 }, { id: 'g3', thread: 'k99', text: '没人认领', at: 7 }],
    },
    [topic(91, 'done'), topic(92, 'done'), topic(99, 'done')],
  );
  assert.deepEqual(b.actions.map((v) => v.gaps.map((g) => g.id)), [['g1'], ['g2']]);
  assert.deepEqual(b.unmapped.map((t) => t.number), [92, 99]);
});

test('话题身上读出来的几样：Bridge 垫的阶段不算，下一步以“无”开头的不算，第几步，最后结论只取它自己答完的', () => {
  const t = topic(7, 'running', { progress: { phase: '准备处理本轮请求', next_step: '无', plan_done: 2, plan_total: 5, waiting: '  ' }, running: { step_label: 'x', step_kind: 'k', plan_doing: '跑全量单测', plan_done: 2, plan_total: 5, started_at: 1 } });
  assert.deepEqual([B.phaseOf(t), B.nextStepOf(t), B.stepLine(t), B.waitsOwner(t, new Set())], ['', '', '第 2/5 步「跑全量单测」', false]);
  const u = topic(8, 'done', { progress: { phase: '模板已跟上线上', next_step: '负责人核对', plan_done: 5, plan_total: 5 }, latest: '模板已跟上线上，两个提交都在本地', latest_role: 'agent', latest_status: 'done' });
  assert.deepEqual([B.phaseOf(u), B.nextStepOf(u), B.stepLine(u), B.lastWord(u)], ['模板已跟上线上', '负责人核对', '第 5/5 步', '模板已跟上线上，两个提交都在本地']);
  assert.equal(B.lastWord({ ...u, latest_role: 'owner' }), '');
  assert.equal(B.lastWord({ ...u, latest_status: 'running' }), '');
  // 回答开头是“## 结论”：跳过这行泛泛的标题、去掉 Markdown 记号（现网 T819 曾显示成“结论：## 结论 …”）；有内容的标题照留
  assert.equal(B.lastWord({ ...u, latest: '## 结论\n\n机器改好了，**网关**配置已恢复。' }), '机器改好了， 网关 配置已恢复。');
  assert.equal(B.lastWord({ ...u, latest: '## 换配置面板修好了\n细节见下' }), '换配置面板修好了 细节见下');
  assert.equal(B.lastWord({ ...u, latest: '## 结论' }), '结论');
  assert.equal(B.lastWord({ ...u, latest: '## 结论 机器改好了，已推送' }), '机器改好了，已推送', '标题和正文在同一行');
  assert.equal(B.lastWord({ ...u, latest: '**结论**：可以上线。' }), '可以上线。');
  assert.equal(B.lastWord({ ...u, latest: '结论是可以上线' }), '结论是可以上线', '“结论”后面没断开的是句子本身');
  assert.equal(B.waitsOwner(topic(9, 'waiting'), new Set()), true);
  assert.equal(B.waitsOwner(topic(9, 'done'), new Set(['k9'])), true);
});

test('条目：状态词、短标题没有就用标准；等你的条目与话题统计', () => {
  assert.deepEqual(['done', 'dropped', 'blocked', 'open'].map((s) => B.itemKind(item('c1', { state: s }))), ['done', 'gone', 'stop', 'next']);
  assert.equal(B.itemKind(item('c1', { gap: '只差主人', state: 'blocked' })), 'wait');
  assert.equal(B.itemKind(item('c1', { gap: '只差主人', waiting_on: '' })), 'next');
  assert.equal(B.itemName(item('c1', { title: '短标题' })), '短标题');
  assert.equal(B.itemName(item('c1')), '标准 c1');
  assert.deepEqual(Object.values(B.ITEM_WORD), ['已达成', '等你', '卡住', '未完成', '不做了']);
  const b = brief(
    {
      checklist: [item('c1', { gap: '只差主人操作', waiting_on: 'owner' }), item('c2', { state: 'done' }), item('c3')],
      actions: [action('a4', { title: '接入', items: ['c1'], topics: ['k1'], at: at('20:47') }), action('a5', { items: ['c2'], topics: ['k2', 'k3'], at: at('19:00') })],
    },
    [topic(1, 'waiting', { updated_at: at('21:00'), progress: { waiting: '设置卡固定哪个配置？' } }), topic(2, 'done', { updated_at: at('20:00') }), topic(3, 'running', { updated_at: at('20:30'), progress: { plan_done: 1, plan_total: 4 } }), topic(4, 'done')],
  );
  assert.deepEqual(b.owner.map((r) => [r.kind, r.n, r.item?.id ?? r.topic.number, r.text]), [['item', 4, 'c1', '只差主人操作'], ['topic', 4, 1, '设置卡固定哪个配置？']]);
  assert.deepEqual([b.members.length, b.liveN, b.met, b.total], [4, 1, 1, 3]);
  assert.deepEqual(b.unmapped.map((t) => t.number), [1, 2, 3, 4]);
});

test('没有简报字段时不报错：只写了背景也算有简报；不存在的条目和话题静默跳过', () => {
  const none = brief({}, []);
  assert.deepEqual([none.has, none.actions, none.owner, none.unmapped, none.total], [false, [], [], [], 0]);
  assert.equal(brief({ checklist: [item('c1')] }, [topic(1, 'done')]).has, false);
  assert.equal(brief({ background: '跑本机机器人' }, []).has, true);
  assert.equal(brief({ actions: [action('a1', { state: 'dropped' })] }, []).has, false);
  assert.equal(brief({ actions: [action('a1')] }, []).has, true);
  const odd = brief({ actions: [action('a1', { items: ['c9'], topics: ['k404'] })], gaps: [{ id: 'g', thread: 'k404', text: 'x', at: 0 }] }, []);
  assert.deepEqual([odd.actions[0].state, odd.actions[0].items, odd.actions[0].topics], ['next', [], []]);
});

test('服务端：背景、动作、缺口按类型过滤，坏的那条不要，一条不剩就当没推', () => {
  assert.equal(S.actionsOf(undefined), undefined);
  assert.equal(S.actionsOf({ items: [] }), undefined);
  assert.equal(S.actionsOf([{ id: 'a1', title: '', state: 'open' }]), undefined);
  const got = S.actionsOf([
    { id: 'a1', title: ' 仓库搭建 ', note: '在做：回看', items: ['c1', 'c1', 'x2', 3, 'c4'], topics: ['k1', 'T92', '', 'k1', 7], state: 'open', at: 12.5, job: 'j' },
    { id: 'a2', title: '不做了', state: 'dropped' },
    { id: 'a3', title: '状态不对', state: 'done' },
    { id: 'x4', title: 'id 不对', state: 'open' },
    { id: 'a1', title: '重复的', state: 'open' },
    { id: 'a5', title: '没有 at', state: 'open', at: 'soon' },
    'a6',
  ]);
  assert.deepEqual(got, [
    { id: 'a1', title: '仓库搭建', note: '在做：回看', items: ['c1', 'c4'], topics: ['k1', 'T92'], state: 'open', at: 12.5 },
    { id: 'a2', title: '不做了', note: '', items: [], topics: [], state: 'dropped', at: 0 },
    { id: 'a5', title: '没有 at', note: '', items: [], topics: [], state: 'open', at: 0 },
  ]);
  assert.equal(S.actionsOf(Array.from({ length: 50 }, (_, i) => ({ id: `a${i + 1}`, title: `第 ${i} 个`, state: 'open' }))).length, 50);
  // done_at：正数才带（做完的动作，Covey 推；旧 Covey 不推）
  const [d1, d2, d3] = S.actionsOf([
    { id: 'a1', title: '做完了', state: 'open', at: 5, done_at: 9.5 },
    { id: 'a2', title: '没做完', state: 'open', at: 5, done_at: 0 },
    { id: 'a3', title: '形状不对', state: 'open', at: 5, done_at: 'x' },
  ]);
  assert.equal(d1.done_at, 9.5);
  assert.equal('done_at' in d2 || 'done_at' in d3, false);
  assert.equal(S.gapsOf('x'), undefined);
  assert.equal(S.gapsOf([{ id: 'g1', text: '' }, { text: '没有 id' }]), undefined);
  assert.deepEqual(S.gapsOf([{ id: 'g1', thread: 'k91', text: '缺 T86 的回执', at: 5 }, { id: 'g2', text: '没写话题', at: 'x' }, 'g3']), [
    { id: 'g1', thread: 'k91', text: '缺 T86 的回执', at: 5 },
    { id: 'g2', thread: '', text: '没写话题', at: 0 },
  ]);
  assert.equal(S.gapsOf([{ id: 'g1', text: '字'.repeat(300) }])[0].text.length, 200);
  assert.equal(S.backgroundOf(undefined), undefined);
  assert.equal(S.backgroundOf('   '), undefined);
  assert.equal(S.backgroundOf({ text: '对象不要' }), undefined);
  assert.equal(S.backgroundOf(' 跑本机机器人 '), '跑本机机器人');
  assert.equal(S.backgroundOf('字'.repeat(400)).length, 300);
});

test('服务端：检查表条目的 title、waiting_on、done_at、topics 有才带，形状不对不带；旧数据照旧；话题进度多 next_step、waiting', () => {
  const [a, b, c] = S.checklistOf([
    { id: 'c1', criterion: '新库能写', state: 'done', title: ' 新库 ', waiting_on: 'owner', done_at: 99.5, topics: ['k1', 'T92', 'k1', '', 5] },
    { id: 'c2', criterion: '对账', state: 'open', waiting_on: '', done_at: 0, topics: [] },
    { id: 'c3', criterion: '旧数据', state: 'open', waiting_on: 'someone', done_at: 'x', topics: 'k1', title: '  ' },
  ]);
  assert.deepEqual(a, { id: 'c1', criterion: '新库能写', topic: '', needs: [], evidence: '', gap: '', state: 'done', at: 0, title: '新库', waiting_on: 'owner', done_at: 99.5, topics: ['k1', 'T92'] });
  assert.deepEqual(b, { id: 'c2', criterion: '对账', topic: '', needs: [], evidence: '', gap: '', state: 'open', at: 0, waiting_on: '' });
  assert.deepEqual(c, { id: 'c3', criterion: '旧数据', topic: '', needs: [], evidence: '', gap: '', state: 'open', at: 0 });
  assert.deepEqual(S.progressOf({ phase: '在跑', next_step: ' 下一步做回看 ', waiting: '字'.repeat(200) }), { phase: '在跑', next_step: '下一步做回看', waiting: '字'.repeat(160) });
  assert.deepEqual(S.progressOf({ phase: '在跑', next_step: '', waiting: 3 }), { phase: '在跑' });
  assert.equal(S.progressOf({ next_step: '字'.repeat(200) }).next_step.length, 120);
});

test('专项页（对话优先）：「对话」「简报」「记忆」三个页签；/progress、/graph 跳到 /brief，/report 跳到 /brief#bo-timeline，/chat 进对话；总览每个专项一张简报卡', () => {
  const page = src('ProjectPage.tsx');
  assert.match(page, /\['chat', '', '对话'\]/u);
  assert.match(page, /\['brief', '\/brief', '简报'\]/u);
  assert.match(page, /\['memory', '\/memory', '记忆'\]/u);
  assert.match(page, /rest\.startsWith\('\/memory'\)\s*\? 'memory'/u);
  assert.match(page, /if \(rest\.startsWith\('\/progress'\) \|\| rest\.startsWith\('\/graph'\)\) return <Navigate to=\{`\$\{base\}\/brief`\} replace \/>/u);
  assert.match(page, /<ProjectBriefOne[\s\S]{0,60}key=\{p\.key\}/u);
  assert.doesNotMatch(page, /ProjectGraph|MetricStrip|'全图'|'报告'/u);
  const list = src('ProjectsPage.tsx');
  assert.match(list, /briefOf\(p, snap, now\)/u);
  assert.match(list, /<BriefBlock b=\{brief\} base=\{base\} \/>/u);
  assert.match(list, /还没有简报/u);
});

test('/report 跳到历史与用量，/rail 与桌面 /topics 直展全部话题页；统一三页签只亮当前的；手机头部返回去专项 Tab', () => {
  const page = src('ProjectPage.tsx');
  assert.match(page, /if \(rest\.startsWith\('\/report'\)\) return <Navigate to=\{\{ pathname: `\$\{base\}\/brief`, hash: `#\$\{TIMELINE_ID\}` \}\} replace \/>;/u);
  assert.match(page, /if \(rest\.startsWith\('\/rail'\)\) return <Navigate to=\{`\$\{base\}\/topics`\} replace \/>;/u);
  assert.doesNotMatch(page, /if \(desktop && rest\.startsWith\('\/topics'\)\)/u);
  assert.match(page, /type View = 'topics' \| 'chat' \| 'brief' \| 'memory';/u);
  assert.match(page, /const isTabOn = \(v: DesktopTabView\): boolean => view === v \|\| \(view === 'topics' && v === 'brief'\);/u);
  assert.match(page, /const on = \(v: DesktopTabView\): string => \(isTabOn\(v\) \? 'on' : ''\);/u);
  assert.match(page, /back=\{desktop \? undefined : panelWord \? base : '\/projects'\}/u);
  assert.doesNotMatch(page, /<ProjectReport\b|view === 'report'|ProjectRail|view === 'rail'/u);
  const brief = src('ProjectBriefOne.tsx');
  assert.match(brief, /loc\.hash !== `#\$\{TIMELINE_ID\}`/u);
  assert.match(brief, /data-testid="brief-footer-topics"/u);
  assert.match(brief, /data-testid="brief-footer-history"/u);
  assert.doesNotMatch(brief, /brief-resources-rail|brief-jump-resources/u);
});

test('等你的条目带主人去哪（T971）：挂的话题（topic、topics，写 key 或 T 号）只认出一个就去它；认不出或不止一个时退回和负责人说；等了多久从 waiting_since 算', async () => {
  const PD = await import('../client/src/cv/progressData.ts');
  const ts = [
    { key: 'k586', number: 586, kind: 'topic' }, { key: 'k900', number: 900, kind: 'topic' }, { key: 'lead-x', number: 0, kind: 'lead' },
  ];
  assert.equal(PD.ownerTopic({ topic: '', topics: ['T586'] }, ts)?.key, 'k586');
  assert.equal(PD.ownerTopic({ topic: 'k586', topics: ['586'] }, ts)?.key, 'k586');  // 同一个写了两遍
  assert.equal(PD.ownerTopic({ topic: 'k586', topics: ['T900'] }, ts), undefined);  // 两个：问负责人
  assert.equal(PD.ownerTopic({ topic: '', topics: ['T777'] }, ts), undefined);  // 快照里没有
  assert.equal(PD.ownerSince({ waiting_since: 50, at: 90 }), 50);
  assert.equal(PD.ownerSince({ at: 90 }), 90);
  assert.match(PD.ownerQuote({ id: 'c6', criterion: '!248 合入主干', gap: '去 T586 说改哪里', state: 'open', needs: [], topic: '', evidence: '', at: 0, waiting_on: 'owner' }), /^关于 c6「!248 合入主干」· .+ · 去 T586 说改哪里$/u);
});

test('服务端：长专项的检查表和动作不再只留最早写的那些：没满足的、没做完的全留，其余按做完时刻从新到旧补足，留下的照原顺序', () => {
  // 「产品与体验」的形状：299 条检查表，前 295 条早做完、最后 4 条在做；100 个动作，前 90 个标了 dropped、后 10 个在推（8 个做完）
  const items = Array.from({ length: 299 }, (_, i) => ({
    id: `c${i + 1}`, criterion: `第 ${i + 1} 条`, state: i < 295 ? 'done' : 'open', at: 1000 + i, ...(i < 295 ? { done_at: 1000 + i } : {}),
  }));
  const kept = S.checklistOf(items);
  assert.equal(kept.length, 299);  // 以前截成前 50 条，最后在做的 4 条全丢
  assert.deepEqual(kept.slice(-4).map((it) => it.id), ['c296', 'c297', 'c298', 'c299']);
  // 超过 300：没满足的全留，满足的按 done_at（没有用 at）从新到旧补足；顺序照原来的
  const many = [
    ...Array.from({ length: 320 }, (_, i) => ({ id: `c${i + 1}`, criterion: `做完 ${i + 1}`, state: 'done', at: 5000 - i, done_at: 1000 + i })),
    { id: 'c321', criterion: '在做', state: 'open', at: 1 },
    { id: 'c322', criterion: '卡住', state: 'blocked', at: 2 },
    { id: 'c323', criterion: '老的不做了', state: 'dropped', at: 3 },
  ];
  const cut = S.checklistOf(many);
  assert.equal(cut.length, S.CHECKLIST_KEPT);
  assert.deepEqual(cut.slice(-2).map((it) => it.id), ['c321', 'c322']);
  assert.equal(cut[0].id, 'c23');  // c1–c22 做完得最早，c323 只有 at=3 也被挤掉
  assert.equal(cut.some((it) => it.id === 'c323'), false);
  const ids = cut.map((it) => Number(it.id.slice(1)));
  assert.deepEqual(ids, [...ids].sort((a, b) => a - b));
  // 动作：前 90 个 dropped（做完后才标的带 done_at），后 10 个没标 dropped
  const acts = Array.from({ length: 100 }, (_, i) => ({
    id: `a${i + 1}`, title: `动作 ${i + 1}`, state: i < 90 ? 'dropped' : 'open', at: 2000 + i, ...(i < 98 ? { done_at: 3000 + i } : {}),
  }));
  const got = S.actionsOf(acts);
  assert.equal(got.length, 100);  // 以前截成前 40 个，全是 dropped，在推的一个都不剩
  assert.deepEqual(got.filter((a) => a.state === 'open').map((a) => a.id), Array.from({ length: 10 }, (_, i) => `a${i + 91}`));
  // 超过 150：没标 dropped 的全留（没做完的最先），dropped 的按 done_at/at 从新到旧补足
  const lots = [
    ...Array.from({ length: 200 }, (_, i) => ({ id: `a${i + 1}`, title: `早先 ${i + 1}`, state: 'dropped', at: 100 + i, ...(i % 2 ? { done_at: 5000 + i } : {}) })),
    { id: 'a201', title: '在推', state: 'open', at: 1 },
    { id: 'a202', title: '做完没标', state: 'open', at: 2, done_at: 3 },
  ];
  const left = S.actionsOf(lots);
  assert.equal(left.length, S.ACTIONS_KEPT);
  assert.deepEqual(left.slice(-2).map((a) => a.id), ['a201', 'a202']);
  // 带 done_at 的 dropped（做完后标的）100 个都在，剩下 48 个位置给 at 最新的真放弃
  assert.equal(left.filter((a) => a.done_at !== undefined && a.state === 'dropped').length, 100);
  assert.deepEqual(left.filter((a) => a.state === 'dropped' && a.done_at === undefined).map((a) => a.id)[0], 'a105');
  // 每个动作的条目至多 300 个
  const wide = S.actionsOf([{ id: 'a1', title: '大动作', state: 'open', items: Array.from({ length: 400 }, (_, i) => `c${i + 1}`) }]);
  assert.equal(wide[0].items.length, S.ACTION_ITEMS_KEPT);
  // 做完时刻一样时留后写的（同 Covey 归档挪旧留新）：305 条同一时刻做完，留 c6–c305
  const tie = S.checklistOf(Array.from({ length: 305 }, (_, i) => ({ id: `c${i + 1}`, criterion: `同时 ${i + 1}`, state: 'done', at: 1000, done_at: 1000 })));
  assert.deepEqual([tie.length, tie[0].id, tie.at(-1).id], [S.CHECKLIST_KEPT, 'c6', 'c305']);
  // 不超上限时原样
  const rows = [{ id: 1 }, { id: 2 }, { id: 3 }];
  assert.equal(S.newestOf(rows, 3, () => false, () => 0), rows);
  assert.deepEqual(S.newestOf(rows, 2, (r) => r.id === 1, (r) => r.id), [{ id: 1 }, { id: 3 }]);
});

test('服务端照收等你的起点（T971）：waiting_since 是正数才带，别的不带键', () => {
  const base = { id: 'c1', criterion: '合入主干', topic: '', needs: [], evidence: '', gap: '去 T586 说', state: 'open', at: 10, waiting_on: 'owner' };
  const [a, b, c] = S.checklistOf([{ ...base, waiting_since: 5 }, { ...base, id: 'c2', waiting_since: 0 }, { ...base, id: 'c3', waiting_since: 'x' }]);
  assert.equal(a.waiting_since, 5);
  assert.equal('waiting_since' in b, false);
  assert.equal('waiting_since' in c, false);
});

test('服务端：核心主线动作带 track、下一步、暂停原因和 mainline 事实，普通动作一个新键都不带；形状不对的不要', () => {
  const [main, paused, plain, odd] = S.actionsOf([
    {
      id: 'a1', title: '推进重设计', state: 'open', at: 5, track: 'mainline', next_step: ' 派话题合入返工 ', paused_reason: '',
      mainline: { running: 0, last_at: 100, stall_at: 7300, leftovers: [{ topic: 'k41', kind: 'undeployed', at: 90 }, { topic: 'k42', kind: 'branch', at: 1 }, { kind: 'ended' }] },
    },
    { id: 'a2', title: '迁移账单', state: 'open', at: 5, track: 'mainline', paused_reason: '等月底对账', next_step: '字'.repeat(200) },
    { id: 'a3', title: '修按钮', state: 'open', at: 5, track: 'normal', next_step: '普通动作不带', mainline: { running: 1 } },
    { id: 'a4', title: '形状不对', state: 'open', at: 5, track: 'mainline', mainline: { running: -3.7, last_at: 'x', leftovers: 'k1' } },
  ]);
  assert.deepEqual(main, {
    id: 'a1', title: '推进重设计', note: '', items: [], topics: [], state: 'open', at: 5, track: 'mainline', next_step: '派话题合入返工',
    mainline: { running: 0, last_at: 100, stall_at: 7300, leftovers: [{ topic: 'k41', kind: 'undeployed', at: 90 }] },
  });
  assert.equal(paused.paused_reason, '等月底对账');
  assert.equal(paused.next_step.length, 120);
  assert.equal('mainline' in paused, false, '做完的主线 Covey 不带事实');
  assert.deepEqual(Object.keys(plain), ['id', 'title', 'note', 'items', 'topics', 'state', 'at']);
  assert.deepEqual(odd.mainline, { running: 0, last_at: 0, stall_at: 0, leftovers: [] });
  const many = S.actionsOf([{ id: 'a1', title: '主线', state: 'open', track: 'mainline',
    mainline: { running: 0, last_at: 1, stall_at: 2, leftovers: Array.from({ length: 40 }, (_, i) => ({ topic: `k${i}`, kind: 'undeployed', at: i })) } }]);
  assert.equal(many[0].mainline.leftovers.length, S.MAINLINE_LEFT_KEPT);
});
