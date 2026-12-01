// 大厅实验版「席位台」（T1086，docs/ui.md U32）的纯函数：席位、收件箱、上次看到之后、只看管家。跑：npm run test:room-lab
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ageWords, catchUpOf, inboxOf, seatsOf } from '../client/src/cv/roomLab.ts';
import { onlyButler } from '../client/src/cv/room.ts';

const topic = (key, extra = {}) => ({ key, number: null, title: key, kind: 'topic', project_key: null, state: 'idle', unseen: false, updated_at: 0, latest: '', tone: 'idle', ...extra });
const project = (key, extra = {}) => ({ key, title: key, goal: '', status: '在做', status_reason: '', lead_topic_key: `lead-${key}`, started_at: 1, topic_keys: [], memory: [], library: [], updated_at: 1, counts: { topics: 0, waiting: 0, running: 0 }, ...extra });
const ask = (topic_key, text, n = 1, asked_at = 100) => ({ token: `q-${topic_key}`, topic_key, turn_key: null, state: 'open', answer: null, asked_at, questions: Array.from({ length: n }, (_, i) => ({ id: `q${i}`, header: '题', question: i ? `第 ${i + 1} 题` : text, options: [] })) });

const snap = {
  synced_at: null, butler_key: 'B',
  projects: [project('infer', { title: '推理服务部署', started_at: 5 }), project('trae', { title: '数据管线', started_at: 3, status: '等你' }), project('mem', { title: '记忆', status: '停住', status_reason: '负责人已停止', started_at: 9 }), project('gone', { status: '做完' })],
  topics: [
    topic('B', { kind: 'butler', state: 'running', latest: '**放到 T1069 里做。**' }),
    topic('lead-infer', { kind: 'lead', latest: '21/21 台已全部升满\n后面的细节' }),
    topic('lead-trae', { kind: 'lead' }),
    topic('lead-mem', { kind: 'lead' }),
    topic('t1', { number: 1068, title: '上线看板', project_key: 'infer', tone: 'running', running: { step_label: '跑测试', step_kind: '', plan_doing: '第 2/5 步：合 MR', plan_done: 1, plan_total: 5, started_at: 1 } }),
    topic('t2', { number: 1064, title: '建池过灰', project_key: 'infer', tone: 'stopped', latest: '续接被拦' }),
    topic('t3', { number: 1042, title: '降准入', project_key: 'infer', tone: 'result', unseen: true }),
    topic('t4', { number: 1000, title: '老话题', project_key: 'infer', tone: 'done' }),
    topic('t5', { number: 1069, title: '修误拦', tone: 'running' }),
    topic('t6', { number: 1066, title: '信宇 skills', tone: 'result' }),
  ],
  questions: [ask('lead-trae', '主攻哪一个瓶颈？', 2, 50), ask('t9', '不认识的话题', 1, 10), { ...ask('t2', '已答', 1, 60), state: 'answered' }],
};

test('席位：管家第一，负责人按专项建好的先后，做完的专项不在；位置不按状态重排', () => {
  const seats = seatsOf(snap, 'B');
  assert.deepEqual(seats.map((s) => s.name), ['管家', '数据管线', '推理服务部署', '记忆']);
  assert.equal(seats[0].tone, 'running');
  assert.equal(seats[0].now, '放到 T1069 里做。');
});

test('话题挂在派它的人下面：专项里的挂负责人，不在专项里的挂管家；要处理和在做的一行一个，有结果的收起，做完的不画', () => {
  const [butler, , infer] = seatsOf(snap, 'B');
  assert.deepEqual(butler.topics.map((t) => t.number), [1069]);
  assert.deepEqual(butler.results.map((t) => t.number), [1066]);
  assert.deepEqual(infer.topics.map((t) => [t.number, t.tone]), [[1064, 'stopped'], [1068, 'running']]);
  assert.equal(infer.topics[1].note, '第 2/5 步：合 MR');
  assert.deepEqual(infer.results.map((t) => t.number), [1042]);
  assert.deepEqual(infer.counts, { running: 1, waiting: 0, stopped: 1, result: 1 });
  assert.equal(infer.now, '21/21 台已全部升满');
});

test('负责人自己在问你：等你，带问题第一句和题数；停住的专项写原因、收成一行', () => {
  const seats = seatsOf(snap, 'B');
  const trae = seats.find((s) => s.project === 'trae');
  assert.equal(trae.tone, 'waiting');
  assert.deepEqual(trae.ask, { text: '主攻哪一个瓶颈？', count: 2 });
  const mem = seats.find((s) => s.project === 'mem');
  assert.equal(mem.tone, 'stopped');
  assert.equal(mem.dim, true);
  assert.equal(mem.now, '负责人已停止');
});

test('收件箱：开着的题，等得最久的在前；认不出是谁问的不画；答过的不在', () => {
  const box = inboxOf(snap, 'B');
  assert.deepEqual(box.map((x) => [x.who, x.kind, x.count]), [['数据管线 负责人', 'lead', 2]]);
  const more = inboxOf({ ...snap, questions: [...snap.questions, ask('t5', '要不要合', 1, 20)] }, 'B');
  assert.deepEqual(more.map((x) => x.topic), ['t5', 'lead-trae']);
  assert.equal(more[0].number, 1069);
});

test('等了多久', () => {
  assert.equal(ageWords(30), '不到 1 分钟');
  assert.equal(ageWords(5 * 60), '5 分钟');
  assert.equal(ageWords(6 * 3600 + 20), '6 小时');
  assert.equal(ageWords(26 * 3600), '1 天');
});

const row = (key, topic_key, room_at, extra = {}) => ({ key, topic_key, room_at, role: 'agent', seq: 0, status: 'done', body: '', job_id: null, started_at: null, ended_at: null, artifacts: [], ...extra });

test('上次看到之后：只数别人说的，负责人按名字、管家、话题结论；没有已读位置或没有新的就不画', () => {
  const rows = [row('a', 'B', 10), row('b', 'lead-infer', 20), row('c', 'lead-infer', 30), row('d', 't5', 40), row('e', 'B', 50, { role: 'owner' }), row('f', 'B', 60, { synth: 'project' })];
  const c = catchUpOf(rows, { key: 'a', at: 10 }, snap, 'B');
  assert.deepEqual(c, { since: 10, parts: ['推理服务部署 负责人 2 条', '话题结论 1 条'], total: 3 });
  assert.equal(catchUpOf(rows, null, snap, 'B'), null);
  assert.equal(catchUpOf(rows, { key: 'd', at: 60 }, snap, 'B'), null);
});

test('只看管家：管家的轮和不在专项里的话题；负责人、专项里的话题和专项进出不在，重新编号', () => {
  const rows = [row('a', 'B', 10), row('b', 'lead-infer', 20), row('c', 't1', 30), row('d', 't5', 40), row('e', 'lead-infer', 45, { synth: 'project' }), row('f', 't9', 50, { synth: 'sent', ref: 't2' })];
  assert.deepEqual(onlyButler(rows, snap, 'B').map((t) => [t.key, t.seq]), [['a', 1], ['d', 2]]);
});
