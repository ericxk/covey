// 专项页的一页简报（T971 第二期，client/src/cv/briefOne.ts）：按持球方分块、块里卡得越久越靠前、头部小标、
// 自动那行不露条目编号、复盘条的数。跑：npm run test:briefone
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as B from '../client/src/cv/briefData.ts';
import * as O from '../client/src/cv/briefOne.ts';
import * as K from '../client/src/cv/briefLinks.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const NOW = 1_800_000_000;
const H = 3600;
const topic = (key, number, tone, extra = {}) => ({
  key, number, title: `话题${number}`, kind: 'topic', project_key: 'p1', state: tone === 'running' ? '在做' : '做完', tone, unseen: false,
  updated_at: NOW - 600, harness: 'claude', model: '', latest: '', latest_role: 'agent', round: 1, started_at: NOW - 3600, context: null, running: null,
  progress: {}, ...extra,
});
const item = (id, extra = {}) => ({ id, criterion: `标准${id}`, title: `条目${id}`, topic: '', needs: [], evidence: '', gap: '', state: 'open', at: NOW - 20 * H, ...extra });
const action = (id, extra = {}) => ({ id, title: `动作${id}`, note: '', items: [], topics: [], state: 'open', at: NOW - 20 * H, ...extra });

function build(project, topics, questions = []) {
  const p = { key: 'p1', title: '专项', goal: '目标', status: '在做', status_reason: '', lead_topic_key: 'lead', started_at: NOW - 86400, topic_keys: topics.map((t) => t.key),
    memory: [], library: [], updated_at: NOW, counts: { topics: 0, waiting: 0, running: 0 }, ...project };
  const snap = { topics: [...topics, { ...topic('lead', 0, 'done'), kind: 'lead' }], questions, projects: [p] };
  const b = B.briefOf(p, snap, NOW);
  return O.oneBrief(b, p, snap, NOW);
}

test('在你手上：负责人标的等你（挂一个话题就带去那个话题）、话题的题、停住的话题，等得久的在前', () => {
  const ts = [topic('k24', 24, 'done'), topic('k27', 27, 'stopped', { updated_at: NOW - 2 * H }), topic('k31', 31, 'waiting')];
  const o = build({
    checklist: [item('c3', { waiting_on: 'owner', gap: '去 T24 定先上哪个池', topics: ['T24'], waiting_since: NOW - 3 * H })],
    actions: [action('a3', { title: '新模型上线', items: ['c3'], topics: ['k24'] })],
  }, ts, [{ token: 'q31', topic_key: 'k31', state: 'open', asked_at: NOW - H, questions: [{ id: 'a', question: '按周还是按月？' }] }]);
  assert.deepEqual(o.you.map((r) => [r.kind, r.what, r.topic?.key]), [
    ['item', '去 T24 定先上哪个池', 'k24'],
    ['stopped', '停住了，看一眼接着做还是放下', 'k27'],
    ['topic', '定一下：按周还是按月？', 'k31'],
  ]);
  assert.equal(o.you[0].where, '动作「新模型上线」');
  assert.deepEqual([o.hold, o.holdWords], ['you', '等你 3']);
});

test('在负责人手上：动作的话题都结束了、条目没满足（待核对），挂多久从最后一个话题结束算；没人在跑也没收尾也算一件', () => {
  const ts = [topic('k18', 18, 'done', { updated_at: NOW - 31 * H })];
  const o = build({ checklist: [item('c7', { topic: 'k18' })], actions: [action('a5', { title: '值守接回', items: ['c7'], topics: ['k18'] })] }, ts);
  assert.deepEqual(o.lead.map((r) => [r.what, r.since]), [['「值守接回」话题都做完了，等负责人核对收口', NOW - 31 * H]]);
  assert.deepEqual([o.hold, o.holdWords], ['lead', '待核对 1']);
  const idle = build({ checklist: [item('c1')], actions: [action('a1', { items: ['c1'] })] }, [topic('k1', 1, 'done')]);
  assert.deepEqual(idle.lead.map((r) => [r.key, r.what]), [['stall', '没有话题在跑，也没收尾']]);
});

