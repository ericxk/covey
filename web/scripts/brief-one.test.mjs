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
    ['stopped', '已停住，待决定继续或结束', 'k27'],
    ['topic', '要你定：按周还是按月？', 'k31'],
  ]);
  assert.equal(o.you[0].where, '动作「新模型上线」');
  assert.deepEqual([o.hold, o.holdWords], ['you', '等你 3']);
});

test('在负责人手上：动作的话题都结束了、条目没满足（待核对），挂多久从最后一个话题结束算；没人在跑也没收尾也算一件', () => {
  const ts = [topic('k18', 18, 'done', { updated_at: NOW - 31 * H })];
  const o = build({ checklist: [item('c7', { topic: 'k18' })], actions: [action('a5', { title: '值守接回', items: ['c7'], topics: ['k18'] })] }, ts);
  assert.deepEqual(o.lead.map((r) => [r.what, r.since]), [['「值守接回」话题已结束，待负责人核对', NOW - 31 * H]]);
  assert.deepEqual([o.hold, o.holdWords], ['lead', '待核对 1']);
  const idle = build({ checklist: [item('c1')], actions: [action('a1', { items: ['c1'] })] }, [topic('k1', 1, 'done')]);
  assert.deepEqual(idle.lead.map((r) => [r.key, r.what]), [['stall', '没有在做的话题，也未收尾']]);
});

test('在跑：比自己平均慢很多的（这一步 ≥ 平均每步 3 倍且 ≥ 10 分钟）排前、标出来；其余按编号大的在前', () => {
  const ts = [
    topic('k31', 31, 'running'),
    topic('k32', 32, 'running', { progress: { slow_step: { number: 4, since: NOW - 2760, seconds: 2760, usual: 300 } } }),
    topic('k33', 33, 'running', { progress: { slow_step: { number: 2, since: NOW - 400, seconds: 400, usual: 100 } } }),  // 不到 10 分钟：不算
  ];
  const o = build({}, ts);
  assert.deepEqual(o.run.map((r) => [r.topic.number, r.slow]), [[32, true], [33, false], [31, false]]);
  assert.deepEqual([o.hold, o.holdWords], ['run', '3 在做']);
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
  assert.match(src, /最长等待/u);
  assert.match(src, /个比平时慢/u);
  // 手机上这个入口叫「子话题与文件」（和页头 ⋯ 面板里同一处），电脑窄屏照旧
  assert.match(src, /to=\{`\$\{base\}\/rail`\}>\{desktop \? '规矩、资料和文件 ›' : '子话题与文件 ›'\}/u);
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
  // 在你手上、在负责人手上、在跑：是 0 就不画卡片（顶上那行有数）；手机上要你处理的是摘要下面的行动卡，不再另起一块写一遍数
  assert.match(src, /\{o\.you\.length \? \(desktop\s*\? <Block title="等你处理"[\s\S]*?: <section className="bo-you" aria-label="要你处理">/u);
  assert.match(src, /\{o\.lead\.length \? <Block title="待负责人核对"/u);
  assert.match(src, /\{o\.run\.length \? <Block title="在做"/u);
  assert.doesNotMatch(src, /bo-band/u);
});

test('停住了跟看板走：开着看板时只认 board=stopped（几天前停过、看板已不挂的不算在你手上），没开看板时只取三天内的', () => {
  // 用户 11-29 看到一个专项「等你 20」：一轮失败、中断过的话题状态一直是停住，几天前的全被算成在你手上
  const D = 86400;
  const ts = [
    topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }),            // 看板放下了（看过 12 小时、点了不管了、负责人接手的成员）
    topic('k2', 2, 'stopped', { board: 'cancelled', updated_at: NOW - 2 * H }),   // 看板上记成别的
    topic('k3', 3, 'stopped', { board: 'stopped', updated_at: NOW - 4 * D }),     // 看板上还挂着：再久也算
    topic('k4', 4, 'stopped', { updated_at: NOW - 2 * D }),                       // 没开看板：三天内算
    topic('k5', 5, 'stopped', { updated_at: NOW - 4 * D }),                       // 没开看板：三天前的不算
    topic('k6', 6, 'done', { tone: undefined, state: '空闲', latest_status: 'failed', updated_at: NOW - H }), // 无 board 老数据：三天内最新轮失败算停住
  ];
  const o = build({}, ts);
  assert.deepEqual(o.you.map((r) => [r.kind, r.topic?.key]), [['stopped', 'k3'], ['stopped', 'k4'], ['stopped', 'k6']]);
  assert.equal(o.holdWords, '等你 3');
  const none = build({}, [topic('k1', 1, 'stopped', { board: '', updated_at: NOW - 5 * D }), topic('k2', 2, 'running', { board: 'running' })]);
  assert.deepEqual([none.you.length, none.hold, none.holdWords], [0, 'run', '1 在做']);
});

test('状态词和侧栏一个口径：看板已不挂的旧停住写“已停止”，看板上挂着的写“停住了”', () => {
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: '' })), '已停止');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped', { board: 'stopped' })), '停住了');
  assert.equal(B.toneWordOf(topic('k1', 1, 'stopped')), '停住了');
  const line = B.autoLine('next', [], [topic('k9', 9, 'stopped', { board: '', updated_at: NOW - 3 * H })], new Set(), NOW);
  assert.match(line, /T9 .*已停止/u);
  assert.doesNotMatch(line, /停住了/u);
});

