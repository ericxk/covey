// 跨专项转交回执：服务端 handedOf() 白名单透传与向后兼容、前端回执展示/去向 anchor 去重与 ?job=/?job_key= 轮次定位单测。
// 跑：npm run test:handover-cross-project
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import { handedOf, turnView } from '../server/modules/workbench/workbench.snapshot.ts';
import {
  buildRoom,
  ensureProjectChatPath,
  handoverGoes,
  onlyLead,
  resolveJobLocateTarget,
} from '../client/src/cv/room.ts';
import { groupTurns } from '../client/src/cv/collab.ts';
import { buildFeedRows, rowMatchesTarget } from '../client/src/cv/feedRows.ts';
import { hasDeepLink, isHlMatch, stripOneShotSearchParams } from '../client/src/cv/topicSlot.ts';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const CV = join(WEB, 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('服务端 handedOf()：白名单放行并规范化 6 个跨专项可选字段，拦截非法值并向后兼容旧快照', () => {
  const longSummary = '一二三四五六七八九十'.repeat(17); // 170 字
  const raw = [
    {
      key: 'lead-b',
      kind: 'lead',
      number: 0,
      title: '支付网关',
      project_key: 'proj-b',
      how: 'send',
      turn_state: 'done',
      state: '已回复',
      summary: '第一行结论\r\n第二行补充 ',
      turn_job_id: 456,
      turn_job_key: 'main-tok_456',
      anchor: '/projects/proj-b/chat?job=456',
    },
    {
      key: 'lead-wait',
      kind: 'lead',
      number: 0,
      title: '风控治理',
      project_key: 'proj-c',
      how: 'send',
      turn_state: 'waiting_user',
      state: '等你确认',
      summary: longSummary,
      turn_job_id: ' 789 ',
      turn_job_key: 'main-tok_789',
      anchor: '/projects/proj-c/chat?job_key=main-tok_789',
    },
    // 旧快照：缺 6 个可选字段，必须原样兼容且不吐多余键
    {
      key: 'lead-legacy',
      kind: 'lead',
      number: 0,
      title: '老专项',
      project_key: 'proj-old',
      how: 'send',
    },
    // 非法/注入值：6 个可选字段一律拦截
    {
      key: 'lead-dirty',
      kind: 'lead',
      number: 0,
      title: '脏数据测试',
      project_key: 'proj-bad',
      how: 'send',
      turn_state: 'unknown_state',
      state: '乱写的词',
      summary: '   ',
      turn_job_id: -5,
      turn_job_key: 'bad key with space',
      anchor: 'javascript:alert(1)',
    },
    {
      key: 'lead-evil-anchor',
      kind: 'lead',
      number: 0,
      title: '路径穿越测试',
      project_key: 'proj-bad2',
      how: 'send',
      turn_state: 'queued',
      state: '排队中',
      turn_job_id: '0012',
      anchor: '/projects/proj-bad2/../secret',
    },
    // 普通话题即使夹带这 6 个字段也不放行
    {
      key: 'topic-12',
      kind: 'topic',
      number: 12,
      title: '子话题',
      project_key: 'proj-b',
      how: 'start',
      turn_state: 'done',
      state: '已回复',
      summary: '不应出现在 topic 芯片',
      turn_job_id: 99,
      turn_job_key: 'k99',
      anchor: '/projects/proj-b/chat?job=99',
    },
  ];

  const got = handedOf(raw);
  assert.equal(got.length, 6);

  assert.deepEqual(got[0], {
    key: 'lead-b',
    kind: 'lead',
    number: 0,
    title: '支付网关',
    project_key: 'proj-b',
    how: 'send',
    turn_state: 'done',
    state: '已回复',
    summary: '第一行结论\n第二行补充',
    turn_job_id: '456',
    turn_job_key: 'main-tok_456',
    anchor: '/projects/proj-b/chat?job=456',
  });

  assert.equal(got[1].turn_state, 'waiting_user');
  assert.equal(got[1].state, '等你确认');
  assert.equal(got[1].turn_job_id, '789');
  assert.equal(got[1].turn_job_key, 'main-tok_789');
  assert.equal(got[1].anchor, '/projects/proj-c/chat?job_key=main-tok_789');
  assert.equal(Array.from(got[1].summary).length, 160, '超 160 字摘要须截断到 160 字');
  assert.ok(got[1].summary.endsWith('…'), '截断摘要末尾须补省略号');

  // 旧快照只保留原有 6 字段
  assert.deepEqual(got[2], {
    key: 'lead-legacy',
    kind: 'lead',
    number: 0,
    title: '老专项',
    project_key: 'proj-old',
    how: 'send',
  });
  assert.deepEqual(Object.keys(got[2]).sort(), ['how', 'key', 'kind', 'number', 'project_key', 'title']);

  // 非法字段全部丢弃
  assert.deepEqual(got[3], {
    key: 'lead-dirty',
    kind: 'lead',
    number: 0,
    title: '脏数据测试',
    project_key: 'proj-bad',
    how: 'send',
  });

  // 含 .. 路径穿越与前导零任务号被拒，合法枚举照常放行
  assert.deepEqual(got[4], {
    key: 'lead-evil-anchor',
    kind: 'lead',
    number: 0,
    title: '路径穿越测试',
    project_key: 'proj-bad2',
    how: 'send',
    turn_state: 'queued',
    state: '排队中',
  });

  // topic 忽略跨专项 6 字段
  assert.deepEqual(got[5], {
    key: 'topic-12',
    kind: 'topic',
    number: 12,
    title: '子话题',
    project_key: 'proj-b',
    how: 'start',
  });

  // 外链、双斜杠、非 /projects/、百分号编码穿越（%2e%2e / %2e / 非法 %ZZ）与跨专项错指均被拦截
  for (const badAnchor of [
    '//evil.com/projects/p',
    'https://evil.com/projects/p',
    '/topics/t1?job=1',
    '/projects/',
    '/projects/%2e%2e/chat?job=1',
    '/projects/%2E%2E/chat',
    '/projects/%2e/chat',
    '/projects/./chat',
    '/projects/%ZZ/chat',
    '/projects/other-proj/chat?job=1',
    '/projects/p%2Fsecret/chat',
  ]) {
    const [row] = handedOf([{ key: 'l', kind: 'lead', number: 0, title: 'x', project_key: 'p', how: 'send', anchor: badAnchor }]);
    assert.equal('anchor' in row, false, `非法 anchor ${badAnchor} 必须拦截`);
  }
  // 解码后与 project_key 严格一致的编码路径照常放行
  const [encodedOk] = handedOf([{ key: 'l', kind: 'lead', number: 0, title: 'x', project_key: 'proj-b', how: 'send', anchor: '/projects/proj%2Db/chat?job=456' }]);
  assert.equal(encodedOk.anchor, '/projects/proj%2Db/chat?job=456');

  // P2-2：turn_state 合法时强制按 HANDED_LEAD_STATE_WORDS 归一，杜绝状态码与状态词矛盾（如 done 配“排队中”）
  const [contradictory] = handedOf([{
    key: 'l-contra',
    kind: 'lead',
    number: 0,
    title: '状态归一',
    project_key: 'proj-b',
    how: 'send',
    turn_state: 'done',
    state: '排队中',
  }]);
  assert.equal(contradictory.turn_state, 'done');
  assert.equal(contradictory.state, '已回复', 'turn_state=done 时须强制归一为“已回复”');

  // turn_state 合法且缺 state 时自动补齐规范状态词；缺 turn_state 但 state 合法时保留 state
  const [phaseOnly, stateOnly] = handedOf([
    { key: 'l-p', kind: 'lead', number: 0, title: '仅状态码', project_key: 'proj-b', how: 'send', turn_state: 'running' },
    { key: 'l-s', kind: 'lead', number: 0, title: '仅状态词', project_key: 'proj-b', how: 'send', state: '等你确认' },
  ]);
  assert.equal(phaseOnly.turn_state, 'running');
  assert.equal(phaseOnly.state, '处理中');
  assert.equal('turn_state' in stateOnly, false);
  assert.equal(stateOnly.state, '等你确认');

  // turnView 端到端带出 handed
  const tv = turnView({
    key: 't1:5',
    seq: 5,
    role: 'event',
    status: 'done',
    body: '↩ 管家回复：已联系支付网关负责人',
    data: {
      handover: { target: 'butler', phase: 'done' },
      handed: [raw[0]],
      started_at: 1000,
      ended_at: 1005,
    },
  });
  assert.equal(tv.handed?.[0]?.turn_state, 'done');
  assert.equal(tv.handed?.[0]?.turn_job_id, '456');
  assert.equal(tv.handed?.[0]?.anchor, '/projects/proj-b/chat?job=456');
});

test('前端 handoverGoes() 与 ensureProjectChatPath()：5 态映射、anchor 优先、回退拼参且杜绝 /chat/chat', () => {
  const snap = {
    projects: [
      { key: 'p1', title: '支付网关', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead1', started_at: 100, topic_keys: [], memory: [], library: [], updated_at: 200, counts: { topics: 0, waiting: 0, running: 0 } },
      { key: 'p2', title: '风控系统', goal: '', status: '在做', status_reason: '', lead_topic_key: 'lead2', started_at: 100, topic_keys: [], memory: [], library: [], updated_at: 200, counts: { topics: 0, waiting: 0, running: 0 } },
    ],
    topics: [],
  };

  const goes = handoverGoes(
    {
      handed: [
        {
          key: 'lead1',
          kind: 'lead',
          number: 0,
          title: '旧名',
          project_key: 'p1',
          how: 'send',
          turn_state: 'done',
          state: '已回复',
          summary: '已确认支付回调超时根因\n修复分支今晚提测',
          turn_job_id: '456',
          turn_job_key: 'main-456',
          anchor: '/projects/p1/chat?job=456',
        },
        {
          key: 'lead-q',
          kind: 'lead',
          number: 0,
          title: '队列中',
          project_key: 'p2',
          how: 'send',
          turn_state: 'queued',
          turn_job_key: 'main-q1',
        },
        {
          key: 'lead-r',
          kind: 'lead',
          number: 0,
          title: '处理中',
          project_key: 'p2',
          how: 'send',
          turn_state: 'running',
          turn_job_id: '888',
        },
        {
          key: 'lead-w',
          kind: 'lead',
          number: 0,
          title: '待确认',
          project_key: 'p2',
          how: 'send',
          state: '等你确认',
        },
        {
          key: 'lead-f',
          kind: 'lead',
          number: 0,
          title: '失败',
          project_key: 'p2',
          how: 'send',
          turn_state: 'failed',
          state: '处理中',
          anchor: 'javascript:alert(1)',
        },
        {
          key: 'lead-cross-bad',
          kind: 'lead',
          number: 0,
          title: '跨专项错指',
          project_key: 'p1',
          how: 'send',
          turn_state: 'done',
          state: '排队中',
          turn_job_id: '777',
          anchor: '/projects/p2/chat?job=777',
        },
        {
          key: 'lead-pct-dotdot',
          kind: 'lead',
          number: 0,
          title: '编码路径穿越',
          project_key: 'p1',
          how: 'send',
          turn_state: 'running',
          turn_job_key: 'main-pct-1',
          anchor: '/projects/%2e%2e/chat?job=1',
        },
        {
          key: 'lead-bad-pct',
          kind: 'lead',
          number: 0,
          title: '非法编码',
          project_key: 'p1',
          how: 'send',
          state: '乱写状态',
          anchor: '/projects/%ZZ/chat',
        },
      ],
    },
    snap,
  );

  assert.deepEqual(goes[0], {
    key: 'lead:lead1',
    to: '/projects/p1/chat?job=456',
    tag: '专项',
    text: '支付网关',
    state: '已回复',
    tone: 'done',
    turnState: 'done',
    summary: '已确认支付回调超时根因\n修复分支今晚提测',
    turnJobId: '456',
    turnJobKey: 'main-456',
  });
  assert.equal(goes[1].state, '排队中', '缺 state 时按 turn_state 补默认中文词');
  assert.equal(goes[1].tone, '');
  assert.equal(goes[1].to, '/projects/p2/chat?job_key=main-q1', '无 anchor 时按 turn_job_key 构造直达路径');
  assert.equal(goes[2].state, '处理中');
  assert.equal(goes[2].tone, 'run');
  assert.equal(goes[2].to, '/projects/p2/chat?job=888', '无 anchor 时按 turn_job_id 构造直达路径');
  assert.equal(goes[3].turnState, 'waiting_user', '仅带中文 state 时反推 turnState 与 tone');
  assert.equal(goes[3].tone, 'wait');
  assert.equal(goes[4].tone, 'fail');
  assert.equal(goes[4].state, '未完成', '前端同样按 turn_state 强制归一矛盾状态词');
  assert.equal(goes[4].to, '/projects/p2', '前端同样拦截非法 anchor 并安全回退');
  assert.equal(goes[5].state, '已回复', 'done 配“排队中”须归一为“已回复”');
  assert.equal(goes[5].tone, 'done');
  assert.equal(goes[5].to, '/projects/p1/chat?job=777', '跨专项错指 anchor 须丢弃并回退按 project_key + turn_job_id 拼接');
  assert.equal(goes[6].to, '/projects/p1/chat?job_key=main-pct-1', '%2e%2e 编码穿越 anchor 须丢弃并回退按 turn_job_key 拼接');
  assert.equal(goes[7].state, '', '非白名单 state 不透出到界面');
  assert.equal(goes[7].to, '/projects/p1', '非法百分号编码 anchor 须丢弃并回退专项路径');

  // ensureProjectChatPath：绝不重复拼出 /chat/chat 或把 /chat 拼到查询串后
  assert.equal(ensureProjectChatPath('/projects/p1'), '/projects/p1/chat');
  assert.equal(ensureProjectChatPath('/projects/p1/'), '/projects/p1/chat');
  assert.equal(ensureProjectChatPath('/projects/p1/chat'), '/projects/p1/chat');
  assert.equal(ensureProjectChatPath('/projects/p1/chat/'), '/projects/p1/chat');
  assert.equal(ensureProjectChatPath('/projects/p1/chat?job=456'), '/projects/p1/chat?job=456');
  assert.equal(ensureProjectChatPath('/projects/p1/chat?job_key=main-abc#top'), '/projects/p1/chat?job_key=main-abc#top');
  assert.equal(ensureProjectChatPath('/projects/p1?job=456'), '/projects/p1/chat?job=456');
  assert.equal(ensureProjectChatPath('/projects/p1/brief'), '/projects/p1/brief');
  assert.equal(ensureProjectChatPath('/topics/t12'), '/topics/t12');
});

test('前端 ?job= 与 ?job_key= 目标轮次定位：精准命中房间重编轮次、配对回答轮与平滑忽略未命中', () => {
  const B = 'butler';
  const L = 'lead-b';
  const T = 'topic-sub';
  const snap = {
    butler_key: B,
    synced_at: null,
    projects: [
      { key: 'p-b', title: '支付网关', goal: '', status: '在做', status_reason: '', lead_topic_key: L, started_at: 50, topic_keys: [T], memory: [], library: [], updated_at: 500, counts: { topics: 1, waiting: 0, running: 0 } },
    ],
    topics: [
      { key: T, number: 18, title: '回调重试', kind: 'topic', project_key: 'p-b', state: '做完', unseen: false, updated_at: 300 },
    ],
    questions: [],
  };
  const mk = (topic_key, seq, role, at, extra = {}) => ({
    key: `${topic_key}:${seq}`,
    seq,
    role,
    status: 'done',
    body: `${topic_key}-${seq}`,
    job_id: null,
    started_at: at,
    ended_at: at + 2,
    artifacts: [],
    topic_key,
    ...extra,
  });

  const rawTurns = [
    mk(T, 1, 'agent', 100, { relayed_at: 102, job_id: '301' }),
    mk(L, 10, 'owner', 110, { message_id: 'main-cross/tok:1' }),
    mk(L, 11, 'agent', 112, { job_id: '456', body: '已排查完毕' }),
    mk(L, 12, 'owner', 120, { message_id: 'main-only-owner' }),
    mk(L, 13, 'agent', 130, { status: 'running', job_id: 'main-live-key', ended_at: 0 }),
    mk(L, 14, 'owner', 140, { message_id: 'main-tail-owner' }),
  ];
  const hall = buildRoom({ turns: rawTurns, outbox: [], snap, butler: B, wakes: true });
  const leadRoom = onlyLead(hall, L, 'p-b', snap, B);

  // 1) ?job=456 命中重编后的负责人回答轮
  const target456 = leadRoom.find((r) => r.key === `${L}:11`);
  assert.ok(target456 && target456.seq !== 11, '房间页已对轮次重新编号');
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { job: '456', preferredTopicKey: L, isRoom: true }),
    { seq: target456.seq, topicKey: L, turnKey: `${L}:11` },
  );

  // 2) ?job_key= 命中无数字 job_id 的在跑轮（live_turn 将 job_id 设为 job_key）
  const liveRow = leadRoom.find((r) => r.key === `${L}:13`);
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { jobKey: 'main-live-key', preferredTopicKey: L, isRoom: true }),
    { seq: liveRow.seq, topicKey: L, turnKey: `${L}:13` },
  );

  // 3) ?job_key= 按 safe_slug(message_id) 命中 owner 轮时，自动落到配对的回答轮
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { jobKey: 'main-cross-tok-1', preferredTopicKey: L, isRoom: true }),
    { seq: target456.seq, topicKey: L, turnKey: `${L}:11` },
  );

  // 4) ?job_key= 命中无同键回答轮的 owner 轮（含尾部未回复与后接异键在跑轮）时，均准确落在 owner 轮本身
  const ownerOnly = leadRoom.find((r) => r.key === `${L}:12`);
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { jobKey: 'main-only-owner', preferredTopicKey: L, isRoom: true }),
    { seq: ownerOnly.seq, topicKey: L, turnKey: `${L}:12` },
  );
  const tailOwner = leadRoom.find((r) => r.key === `${L}:14`);
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { jobKey: 'main-tail-owner', preferredTopicKey: L, isRoom: true }),
    { seq: tailOwner.seq, topicKey: L, turnKey: `${L}:14` },
  );

  // 5) 纯数字 ?job_key=456 也可直接命中 job_id='456'
  assert.deepEqual(
    resolveJobLocateTarget(leadRoom, { jobKey: '456', preferredTopicKey: L, isRoom: true }),
    { seq: target456.seq, topicKey: L, turnKey: `${L}:11` },
  );

  // 5b) 防误配边界：owner 轮后紧跟无关自醒回复（auto/wake）、异号任务（?job_key=777 对 job_id=888）或显式 answer_key='' 绝不误配
  const edgeTurns = [
    mk(L, 20, 'owner', 200, { message_id: 'main-wake-after' }),
    mk(L, 21, 'agent', 205, { job_id: '601', auto: true, source: 'wake', body: '无关自醒同步进展' }),
    mk(L, 22, 'owner', 210, { message_id: '777' }),
    mk(L, 23, 'agent', 215, { job_id: '888', body: '另一任务的回复' }),
    { ...mk(L, 24, 'owner', 220, { message_id: 'main-detached' }), answer_key: '' },
    mk(L, 25, 'agent', 225, { job_id: '900', body: '后续其他回复' }),
  ];
  assert.deepEqual(
    resolveJobLocateTarget(edgeTurns, { jobKey: 'main-wake-after', preferredTopicKey: L, isRoom: true }),
    { seq: 20, topicKey: L, turnKey: `${L}:20` },
    '紧随其后的无关自醒回复不得误配给 owner 轮',
  );
  assert.deepEqual(
    resolveJobLocateTarget(edgeTurns, { jobKey: '777', preferredTopicKey: L, isRoom: true }),
    { seq: 22, topicKey: L, turnKey: `${L}:22` },
    '数字 job_key 不得误配到异号 agent 轮',
  );
  assert.deepEqual(
    resolveJobLocateTarget(edgeTurns, { jobKey: 'main-detached', preferredTopicKey: L, isRoom: true }),
    { seq: 24, topicKey: L, turnKey: `${L}:24` },
    '显式 answer_key="" 时不得继续向后盲扫误配',
  );

  // 6) 找不到、未加载、非法参数一律返回 null 不抛错
  assert.equal(resolveJobLocateTarget(leadRoom, { job: '99999', preferredTopicKey: L, isRoom: true }), null);
  assert.equal(resolveJobLocateTarget(leadRoom, { job: 'not-a-number', preferredTopicKey: L, isRoom: true }), null);
  assert.equal(resolveJobLocateTarget(leadRoom, { jobKey: 'missing-key', preferredTopicKey: L, isRoom: true }), null);
  assert.equal(resolveJobLocateTarget([], { job: '456', preferredTopicKey: L, isRoom: true }), null);

  // 7) 深链识别与一次性参数清理（保留其余查询参数与 hash）
  assert.equal(hasDeepLink('?job=456'), true);
  assert.equal(hasDeepLink('?job_key=main-tok'), true);
  assert.equal(hasDeepLink('?foo=1'), false);
  assert.equal(
    stripOneShotSearchParams({ pathname: '/projects/p-b/chat', search: '?job=456&keep=1', hash: '#x' }, ['seq', 'turn', 'job', 'job_key']),
    '/projects/p-b/chat?keep=1#x',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/projects/p-b/chat', search: '?job_key=main-tok', hash: '' }, ['seq', 'turn', 'job', 'job_key']),
    '/projects/p-b/chat',
  );
});