test('在跑：比自己平均慢很多的（这一步 ≥ 平均每步 3 倍且 ≥ 10 分钟）排前、标出来；其余按编号大的在前', () => {
  const ts = [
    topic('k31', 31, 'running'),
    topic('k32', 32, 'running', { progress: { slow_step: { number: 4, since: NOW - 2760, seconds: 2760, usual: 300 } } }),
    topic('k33', 33, 'running', { progress: { slow_step: { number: 2, since: NOW - 400, seconds: 400, usual: 100 } } }),  // 不到 10 分钟：不算
  ];
  const o = build({}, ts);
  assert.deepEqual(o.run.map((r) => [r.topic.number, r.slow]), [[32, true], [33, false], [31, false]]);
  assert.deepEqual([o.hold, o.holdWords], ['run', '3 在跑']);
});

test('进展：没做完的按 等你 → 待核对 → 在做 → 将要做 排，做完的另放', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done'), topic('k3', 3, 'done')];
  const o = build({
    checklist: [item('c1', { topic: 'k1' }), item('c2', { topic: 'k2', state: 'done', evidence: '有' }), item('c3', { topic: 'k3' }), item('c4', { waiting_on: 'owner', gap: '定一下' }), item('c5')],
    actions: [action('a1', { items: ['c1'], topics: ['k1'] }), action('a2', { items: ['c2'], topics: ['k2'] }), action('a3', { items: ['c3'], topics: ['k3'] }),
      action('a4', { items: ['c4'] }), action('a5', { items: ['c5'] })],
  }, ts);
  assert.deepEqual(o.open.map((v) => [v.action.id, v.state]), [['a4', 'owner'], ['a3', 'check'], ['a1', 'doing'], ['a5', 'next']]);
  assert.deepEqual(o.done.map((v) => v.action.id), ['a2']);
});

test('等了多久写到分钟，自动那行的条目编号换成条目名，复盘取等你最久的三次', () => {
  assert.deepEqual([O.waited(30), O.waited(11400), O.waited(3600), O.waited(86400 + 7 * 3600)], ['刚刚', '3 小时 10 分', '1 小时', '1 天 7 小时']);
  assert.equal(O.named('还没满足 c3、c7', [{ id: 'c3', title: '选池子', criterion: 'x' }, { id: 'c7', criterion: '值守接回' }]), '还没满足 「选池子」、「值守接回」');
  const lane = (label, lead, waits) => ({ label, lead, waits: waits.map(([s, e]) => ({ s, e, open: false })) });
  const r = O.retroOf({ lanes: [lane('T24', false, [[0, 35 * H], [0, H]]), lane('负责人', true, [[0, 8 * H]])], questions: [1, 2, 3], leadAnswered: 1, reworks: [1, 2] });
  assert.deepEqual([r.asked, r.byLead, r.rework, r.longest.map((x) => [x.who, x.sec])], [3, 1, 2, [['T24', 35 * H], ['负责人', 8 * H], ['T24', H]]]);
  assert.equal(O.retroOf(null), null);
});