// 话题之间的联系（用户 11-29 选的：行内标因果 + 点话题看上下游 + 竖向脉络）。条目名故意不带编号，好查界面上不露 c1、a1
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

test('行内因果：前置齐没齐、挡住后面几项，一句人话；没有先后关系、都做完了的不写；在跑的话题前置没齐说“未满足”', () => {
  const b = linked();
  assert.equal(K.hintOf(b, ['c2']), '等待「选池子」做完 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c2'], true), '前置「选池子」未满足 · 挡住后面 2 项');
  assert.equal(K.hintOf(b, ['c3']), '等待「压测」做完');
  assert.equal(K.hintOf(b, ['c1']), '做完将解锁「压测」');
  assert.equal(K.hintOf(b, ['c5']), '');                                       // 没有先后关系：不硬写
  assert.equal(K.hintOf(linked({ c1: 'done' }), ['c2']), '前置已齐 · 挡住后面 2 项');
  assert.equal(K.hintOf(linked({ c1: 'done', c2: 'done' }), ['c2']), '');     // 做完了不再提醒
  assert.equal(K.topicHint(b, 'k2', true), '前置「选池子」未满足 · 挡住后面 2 项');
  const [a1, a2] = b.actions;
  assert.equal(K.actionHint(b, a1), '挡住后面 2 项');                          // 动作里的 c1→c2 不算，只算动作外的 c3、c4
  assert.equal(K.actionHint(b, a2), '等待「压测」做完');
  for (const h of [K.hintOf(b, ['c2']), K.topicHint(b, 'k2'), K.actionHint(b, a1), K.actionHint(b, a2)]) assert.doesNotMatch(h, NO_IDS);
});