test('P1 防漂移：定位命中后前方补页导致显示 seq 整体后移，高亮仍按稳定轮次 key 锁定在原轮次', () => {
  const B = 'butler';
  const L = 'lead-long';
  const snap = {
    butler_key: B,
    synced_at: null,
    projects: [
      { key: 'p-long', title: '长对话专项', goal: '', status: '在做', status_reason: '', lead_topic_key: L, started_at: 1, topic_keys: [], memory: [], library: [], updated_at: 9000, counts: { topics: 0, waiting: 0, running: 0 } },
    ],
    topics: [],
    questions: [],
  };
  const allRaw = [];
  for (let i = 1; i <= 70; i += 1) {
    const isAgent = i % 2 === 0;
    allRaw.push({
      key: `${L}:${i}`,
      seq: i,
      role: isAgent ? 'agent' : 'owner',
      status: 'done',
      body: i === 36 ? '目标回复轮次 job=8012' : `第 ${i} 条历史`,
      job_id: isAgent ? (i === 36 ? '8012' : String(7000 + i)) : null,
      started_at: 1000 + i * 10,
      ended_at: 1000 + i * 10 + 3,
      artifacts: [],
      topic_key: L,
    });
  }

  // 首屏只载入最新 40 条（raw 31..70），房间页重编为 seq 1..40；目标 lead-long:36 初始 seq=6
  const initialRoom = onlyLead(buildRoom({ turns: allRaw.slice(30), outbox: [], snap, butler: B, wakes: true }), L, 'p-long', snap, B);
  const located = resolveJobLocateTarget(initialRoom, { job: '8012', preferredTopicKey: L, isRoom: true });
  assert.ok(located, '首屏窗口须命中 job=8012');
  assert.equal(located.turnKey, `${L}:36`);
  const hl = { seq: located.seq, topicKey: located.topicKey, key: located.turnKey };

  const targetBefore = initialRoom.find((t) => t.key === `${L}:36`);
  assert.ok(targetBefore && isHlMatch(hl, targetBefore), '定位瞬间原目标轮次高亮');

  // 模拟上方自动补拉一页旧历史（raw 1..30 并入），所有轮次 seq 整体后移 +30
  const expandedRoom = onlyLead(buildRoom({ turns: allRaw, outbox: [], snap, butler: B, wakes: true }), L, 'p-long', snap, B);
  const targetAfter = expandedRoom.find((t) => t.key === `${L}:36`);
  const usurper = expandedRoom.find((t) => t.seq === hl.seq);
  assert.ok(targetAfter && usurper);
  assert.notEqual(targetAfter.seq, hl.seq, '补页后目标轮次的显示 seq 必须已整体后移');
  assert.notEqual(usurper.key, targetAfter.key, '旧 seq 已被更早的一条不同轮次占去');

  assert.equal(isHlMatch(hl, targetAfter), true, '补页后高亮必须仍留在原目标轮次（按稳定 key）');
  assert.equal(isHlMatch(hl, usurper), false, '补页后高亮绝不能漂移到新占旧 seq 的另一轮');

  // 验证 buildFeedRows + rowMatchesTarget 全流只命中原目标轮次所在那一行
  const ctx = { mode: 'chat', room: { lead: { key: L, project: 'p-long' } }, topicKey: L, butlerKey: B, snap };
  const rowsAfter = buildFeedRows(groupTurns(expandedRoom), ctx);
  const matchedRows = rowsAfter.filter((r) => rowMatchesTarget(r, hl, null));
  assert.equal(matchedRows.length, 1, '补页后整条流只应有 1 行命中高亮');
  assert.equal(matchedRows[0].kind, 'dialog');
  assert.equal(matchedRows[0].group.agent?.key, `${L}:36`);

  // 向后兼容：未提供 key 时照旧按 seq + topicKey 匹配
  assert.equal(isHlMatch({ seq: 5, topicKey: L }, { seq: 5, topic_key: L, key: `${L}:5` }), true);
  assert.equal(isHlMatch({ seq: 5, topicKey: L }, { seq: 5, topic_key: 'other', key: 'other:5' }), false);
});