test('页面：电脑右栏的负责人小面板能直接发（useSay），手机把在负责人手上、在跑收成一行，页尾有和负责人说、规矩资料文件的入口', () => {
  const src = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.match(src, /const say = useSay\(lead\.key\)/u);
  assert.match(src, /say\(text, lastSeq\)/u);
  assert.match(src, /最久挂了/u);
  assert.match(src, /个比平时慢/u);
  assert.match(src, /to=\{`\$\{base\}\/rail`\}>规矩、资料和文件 ›/u);
  // 复盘 · 时间轴直接在简报主栏里、进展下面（电脑上右栏负责人面板一路跟着），只画一处，时间用简报的 30 秒一跳；
  // 手机上和负责人说、规矩和文件的入口在进展和时间轴之间
  assert.equal((src.match(/<ProjectTimeline /gu) || []).length, 1);
  assert.match(src, /<ProjectTimeline p=\{p\} topics=\{topics\} lead=\{lead\} rep=\{rep\} now=\{now\} \/>/u);
  assert.ok(src.indexOf('<section className="bo-blk prog">') < src.indexOf('className="bo-foot"'));
  assert.ok(src.indexOf('className="bo-foot"') < src.indexOf('<ProjectTimeline '));
  assert.ok(src.indexOf('<ProjectTimeline ') < src.indexOf('<LeadPanel '));
  // 列表 / 脉络记住上次选的（默认列表）
  assert.match(src, /useState<'list' \| 'flow'>\(\(\) => \(pref\('bo\.view', 'list'\) === 'flow' \? 'flow' : 'list'\)\)/u);
  assert.match(src, /setPref\('bo\.view', v\)/u);
  assert.doesNotMatch(src, /RetroStrip|\/report`/u);
  // 在你手上、在负责人手上、在跑：是 0 就不画卡片（顶上那行有数）
  assert.match(src, /\{o\.you\.length \? <Block title="在你手上"/u);
  assert.match(src, /\{o\.lead\.length \? <Block title="在负责人手上"/u);
  assert.match(src, /\{o\.run\.length \? <Block title="在跑"/u);
  assert.doesNotMatch(src, /bo-band/u);
});

test('停住了跟看板走：开着看板时只认 board=stopped（几天前停过、看板已不挂的不算在你手上），没开看板时只取三天内的', () => {
  // 主人 11-29 看到一个专项「等你 20」：一轮失败、中断过的话题状态一直是停住，几天前的全被算成在你手上
  const D = 86400;
  const ts = [
    topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }),            // 看板放下了（看过 12 小时、点了不管了、负责人接手的成员）
    topic('k2', 2, 'stopped', { board: 'cancelled', updated_at: NOW - 2 * H }),   // 看板上记成别的
    topic('k3', 3, 'stopped', { board: 'stopped', updated_at: NOW - 4 * D }),     // 看板上还挂着：再久也算
    topic('k4', 4, 'stopped', { updated_at: NOW - 2 * D }),                       // 没开看板：三天内算
    topic('k5', 5, 'stopped', { updated_at: NOW - 4 * D }),                       // 没开看板：三天前的不算
    topic('k6', 6, 'done', { board: 'stopped', latest_status: 'failed', updated_at: NOW - H }),  // 看板说停住就算
  ];
  const o = build({}, ts);
  assert.deepEqual(o.you.map((r) => [r.kind, r.topic?.key]), [['stopped', 'k3'], ['stopped', 'k4'], ['stopped', 'k6']]);
  assert.equal(o.holdWords, '等你 3');
  const none = build({}, [topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }), topic('k2', 2, 'running', { board: 'running' })]);
  assert.deepEqual([none.you.length, none.hold, none.holdWords], [0, 'run', '1 在跑']);
});

test('状态词和侧栏一个口径：看板已不挂的旧停住写“已停止”，看板上挂着的写“停住了”', () => {
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: '' })), '已停止');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: 'stopped' })), '停住了');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped')), '停住了');
  const line = B.autoLine('next', [], [topic('k9', 9, 'stopped', { board: '', updated_at: NOW - 3 * H })], new Set(), NOW);
  assert.match(line, /T9 .*已停止/u);
  assert.doesNotMatch(line, /停住了/u);
});

// 话题之间的联系（主人 11-29 选的：行内标因果 + 点话题看上下游 + 竖向脉络）。条目名故意不带编号，好查界面上不露 c1、a1
const NAMES = { c1: '选池子', c2: '压测', c3: '上线', c4: '值守接回', c5: '写文档', c6: '甲', c7: '乙' };
function linked({ c1 = 'open', c2 = 'open' } = {}) {
  const ts = [topic('k1', 1, 'done'), topic('k2', 2, 'running'), topic('k3', 3, 'done'), topic('k5', 5, 'done')];
  const p = {
    key: 'p1', title: '专项', goal: '目标', status: '在做', status_reason: '', lead_topic_key: 'lead', started_at: NOW - 86400, topic_keys: ts.map((t) => t.key),
    memory: [], library: [], updated_at: NOW, counts: { topics: 0, waiting: 0, running: 0 },
    checklist: [
      item('c1', { title: NAMES.c1, topic: 'k1', state: c1 }),
      item('c2', { title: NAMES.c2, topic: 'k2', needs: ['c1'], state: c2 }),
      item('c3', { title: NAMES.c3, topic: 'k3', needs: ['c2'] }),
      item('c4', { title: NAMES.c4, needs: ['c2'], gap: '等压测出数' }),
      item('c5', { title: NAMES.c5, topic: 'k5' }),
      item('c6', { title: NAMES.c6, needs: ['c7'] }),
      item('c7', { title: NAMES.c7, needs: ['c6'] }),  // 成环：不死循环
    ],
    actions: [action('a1', { title: '部署', items: ['c1', 'c2'], topics: ['k1', 'k2'] }), action('a2', { title: '收尾', items: ['c3', 'c4', 'c5'], topics: ['k3', 'k5'] })],
  };
  const snap = { topics: [...ts, { ...topic('lead', 0, 'done'), kind: 'lead' }], questions: [], projects: [p] };
  return B.briefOf(p, snap, NOW);
}
const NO_IDS = /\b[ca]\d+\b/u;

test('行内因果：前置齐没齐、挡住后面几项，一句人话；没有先后关系、都做完了的不写；在跑的话题前置没齐说“还没满足”', () => {
  const b = linked();
  assert.equal(K.hintOf(b, ['c2']), '在等「选池子」完成后可开始 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c2'], true), '前置「选池子」还没满足 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c3']), '在等「压测」完成后可开始');
  assert.equal(K.hintOf(b, ['c1']), '做完将解锁「压测」');
  assert.equal(K.hintOf(b, ['c5']), '');                                       // 没有先后关系：不硬写
  assert.equal(K.hintOf(linked({ c1: 'done' }), ['c2']), '前置已齐 · 挡住后面 2 项');
  assert.equal(K.hintOf(linked({ c1: 'done', c2: 'done' }), ['c2']), '');     // 做完了不再提醒
  assert.equal(K.topicHint(b, 'k2', true), '前置「选池子」还没满足 · 挡住后面 2 项');
  const [a1, a2] = b.actions;
  assert.equal(K.actionHint(b, a1), '挡住后面 2 项');                          // 动作里的 c1→c2 不算，只算动作外的 c3、c4
  assert.equal(K.actionHint(b, a2), '在等「压测」完成后可开始');
  for (const h of [K.hintOf(b, ['c2']), K.topicHint(b, 'k2'), K.actionHint(b, a1), K.actionHint(b, a2)]) assert.doesNotMatch(h, NO_IDS);
});

test('上下游抽屉：话题看它交付的条目，上游前置 → 当前交付 → 下游解锁，再往前往后还有几项；关联话题带上；条目也能单看', () => {
  const b = linked();
  const f = K.flowOf(b, { topic: 'k2' });
  assert.equal(f.topic?.key, 'k2');
  assert.deepEqual(f.self.map((x) => x.name), ['压测']);
  assert.deepEqual(f.up.map((x) => [x.name, x.word, x.topics.map((t) => t.number)]), [['选池子', '没满足', [1]]]);
  assert.deepEqual(f.down.map((x) => x.name), ['上线', '值守接回']);
  assert.deepEqual([f.upMore, f.downMore], [0, 0]);
  assert.deepEqual(f.acts.map((a) => [a.title, a.word]), [['部署', '在做']]);
  const g = K.flowOf(b, { item: 'c3' });
  assert.deepEqual([g.item?.name, g.up.map((x) => x.name), g.upMore, g.down.length], ['上线', ['压测'], 1, 0]);   // 再往前还有 选池子
  const lone = K.flowOf(b, { topic: 'nope' });
  assert.deepEqual([lone.self.length, lone.up.length, lone.down.length], [0, 0, 0]);
});

test('竖向脉络：有先后的按深度一层一层（先做的在上），同层按动作先后；没先后的按动作归组放下面；成环不死循环；高亮整条主线', () => {
  const b = linked();
  const m = K.flowMap(b);
  assert.equal(m.linked, true);
  const at = (c) => m.layers.find((l) => l.ids.includes(c))?.depth;
  assert.deepEqual(['c1', 'c2', 'c3', 'c4'].map(at), [0, 1, 2, 2]);
  assert.deepEqual(m.layers.find((l) => l.depth === 2).ids.filter((c) => c === 'c3' || c === 'c4'), ['c3', 'c4']);  // 同层按动作、再按条目先后
  assert.ok(at('c6') !== undefined && at('c7') !== undefined);  // 成环的两项照样排进来
  assert.deepEqual(m.loose, [{ title: '收尾', ids: ['c5'] }]);
  const ch = K.chainOf(b, 'c2');
  assert.deepEqual([[...ch.up], [...ch.down].sort()], [['c1'], ['c3', 'c4']]);
  assert.deepEqual(['c1', 'c2', 'c3', 'c4', 'c5'].map((c) => K.onChain(ch, c)), [true, true, true, true, false]);
  assert.deepEqual(m.edges.filter((e) => K.edgeOnChain(ch, e)).map((e) => `${e.from}>${e.to}`).sort(), ['c1>c2', 'c2>c3', 'c2>c4']);
  // 一条先后关系都没有：只按动作分组，不画线
  const flat = build({ checklist: [item('c1', { title: '甲' }), item('c2', { title: '乙' })], actions: [action('a1', { title: '做事', items: ['c1', 'c2'] })] }, []);
  const p = { key: 'p1', checklist: [item('c1', { title: '甲' }), item('c2', { title: '乙' })], actions: [action('a1', { title: '做事', items: ['c1', 'c2'] })], goal: '' };
  const m2 = K.flowMap(B.briefOf(p, { topics: [], questions: [] }, NOW));
  assert.deepEqual([m2.linked, m2.layers.length, m2.loose], [false, 0, [{ title: '做事', ids: ['c1', 'c2'] }]]);
  assert.ok(flat);
});

test('负责人最近一句是干净的纯文本：去掉加粗星号、代码引号、标题和列表记号、链接；连字符下划线照旧', () => {
  assert.equal(O.plainPreview('**结论：两项都需要放长。** 已核对配置为 **`Antigravity · gemini-4-neon · low`*…'), '结论：两项都需要放长。 已核对配置为 Antigravity · gemini-4-neon · low…');
  assert.equal(O.plainPreview('## 进展\n- 部署 [llm-queue-gateway](https://x) 完成\n> 引用'), '进展 部署 llm-queue-gateway 完成 引用');
  assert.equal(O.plainPreview('改 harness_bridge/__init__.py 和 a_b'), '改 harness_bridge/__init__.py 和 a_b');
  assert.doesNotMatch(O.plainPreview('**a** *b* `c` ***d***'), /[*`]/u);
});