test('上下游抽屉：话题看它交付的条目，上游前置 → 当前交付 → 下游解锁，再往前往后还有几项；关联话题带上；条目也能单看', () => {
  const b = linked();
  const f = K.flowOf(b, { topic: 'k2' });
  assert.equal(f.topic?.key, 'k2');
  assert.deepEqual(f.self.map((x) => x.name), ['压测']);
  assert.deepEqual(f.up.map((x) => [x.name, x.word, x.topics.map((t) => t.number)]), [['选池子', '未完成', [1]]]);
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
  // 手机上抽屉是标准底部面板（sheet），脉络是按状态分组的列表（PhoneFlow）
  assert.match(page, /<FlowDrawer b=\{b\} focus=\{focus\} onPick=\{setFocus\} onClose=\{close\} sheet=\{!desktop\} \/>/u);
  assert.match(page, /: <PhoneFlow b=\{b\} onPick=\{setFocus\} \/>/u);
  assert.match(page, /plainPreview\(reply\?\.body \? firstParagraph\(reply\.body\) : lead\.latest\)/u);
  assert.match(page, /className="bo-why"/u);
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  assert.match(flow, /e\.key === 'Escape'/u);
  assert.match(flow, /className="bf-scrim" onClick=\{onClose\}/u);
  assert.match(flow, />打开话题<\/Link>/u);
  assert.match(flow, /<h4>前置依赖<\/h4>[\s\S]*<h4>当前目标<\/h4>[\s\S]*<h4>后续影响<\/h4>/u);
  assert.doesNotMatch(flow, /GBOX|graphOf/u);
  // 压暗的条目底色不透明（盖住后面的连线），只淡化字和边框（用户看到压暗的条目透出后面的线）
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  assert.match(css, /\.cv \.fd-card\.dim>\*,\.cv \.fm-card\.dim>\*,\.cv \.fm-pill\.dim>\*,\.cv \.fd-chip\.dim>\*\{opacity:\.35\}/u);
  assert.doesNotMatch(css, /\.(?:fd-card|fm-card|fm-pill|fd-chip)\.dim\{[^}]*opacity/u);
  // 抽屉、脉络、行内灰字里给人看的字不拼条目 id（只用 name、title、T 号）
  assert.doesNotMatch(flow, /\{(?:it|x|e)\.id\}<|>\{id\}</u);
});

// 脉络 D 前沿优先 + 全景 B（用户 11-29 定；算法照 T1003 样张）
function shaped(list, actions = [], tps = []) {
  const ts = [...tps, { ...topic('lead', 0, 'done'), kind: 'lead' }];
  const p = { key: 'p1', goal: '', checklist: list, actions };
  return B.briefOf(p, { topics: ts, questions: [] }, NOW);
}
const it = (id, needs = [], extra = {}) => item(id, { title: `名${id}`, needs, ...extra });

test('传递约简：c25 依赖 c22、c23、c24、c26、c27，而 c23→c24→c26→c27 已经连着：只剩 c27→c25 和 c22→c25', () => {
  const b = shaped([it('c22'), it('c23'), it('c24', ['c23']), it('c26', ['c24']), it('c27', ['c26']), it('c25', ['c22', 'c23', 'c24', 'c26', 'c27'])]);
  const into25 = K.reducedEdges(b).filter((e) => e.to === 'c25').map((e) => e.from).sort();
  assert.deepEqual(into25, ['c22', 'c27']);
  assert.equal(K.reducedEdges(b).length, 5);  // c23→c24、c24→c26、c26→c27、c27→c25、c22→c25
});

test('前沿三分：Trae 形态（1 项做完 + 4 项串行）前沿 1、接下来 1、再往后 2；全部做完时前沿为空', () => {
  const b = shaped([it('c1', [], { state: 'done' }), it('c2', ['c1']), it('c3', ['c2']), it('c4', ['c3']), it('c5', ['c4'])]);
  assert.deepEqual(K.frontierOf(b), { front: ['c2'], next: ['c3'], later: ['c4', 'c5'] });
  const all = shaped([it('c1', [], { state: 'done' }), it('c2', ['c1'], { state: 'done' })]);
  assert.deepEqual(K.frontierOf(all), { front: [], next: [], later: [] });
});