test('前端回执展示与定位接线及样式合规：无 /chat 重复拼接、无裸 hex、进 @layer ui/phone 且手机热区 >= 44px', () => {
  const actSrc = readCv('ActRow.tsx');
  assert.match(actSrc, /data-testid="handover-go-state"/u);
  assert.match(actSrc, /data-testid="handover-go-summary"/u);
  assert.match(actSrc, /data-turn-state=\{g\.turnState \|\| undefined\}/u);
  assert.match(actSrc, /className=\{`act-ho-go-card\$\{g\.tone \? ` \$\{g\.tone\}` : ''\}`\}/u);

  const convSrc = readCv('Conversation.tsx');
  assert.match(convSrc, /to=\{ensureProjectChatPath\(go\.to\)\}/u, '纯管家页转交卡须经 ensureProjectChatPath 防 /chat/chat');
  assert.doesNotMatch(convSrc, /to=\{`\$\{go\.to\}\/chat`\}/u, '不得再直接拼接 ${go.to}/chat');
  assert.match(convSrc, /className="butler-ho-title"/u, '纯管家页转交卡标题须带单行省略类防窄屏溢出');
  assert.match(convSrc, /refreshForLocate,/u, '对话页须把实时刷新钩子传给 useFeedWindow 防保活旧缓存过早清掉 ?job=');
  assert.doesNotMatch(convSrc, /\bdataSettled\b/u, 'Conversation.tsx 不得残留走不到的 dataSettled');
  assert.doesNotMatch(convSrc, /hl=\{hl\?\.seq \?\? null\}/u, 'ChatRound 须透传完整 HlTarget 而非仅传 hl?.seq');

  const winSrc = readCv('useFeedWindow.ts');
  assert.match(winSrc, /resolveJobLocateTarget\(turns,/u);
  assert.match(winSrc, /stripOneShotSearchParams\(location,\s*\['seq',\s*'turn',\s*'job',\s*'job_key'\]\)/u);
  assert.match(winSrc, /jobRefetchedFor\.current === jobLocateId/u, '未命中本地缓存时须按本次导航触发实时刷新');
  assert.match(winSrc, /setHl\(\{\s*seq:\s*targetSeq,\s*topicKey:\s*wantTopicKey \?\? undefined,\s*key:\s*targetTurnKey\s*\}\)/u, '定位命中须写入稳定轮次 key 防补页飘移');
  assert.doesNotMatch(winSrc, /\bdataSettled\b/u, 'useFeedWindow.ts 不得残留走不到的 dataSettled 分支与入参');

  const splitCss = readCv('room-split.css');
  assert.doesNotMatch(splitCss, /#[0-9a-fA-F]{3,8}\b/u, 'room-split.css 禁止出现裸十六进制色值');
  assert.match(splitCss, /\.cv \.butler-ho-link\s*\{[^}]*max-width:\s*100%/u);
  assert.match(splitCss, /\.cv \.butler-ho-title\s*\{[^}]*text-overflow:\s*ellipsis/u);

  const projSrc = readCv('ProjectPage.tsx');
  assert.match(projSrc, /q\.has\('job'\)\s*\|\|\s*q\.has\('job_key'\)/u);

  // 校验 act.css：新增规则全部在 @layer ui / @layer phone，零裸十六进制色值，2 行截断，手机端 44px 热区
  const actCss = readCv('act.css');
  assert.doesNotMatch(actCss, /#[0-9a-fA-F]{3,8}\b/u, 'act.css 禁止出现裸十六进制色值');
  const root = postcss.parse(actCss);
  let hasCardUi = false;
  let hasCardPhoneHit = false;
  let hasSummaryClamp = false;
  root.walkRules((rule) => {
    let layer = '';
    for (let p = rule.parent; p; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer') {
        layer = p.params.trim();
        break;
      }
    }
    if (rule.selector.includes('.act-ho-go-card') && layer === 'ui') hasCardUi = true;
    if (rule.selector === '.cv.m .act-ho-go-card' && layer === 'phone') {
      rule.walkDecls('min-height', (d) => {
        if (d.value.trim() === 'var(--hit)') hasCardPhoneHit = true;
      });
    }
    if (rule.selector === '.cv .act-ho-go-sum' && layer === 'ui') {
      rule.walkDecls('-webkit-line-clamp', (d) => {
        if (d.value.trim() === '2') hasSummaryClamp = true;
      });
    }
  });
  assert.equal(hasCardUi, true, '.act-ho-go-card 须落在 @layer ui');
  assert.equal(hasCardPhoneHit, true, '手机端 .act-ho-go-card 须设 min-height: var(--hit)（>=44px）');
  assert.equal(hasSummaryClamp, true, '.act-ho-go-sum 须限制最多 2 行预览');
});