test('页面：进展有「列表 | 脉络」切换、默认列表；点 T 号和条目打开上下游抽屉（Esc、点外面关上，顶上「打开话题」）；右栏最近一句去 Markdown；脉络不再是横向拖动的大图', () => {
  const page = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.match(page, /pref\('bo\.view', 'list'\) === 'flow' \? 'flow' : 'list'/u);  // 默认列表，记住上次选的
  assert.match(page, />列表<\/button>[\s\S]*>脉络<\/button>/u);
  assert.match(page, /<FlowView b=\{b\} picked=/u);
  assert.match(page, /<FlowDrawer b=\{b\} focus=\{focus\} onPick=\{setFocus\} onClose=\{close\} \/>/u);
  assert.match(page, /plainPreview\(reply\?\.body \? firstParagraph\(reply\.body\) : lead\.latest\)/u);
  assert.match(page, /className="bo-why"/u);
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  assert.match(flow, /e\.key === 'Escape'/u);
  assert.match(flow, /className="bf-scrim" onClick=\{onClose\}/u);
  assert.match(flow, />打开话题<\/Link>/u);
  assert.match(flow, /<h4>上游前置<\/h4>[\s\S]*<h4>当前交付<\/h4>[\s\S]*<h4>下游解锁<\/h4>/u);
  assert.doesNotMatch(flow, /GBOX|graphOf|width=\{/u);
  // 压暗的条目底色不透明（盖住后面的连线），只淡化字和边框（主人看到压暗的条目透出后面的线）
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  assert.match(css, /\.cv \.bf-node\.dim>\*\{opacity:\.35\}/u);
  assert.doesNotMatch(css, /\.bf-node\.dim\{[^}]*opacity/u);
  // 抽屉、脉络、行内灰字里给人看的字不拼条目 id（只用 name、title、T 号）
  assert.doesNotMatch(flow, /\{(?:it|x|e)\.id\}<|>\{id\}</u);
});