test('条目状态：卡住、等你、在跑、在等前置、待核对、可以开始、做完、不做了', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done')];
  const b = shaped([
    it('c1', [], { state: 'blocked' }), it('c2', [], { waiting_on: 'owner', gap: '等主人定' }), it('c3', [], { topic: 'k1' }),
    it('c4', ['c9']), it('c5', [], { topic: 'k2' }), it('c6'), it('c7', [], { state: 'done' }), it('c8', [], { state: 'dropped' }), it('c9'),
  ], [], ts);
  assert.deepEqual(['c1', 'c2', 'c3', 'c4', 'c5', 'c6', 'c7', 'c8'].map((c) => K.itemState(b, c)), ['stop', 'wait', 'run', 'later', 'check', 'ready', 'done', 'gone']);
  assert.deepEqual(['c1', 'c4', 'c6'].map((c) => K.STATE_WORD[K.itemState(b, c)]), ['卡住', '等待前置', '可开始']);
});

test('关系一句：前置齐没齐、做完解锁谁或挡住后面几项；没有前置写没有前置；只写条目名，不露编号', () => {
  const b = shaped([it('c1'), it('c2', [], { state: 'done' }), it('c3', ['c1', 'c2']), it('c4', ['c3']), it('c5', ['c3']), it('c6', ['c2'])]);
  assert.equal(K.relLine(b, 'c3'), '在等「名c1」 · 挡住后面 2 项');
  assert.equal(K.relLine(b, 'c6'), '前置 1 项已齐');
  assert.equal(K.relLine(b, 'c1'), '没有前置 · 做完解锁「名c3」');
  const plain = shaped([item('c1', { title: '', criterion: '选定池子' }), item('c2', { title: '', criterion: '压测', needs: ['c1'] })]);
  for (const c of ['c1', 'c2']) assert.doesNotMatch(K.relLine(plain, c), /\b[ca]\d+\b/u);
});

test('做完的顺序：按 done_at；没有 done_at 的按深度、再按编号，不报错', () => {
  const b = shaped([it('c1', [], { state: 'done', done_at: NOW - 100 }), it('c2', [], { state: 'done', done_at: NOW - 900 }), it('c3', ['c1'], { state: 'done' }), it('c4', [], { state: 'done' })]);
  const o = K.doneOrder(b);
  assert.deepEqual(o.slice(0, 2), ['c2', 'c1']);
  assert.deepEqual(new Set(o), new Set(['c1', 'c2', 'c3', 'c4']));
  assert.deepEqual(K.doneOrder(shaped([it('c4', [], { state: 'done' }), it('c3', ['c4'], { state: 'done' })])), ['c4', 'c3']);
});

test('全景的串行段：约简后 1→1→1 的链并成一段（同一行 → 连着），分叉处另起；段内的线不画；没有先后的单列、没做完的在前', () => {
  const b = shaped([it('c1'), it('c2', ['c1']), it('c3', ['c2']), it('c4', ['c3']), it('c5', ['c3']), it('c6', [], { state: 'done' }), it('c7')]);
  const m = K.chainSegments(b);
  assert.deepEqual(m.rows, [[['c1', 'c2', 'c3']], [['c4'], ['c5']]]);
  assert.deepEqual(m.edges.map((e) => `${e.from}>${e.to}`).sort(), ['c3>c4', 'c3>c5']);
  assert.deepEqual(m.loose, ['c7', 'c6']);
  const red = K.chainSegments(shaped([it('c1'), it('c2', ['c1']), it('c3', ['c1', 'c2'])]));
  assert.deepEqual([red.rows, red.removed], [[[['c1', 'c2', 'c3']]], 1]);
});

