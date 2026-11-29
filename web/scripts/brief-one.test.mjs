// 专项页的一页简报（T971 第二期，client/src/cv/briefOne.ts）：按持球方分块、块里卡得越久越靠前、头部小标、
// 自动那行不露条目编号、复盘条的数。跑：npm run test:briefone
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as B from '../client/src/cv/briefData.ts';
import * as O from '../client/src/cv/briefOne.ts';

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
  assert.match(src, /to=\{`\$\{base\}\/report`\}>时间轴 ›/u);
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