test('条目名兜底：有短标题用短标题；没有时截到完成标准的第一个标点，超过 16 字截成 15 字加省略号', () => {
  assert.equal(B.itemName({ title: '选池子', criterion: '很长的完成标准' }), '选池子');
  assert.equal(B.itemName({ title: '  ', criterion: '建服务元信息硬约定（P1-M）：确认平台写入方式' }), '建服务元信息硬约定');
  assert.equal(B.itemName({ criterion: 'P0-1 PD 池提速：RDMA 按 P 并发批量探针' }), 'P0-1 PD 池提速');
  assert.equal(B.itemName({ criterion: '一二三四五六七八九十一二三四五六七八九十，后面' }), '一二三四五六七八九十一二三四五…');
  assert.equal(B.itemName({ criterion: '短的' }), '短的');
  assert.equal(B.itemTitled({ title: '有' }), true);
  // 前沿卡片、抽屉里拿得到完整完成标准；缺口里的编号换成条目名
  const b = shaped([item('c1', { title: '', criterion: '建服务元信息硬约定（P1-M）：确认平台写入方式' }), item('c2', { title: '', criterion: '压测', needs: ['c1'], gap: '等 c1 先定' })]);
  assert.deepEqual([K.flowItem(b, 'c1').titled, K.flowItem(b, 'c1').criterion], [false, '建服务元信息硬约定（P1-M）：确认平台写入方式']);
  assert.equal(K.flowItem(b, 'c2').gap, '等 「建服务元信息硬约定」 先定');
});

test('页面：脉络默认前沿（做完小点轨 + 全景 › + 前沿卡片 + 接下来 + 再往后），一键切全景（‹ 回到前沿），只记页面状态；两种共用抽屉和悬停主线', () => {
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  assert.match(flow, /export const FrontierView: React\.FC/u);
  assert.match(flow, /export const CompactMap: React\.FC/u);
  assert.match(flow, /const \[pan, setPan\] = useState<boolean>\(false\);/u);
  assert.match(flow, /pan \? <CompactMap \{\.\.\.props\} onBack=\{\(\) => setPan\(false\)\} \/> : <FrontierView \{\.\.\.props\} onPan=\{\(\) => setPan\(true\)\} \/>/u);
  for (const w of ['<StateIcon k="done" size={12} /> 做完 {done.length}/{b.ctx.items.size}', '>全部依赖 ›</button>', '当前重点 · {front.length} 项', '↓ 接下来', '后续 {fr.later.length} 项', '‹ 返回重点', '完成标准：']) assert.ok(flow.includes(w), w);
  assert.equal((flow.match(/useChain\(b, picked\)/gu) || []).length, 2);
  assert.doesNotMatch(flow, /useNavigate|searchParams|location\.search/u);  // 全景不进地址
  assert.doesNotMatch(flow, /第 \$\{l\.depth \+ 1\} 步|flowMap\(/u);       // 不再有「第 N 步」独占行
  const css = readFileSync(join(CV, 'briefone.css'), 'utf8');
  for (const v of ['#', 'rgb(']) assert.ok(!css.slice(css.indexOf('/* 脉络：D 前沿优先'), css.indexOf('/* 上下游抽屉 */')).includes(v), `脉络样式只用主题变量：${v}`);
});

test('脉络全部依赖连通子图与 ALAP 靠右阶段列（真实 17 条拓扑）：活跃子图前置、6 条已完成独立子图归入历史折叠、5 条直接前置贴紧终审不跨列', () => {
  const b = shaped([
    // 6 条已完成历史独立子图
    it('c1', [], { state: 'done' }),
    it('c2', [], { state: 'done' }),
    it('c3', [], { state: 'done' }),
    it('c4', ['c1', 'c2', 'c3'], { state: 'done' }),
    it('c5', ['c1'], { state: 'done' }),
    it('c6', ['c2', 'c3', 'c4'], { state: 'done' }),
    // 8 条活跃依赖子图（主链 c9->c13->c14->c7 + 4 条直接汇入 c7，含 3 条已满足前置与 1 条未完成前置）
    it('c9', [], { state: 'done' }),
    it('c12', [], { state: 'done' }),
    it('c13', ['c9']),
    it('c14', ['c13']),
    it('c15', [], { state: 'done' }),
    it('c16', [], { state: 'done' }),
    it('c17', []),
    it('c7', ['c12', 'c13', 'c14', 'c15', 'c16', 'c17']),
    // 3 条无先后已完成项
    it('c8', [], { state: 'done' }),
    it('c10', [], { state: 'done' }),
    it('c11', [], { state: 'done' }),
  ]);
  const fg = K.flowComponents(b);
  assert.equal(fg.active.length, 1);
  assert.equal(fg.done.length, 1);
  assert.equal(fg.doneItemCount, 6);
  assert.deepEqual(fg.looseActive, []);
  assert.deepEqual(fg.looseDone, ['c8', 'c10', 'c11']);
  // 活跃子图按 ALAP 分 4 列：c9 | c13 | [未完成 c14/c17 在前，已满足 c12/c15/c16 在后] | c7
  const cols = fg.active[0].columns;
  assert.equal(cols.length, 4);
  assert.deepEqual(cols[0], ['c9']);
  assert.deepEqual(cols[1], ['c13']);
  assert.deepEqual(cols[2].slice(0, 2), ['c14', 'c17']);
  assert.deepEqual(cols[2].slice(2).sort(), ['c12', 'c15', 'c16']);
  assert.deepEqual(cols[3], ['c7']);
  // 活跃子图全部边跨度均为 1（零跨列飞线）
  const colOf = new Map();
  cols.forEach((col, i) => col.forEach((id) => colOf.set(id, i)));
  for (const e of fg.active[0].edges) {
    assert.equal(colOf.get(e.to) - colOf.get(e.from), 1, `边 ${e.from}->${e.to} 不应跨列`);
  }
});

/* ---------- 手机端重构第 3 批：简报的手机样子 ---------- */
test('手机脉络按状态分组：等你、卡住、在做、待核对、可开始、等待前置、做完、不做了；空的组不出现，做完的最近做完在上', () => {
  const ts = [topic('k1', 1, 'running'), topic('k2', 2, 'done')];
  const b = shaped([
    it('c1', [], { state: 'blocked' }), it('c2', [], { waiting_on: 'owner', gap: '等主人定' }), it('c3', [], { topic: 'k1' }),
    it('c5', [], { topic: 'k2' }), it('c6'), it('c7', [], { state: 'done', done_at: NOW - 900 }), it('c8', [], { state: 'done', done_at: NOW - 100 }),
  ], [], ts);
  const g = O.flowGroups(b);
  assert.deepEqual(g.map((x) => x.state), ['wait', 'stop', 'run', 'check', 'ready', 'done']);
  assert.deepEqual(g.find((x) => x.state === 'done').ids, ['c8', 'c7'], '最近做完的在上');
  assert.equal(g.reduce((n, x) => n + x.ids.length, 0), 7, '每个条目只在一组里');
});

test('手机简报页：摘要只数一次（不再三次“等你 1”），要你处理的是行动卡；脉络不画小圆点、不靠悬停，上下游是底部面板', () => {
  const page = readFileSync(join(CV, 'ProjectBriefOne.tsx'), 'utf8');
  assert.match(page, /const Summary: React\.FC/u);
  assert.match(page, /line\('待负责人核对', <span/u, '收起的那一行不再写数（摘要里有）');
  const flow = readFileSync(join(CV, 'BriefFlow.tsx'), 'utf8');
  const phone = flow.slice(flow.indexOf('export const PhoneFlow'), flow.indexOf('/* ---- 上下游抽屉 ---- */'));
  assert.ok(phone.length > 200);
  assert.doesNotMatch(phone, /fd-dot|onMouseEnter|hoverOf/u);
  assert.match(phone, /className="pf-it" onClick=\{\(\) => onPick\(\{ item: id \}\)\}/u);
  assert.match(flow, /<Sheet open onClose=\{onClose\} title=\{title\} className="bf-sheet">/u);
  const css = readFileSync(join(CV, 'm', 'project-brief.css'), 'utf8');
  assert.match(css, /\.cv\.m \.pf-it\{[^}]*min-height:48px/u, '脉络每行至少 48px');
  assert.match(css, /\.cv\.m \.pf-gh\{[^}]*min-height:48px/u);
});
