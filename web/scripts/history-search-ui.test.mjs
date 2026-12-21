// 搜更早的对话（数据约定 v105，history_search）前端单测：
// 覆盖入口门控、纯 T 号与单字/控制字符拦截、发件载荷、op_id 复用与长轮询阶段切换、
// 换词/离页取消竞态、offline/expired/timeout/旧服务端 400、单列表合并去重、三类跳转、
// 管家/专项范围过滤、建库中/不可用索引提示，以及 ⌘K 接入与静态源码接线核查。
// 跑：npm run test:history-search-ui
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { markParts, searchTerms } from '../shared/search.ts';
import { historySearchShape } from '../server/modules/workbench/workbench.outbox-check.ts';
import {
  archiveNoticeOf,
  buildHistorySearchRequest,
  checkHistorySearchQuery,
  convPathWithRound,
  HISTORY_SEARCH_WAIT_S,
  historyGroupInScope,
  historyHighlightTerms,
  historyHitDestination,
  historyPhaseWords,
  historySearchErrorText,
  historySearchSupported,
  mergeSearchResults,
  parseRoundParam,
  runHistorySearch,
} from '../client/src/cv/historySearch.ts';
import { quickSections } from '../client/src/cv/quickSwitch.ts';
import { snippetText } from '../client/src/cv/searchIndex.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB_ROOT = path.resolve(HERE, '..');

test('入口门控：仅 settings.ops 包含 history_search 时展示入口', () => {
  assert.equal(historySearchSupported(undefined), false);
  assert.equal(historySearchSupported(null), false);
  assert.equal(historySearchSupported([]), false);
  assert.equal(historySearchSupported(['say', 'topic_fetch']), false);
  assert.equal(historySearchSupported(['say', 'history_search']), true);
});

test('查询校验：纯 T 号走按号直查，单字词已放开，控制字符/不成对代理仍在前端温和拦截', () => {
  assert.equal(checkHistorySearchQuery('   ').ok, false);
  assert.equal(checkHistorySearchQuery('   ').reason, 'empty');

  for (const raw of ['T514', 't 514', '#88', 'T12 T34']) {
    const res = checkHistorySearchQuery(raw);
    assert.equal(res.ok, false, raw);
    assert.equal(res.reason, 'tcode_only', raw);
  }

  for (const [raw, expected] of [['锁', '锁'], ['a', 'a'], ['5', '5'], ['第 二', '第 二'], ['T12 锁', 't12 锁']]) {
    const res = checkHistorySearchQuery(raw);
    assert.equal(res.ok, true, raw);
    assert.equal(res.query, expected, raw);
  }

  for (const raw of ['熔断\x01日志', '控制\x7f符', '半个代理\ud800字']) {
    const res = checkHistorySearchQuery(raw);
    assert.equal(res.ok, false, raw);
    assert.equal(res.reason, 'unfit', raw);
    assert.match(res.message, /控制字符或不完整的字/);
  }

  // 纯 2 位以上数字既认编号也认正文，允许发 history_search
  const digits = checkHistorySearchQuery('514');
  assert.equal(digits.ok, true);
  assert.equal(digits.query, '514');

  // T 号加词允许发 history_search，且标准化为小写空格连接
  const combo = checkHistorySearchQuery('T 514   熔断');
  assert.equal(combo.ok, true);
  assert.equal(combo.query, 't514 熔断');
});

test('发件载荷：不带顶层 topic_key 与 project_key，透传 scope=butler、结构化筛选与 offset 分页', () => {
  const globalReq = buildHistorySearchRequest('op_1', '  熔断  ');
  assert.deepEqual(globalReq, {
    op_id: 'op_1',
    kind: 'history_search',
    payload: { query: '熔断' },
  });
  assert.equal('topic_key' in globalReq, false);
  assert.equal('project_key' in globalReq, false);

  const butlerReq = buildHistorySearchRequest('op_2', '熔断', {
    projectKey: 'butler',
    scope: 'butler',
    layer: 'butler',
    status: 'result',
    time: '7d',
    desk: 'open',
    offset: 20,
  });
  assert.deepEqual(butlerReq.payload, {
    query: '熔断',
    scope: 'butler',
    layer: 'butler',
    status: 'result',
    time: '7d',
    desk: 'open',
    offset: 20,
  });

  const scopedReq = buildHistorySearchRequest('op_3', '熔断', { projectKey: '2837148da5c3', limit: 20 });
  assert.equal('project_key' in scopedReq, false);
  assert.deepEqual(scopedReq.payload, { query: '熔断', project_key: '2837148da5c3', limit: 20 });
});

function sampleResult(overrides = {}) {
  return {
    terms: ['熔断', '回滚'],
    groups: [
      {
        topic_key: 'k_old',
        number: 178,
        title: '老话题熔断排查',
        kind: 'topic',
        project_key: null,
        chat: '',
        on_page: false,
        count: 2,
        at: 1_790_000_000,
        hits: [
          {
            job_id: 'job_a',
            turn: 4,
            role: 'agent',
            where: '结果',
            snippet: '…触发熔断后自动回滚到上一版…',
            at: 1_790_000_000,
            archived: true,
          },
        ],
      },
    ],
    total: 2,
    more: false,
    ms: 18,
    archive: 'searched',
    archive_note: '',
    ...overrides,
  };
}

test('runHistorySearch：POST ?wait=8 一次完成与 30 秒复用严格采用服务端返回的 op_id', async () => {
  const calls = [];
  const data = sampleResult();
  const ac = new AbortController();
  const out = await runHistorySearch(
    { query: '熔断 回滚', projectKey: '2837148da5c3', signal: ac.signal },
    {
      newOpId: () => 'client_op_new',
      post: async (body, waitSec) => {
        calls.push({ kind: 'post', body, waitSec });
        return { ok: true, op_id: 'server_reused_op_30s', state: 'done', message: '', data };
      },
      poll: async () => {
        throw new Error('不应继续轮询');
      },
    },
  );

  assert.equal(calls.length, 1);
  assert.equal(calls[0].waitSec, HISTORY_SEARCH_WAIT_S);
  assert.equal(calls[0].body.op_id, 'client_op_new');
  assert.equal(calls[0].body.payload.project_key, '2837148da5c3');
  assert.equal(out.kind, 'done');
  assert.equal(out.opId, 'server_reused_op_30s', '30 秒复用时必须以服务端返回的 op_id 为准');
  assert.deepEqual(out.result, data);
});

test('runHistorySearch：在途复用按服务端 op_id 轮询 GET ?wait=8，拿到 picked_at 切阶段', async () => {
  const phases = [];
  const polled = [];
  const data = sampleResult();
  let step = 0;
  const ac = new AbortController();

  const out = await runHistorySearch(
    {
      query: '熔断',
      signal: ac.signal,
      onPhase: (phase, opId) => phases.push([phase, opId]),
    },
    {
      newOpId: () => 'client_op_2',
      pollGapMs: 0,
      post: async () => ({ ok: true, op_id: 'inflight_op_9', state: 'new', message: '', picked_at: null }),
      poll: async (opId, waitSec) => {
        polled.push([opId, waitSec]);
        step += 1;
        if (step === 1) return { op_id: opId, kind: 'history_search', state: 'new', message: '', picked_at: null };
        if (step === 2) return { op_id: opId, kind: 'history_search', state: 'new', message: '', picked_at: 1_796_400_123 };
        return { op_id: opId, kind: 'history_search', state: 'done', message: '', picked_at: 1_796_400_123, data };
      },
    },
  );

  assert.equal(out.kind, 'done');
  assert.equal(out.opId, 'inflight_op_9');
  assert.deepEqual(polled, [
    ['inflight_op_9', HISTORY_SEARCH_WAIT_S],
    ['inflight_op_9', HISTORY_SEARCH_WAIT_S],
    ['inflight_op_9', HISTORY_SEARCH_WAIT_S],
  ]);
  assert.deepEqual(phases, [
    ['connecting', 'inflight_op_9'],
    ['searching', 'inflight_op_9'],
  ]);
  assert.equal(historyPhaseWords('connecting'), '正在连上电脑上的 Covey…');
  assert.equal(historyPhaseWords('searching'), '正在搜更早的对话…');
});

test('runHistorySearch：换词或离开页面中止（POST 中 / GET 中）立即停止并丢弃晚到响应', async () => {
  // 1) POST 期间被中止，即便底层 Promise 晚到返回 done 也必须返回 aborted
  const ac1 = new AbortController();
  const latePost = runHistorySearch(
    { query: '旧词', signal: ac1.signal },
    {
      newOpId: () => 'op_old',
      post: async (_body, _w, sig) => new Promise((resolve) => {
        sig.addEventListener('abort', () => {
          resolve({ ok: true, op_id: 'op_old', state: 'done', message: '', data: sampleResult() });
        });
      }),
      poll: async () => {
        throw new Error('不应轮询');
      },
    },
  );
  ac1.abort();
  assert.deepEqual(await latePost, { kind: 'aborted' });

  // 2) GET 轮询期间被中止，不再发下一轮 GET
  const ac2 = new AbortController();
  let getCount = 0;
  const latePoll = runHistorySearch(
    { query: '另一词', signal: ac2.signal },
    {
      newOpId: () => 'op_poll',
      pollGapMs: 0,
      post: async () => ({ ok: true, op_id: 'op_poll', state: 'new', message: '', picked_at: 100 }),
      poll: async (_opId, _w, sig) => {
        getCount += 1;
        return new Promise((resolve) => {
          sig.addEventListener('abort', () => {
            resolve({ op_id: 'op_poll', kind: 'history_search', state: 'done', message: '', data: sampleResult() });
          });
          setTimeout(() => ac2.abort(), 5);
        });
      },
    },
  );
  assert.deepEqual(await latePoll, { kind: 'aborted' });
  assert.equal(getCount, 1);
});

test('runHistorySearch：offline / expired / timeout 等 failed 立即停止轮询并显示服务端文案', async () => {
  // POST 当场返回 offline（不轮询 GET）
  const acOff = new AbortController();
  let polledOff = 0;
  const off = await runHistorySearch(
    { query: '熔断', signal: acOff.signal },
    {
      newOpId: () => 'op_off',
      post: async () => ({
        ok: true,
        op_id: 'op_off',
        state: 'failed',
        message: '电脑上的 Covey 没连上来，没法搜更早的对话',
        data: { stopped: 'offline', last_seen: 1_796_000_000 },
      }),
      poll: async () => {
        polledOff += 1;
        throw new Error('offline 不应轮询');
      },
    },
  );
  assert.equal(polledOff, 0);
  assert.equal(off.kind, 'failed');
  assert.equal(off.message, '电脑上的 Covey 没连上来，没法搜更早的对话');
  assert.deepEqual(off.stopped, { stopped: 'offline', last_seen: 1_796_000_000 });

  // GET 返回 expired / timeout 立即停止，不再继续 poll
  for (const [code, msg] of [
    ['expired', '电脑上的 Covey 刚才没接这条搜索，稍后再试'],
    ['timeout', '等电脑上的 Covey 回搜索结果超时了，稍后再搜一次'],
  ]) {
    let pollCalls = 0;
    const res = await runHistorySearch(
      { query: '熔断', signal: new AbortController().signal },
      {
        newOpId: () => `op_${code}`,
        pollGapMs: 0,
        post: async () => ({ ok: true, op_id: `op_${code}`, state: 'new', message: '' }),
        poll: async (opId) => {
          pollCalls += 1;
          return {
            op_id: opId,
            kind: 'history_search',
            state: 'failed',
            message: msg,
            data: { stopped: code, last_seen: null },
          };
        },
      },
    );
    assert.equal(pollCalls, 1, `${code} 必须立刻停止轮询`);
    assert.equal(res.kind, 'failed');
    assert.equal(res.message, msg);
    assert.equal(res.stopped?.stopped, code);
  }
});

test('旧服务端兼容：HTTP 400（kind 不合法）给出温和升级提示并标记 unsupported', async () => {
  const err400Old = { response: { status: 400, data: { message: 'kind 不合法' } } };
  const mappedOld = historySearchErrorText(err400Old);
  assert.equal(mappedOld.unsupported, true);
  assert.match(mappedOld.message, /不支持搜更早的对话/);

  const err400Bad = { response: { status: 400, data: { message: '搜更早的对话至少要有一个 2 个字以上的词' } } };
  const mappedBad = historySearchErrorText(err400Bad);
  assert.equal(mappedBad.unsupported, false);
  assert.equal(mappedBad.message, '搜更早的对话至少要有一个 2 个字以上的词');

  const out = await runHistorySearch(
    { query: '熔断', signal: new AbortController().signal },
    {
      newOpId: () => 'op_old_srv',
      post: async () => {
        throw err400Old;
      },
      poll: async () => {
        throw new Error('不应轮询');
      },
    },
  );
  assert.equal(out.kind, 'failed');
  assert.equal(out.unsupported, true);
});

test('单一列表合并去重、高亮词与三类跳转去向（seq / on_page 第 N 轮 / 老话题自动载入）', () => {
  const recent = [
    {
      topic_key: 'k_both',
      number: 514,
      title: '妙搭发布流程',
      kind: 'topic',
      project_key: null,
      chat: '',
      fields: ['title'],
      count: 2,
      at: 1_796_400_500,
      hits: [
        // 真实 /api/search?v=2 形状不含 job_id
        { seq: 12, role: 'agent', by: null, snippet: '近期第 12 轮提到了熔断保护', at: 1_796_400_500 },
        { seq: 10, role: 'owner', by: null, snippet: '近期第 10 轮检查熔断', at: 1_796_400_300 },
      ],
    },
  ];
  const history = {
    terms: ['熔断', '保护'],
    groups: [
      {
        topic_key: 'k_both',
        number: 514,
        title: '妙搭发布流程',
        kind: 'topic',
        project_key: null,
        chat: '',
        on_page: true,
        count: 3,
        at: 1_796_400_500,
        hits: [
          // 1) 与近期 seq=12 重复，应被去重
          { job_id: 'j12', seq: 12, turn: 12, role: 'agent', where: '结果', snippet: '重复的 12 轮', at: 1_796_400_500, archived: false },
          // 2) 同 topic 更早但有 seq=4（网页库里还在）：保留并直跳 ?seq=4
          { job_id: 'j4', seq: 4, turn: 4, role: 'agent', where: '结果', snippet: '第 4 轮熔断保护详情', at: 1_796_300_000, archived: false },
          // 3) 同 topic 更早无 seq 且 on_page=true：打开话题并带 ?round=2 注明第 2 轮
          { job_id: 'j2', turn: 2, role: 'owner', where: '用户的话', snippet: '第 2 轮讨论熔断保护', at: 1_795_000_000, archived: true },
        ],
      },
      {
        // 4) 不在网页上的更早话题（无 seq 且 on_page=false）：点开走老话题自动载入
        topic_key: 'k_archived',
        number: 88,
        title: '旧版网关改造',
        kind: 'topic',
        project_key: null,
        chat: '',
        on_page: false,
        count: 1,
        at: 1_790_000_000,
        hits: [
          { job_id: 'j88', turn: 7, role: 'agent', where: '结果', snippet: '旧版熔断保护方案', at: 1_790_000_000, archived: true },
        ],
      },
    ],
    total: 4,
    more: false,
    ms: 12,
    archive: 'searched',
    archive_note: '',
  };

  const merged = mergeSearchResults({
    recent,
    history,
    recentTerms: searchTerms('熔断'),
  });

  // 合并成单一列表：k_both 与 k_archived 共 2 组，不拆两段
  assert.equal(merged.groups.length, 2);
  assert.deepEqual(merged.groups.map((g) => g.topic_key), ['k_both', 'k_archived']);

  // k_both 合并后共 4 条命中（12、10、4、turn 2），seq=12 未重复；count 取 max(2, 3, 4) = 4
  const both = merged.groups[0];
  assert.equal(both.hasRecent, true);
  assert.equal(both.hasHistory, true);
  assert.equal(both.hits.length, 4);
  assert.equal(both.hits.filter((h) => h.seq === 12).length, 1);
  assert.equal(both.count, 4);

  const hitSeq4 = both.hits.find((h) => h.seq === 4);
  assert.equal(hitSeq4.to, '/topics/k_both?seq=4');
  assert.equal(hitSeq4.older, false);
  assert.equal(hitSeq4.roundNote, null);

  const hitRound2 = both.hits.find((h) => h.turn === 2);
  assert.equal(hitRound2.seq, null);
  assert.equal(hitRound2.to, '/topics/k_both?round=2');
  assert.equal(hitRound2.older, false);
  assert.equal(hitRound2.roundNote, 2);
  assert.equal(parseRoundParam('?round=2'), 2);
  assert.equal(parseRoundParam('?round=0'), null);
  assert.equal(parseRoundParam('?round=abc'), null);

  // 老话题（on_page=false）：点开走 /topics/k_archived 自动载入并标 older=true
  const oldGroup = merged.groups[1];
  assert.equal(oldGroup.olderTopic, true);
  assert.equal(oldGroup.to, '/topics/k_archived');
  assert.equal(oldGroup.hits[0].to, '/topics/k_archived');
  assert.equal(oldGroup.hits[0].older, true);
  assert.equal(oldGroup.hits[0].roundNote, 7);

  // result.terms 高亮摘要
  const hTerms = historyHighlightTerms(history.terms);
  assert.deepEqual(
    markParts('旧版熔断保护方案', hTerms),
    [['旧版', false], ['熔断保护', true], ['方案', false]],
  );

  // 补充校验 convPathWithRound 与 historyHitDestination（含负责人与管家）
  assert.equal(convPathWithRound('butler', 'b_key', null, 5), '/butler?round=5');
  assert.equal(convPathWithRound('lead', 'l_key', 'p1', 3), '/projects/p1/chat?round=3');
  const leadDest = historyHitDestination(
    { kind: 'lead', topic_key: 'l_key', project_key: 'p1', on_page: false },
    { turn: 3 },
    { projectIds: new Set(['p1']) },
  );
  assert.equal(leadDest.to, '/projects/p1/chat?round=3');
  assert.equal(leadDest.older, false);
});

test('前后端校验对拍：33 组边界词前端放行结论与标准化查询词和服务端完全一致', () => {
  const cases = [
    'T12 报错', '1234 56', 'a 报错', '😀 报错', '😀😀', '😀', 'a b', '锁', '锁 b', 'T12', '#12', 'T 12', 'Ｔ１２', 'ｔ１２ 报错',
    '12', '1', '12 56', '\uD800 报错', '报错\u0000', '报错\t锁', '\u0085报错', 'ab', 'T12 T13', 'T12 ab', '\u00A0报错', '\uFEFF报错',
    'x'.repeat(300), `${'报'.repeat(250)}\uDC00`, 'Ａｂ', 'İstanbul 报错', 't١٢٣ 报错', '#0 报错', 'T0',
  ];
  const diffs = [];
  for (const raw of cases) {
    const q = raw.trim();
    const front = checkHistorySearchQuery(q);
    const back = historySearchShape({ query: q }, '', '');
    const backOk = !('error' in back);
    if (front.ok !== backOk || (front.ok && front.query !== back.query)) {
      diffs.push({ raw, front: { ok: front.ok, reason: front.reason, query: front.query }, back });
    }
  }
  assert.deepEqual(diffs, []);
});

test('回归：近期命中是用户提问轮（seq N），更早同任务标成 Agent 轮（seq N+1）时不重复；无 seq 归档用户轮保留', () => {
  const recent = [{
    topic_key: 'tk_owner',
    number: 7,
    title: '熔断排查',
    kind: 'topic',
    project_key: null,
    fields: [],
    count: 1,
    at: 1_000,
    chat: '',
    hits: [{ seq: 41, role: 'owner', by: null, snippet: '帮我查一下熔断保护为什么没生效', at: 1_000 }],
  }];
  const history = sampleResult({
    terms: ['熔断保护'],
    groups: [
      {
        topic_key: 'tk_owner',
        number: 7,
        title: '熔断排查',
        kind: 'topic',
        project_key: null,
        chat: '',
        count: 2,
        at: 1_010,
        on_page: true,
        hits: [
          // annotate 只能给同任务标 Agent 轮 seq=42：已有近期命中时跳过，避免同一句用户原话同卡重复
          { job_id: '9001', seq: 42, turn: 15, role: 'owner', where: '用户的话', snippet: '帮我查一下熔断保护为什么没生效', at: 1_010, archived: false },
          // 无 seq 的更早归档用户轮：不在网页库里，必须保留
          { job_id: '8001', turn: 2, role: 'owner', where: '用户的话', snippet: '第 2 轮最早提出熔断保护', at: 500, archived: true },
        ],
      },
      {
        // 没有近期命中的话题：即便 role=owner 带 seq 也应正常保留
        topic_key: 'tk_hist_only',
        number: 9,
        title: '仅更早命中',
        kind: 'topic',
        project_key: null,
        chat: '',
        count: 1,
        at: 900,
        on_page: true,
        hits: [
          { job_id: '9002', seq: 18, turn: 6, role: 'owner', where: '用户的话', snippet: '单独搜到熔断保护', at: 900, archived: false },
        ],
      },
    ],
  });

  const merged = mergeSearchResults({ recent, history, scope: 'all' });
  const g1 = merged.groups.find((g) => g.topic_key === 'tk_owner');
  assert.equal(g1.hits.length, 2);
  assert.deepEqual(g1.hits.map((h) => [h.source, h.seq, h.turn]), [
    ['recent', 41, null],
    ['history', null, 2],
  ]);

  const g2 = merged.groups.find((g) => g.topic_key === 'tk_hist_only');
  assert.equal(g2.hits.length, 1);
  assert.equal(g2.hits[0].seq, 18);
});

test('回归：近期 5 处（列 3 条）+ 更早 4 处（列 3 条，1 条同 seq），合并后“还有 N 处”不被藏掉', () => {
  const recent = [{
    topic_key: 'tk_long',
    number: 8,
    title: '长话题',
    kind: 'topic',
    project_key: null,
    fields: [],
    count: 5,
    at: 2_000,
    chat: '',
    hits: [50, 48, 46].map((seq, i) => ({ seq, role: 'agent', by: null, snippet: `近期 ${seq}`, at: 2_000 - i })),
  }];
  const history = sampleResult({
    terms: ['熔断保护'],
    groups: [{
      topic_key: 'tk_long',
      number: 8,
      title: '长话题',
      kind: 'topic',
      project_key: null,
      chat: '',
      count: 4,
      at: 2_000,
      on_page: true,
      hits: [
        { job_id: '50', seq: 50, turn: 25, role: 'agent', where: '结果', snippet: '同 50', at: 2_000, archived: false },
        { job_id: '10', turn: 10, role: 'agent', where: '结果', snippet: '第 10 轮', at: 900, archived: false },
        { job_id: '8', turn: 8, role: 'agent', where: '结果', snippet: '第 8 轮', at: 800, archived: true },
      ],
    }],
  });

  const g = mergeSearchResults({ recent, history, scope: 'all' }).groups[0];
  assert.equal(g.hits.length, 5);
  assert.equal(g.count, 7);
  assert.equal(g.count - g.hits.length, 2, '应保留“还有 2 处”而非归零隐藏');
});

test('防转圈保护：POST/GET 回包非对象回 failed 不抛错；单跳挂死按 maxWaitMs 主动中止并 timeout；异常秒回 new 有安全上限', async () => {
  // 1) POST 回 null / GET 回非对象均安全收敛为 failed，不抛 TypeError
  const postNull = await runHistorySearch(
    { query: '熔断保护', signal: new AbortController().signal },
    { post: async () => null, poll: async () => ({ state: 'new' }), newOpId: () => 'op_null', sleep: async () => {}, pollGapMs: 0 },
  );
  assert.equal(postNull.kind, 'failed');

  const pollNull = await runHistorySearch(
    { query: '熔断保护', signal: new AbortController().signal },
    { post: async () => ({ ok: true, op_id: 'op_pnull', state: 'new', message: '' }), poll: async () => null, newOpId: () => 'op_pnull', sleep: async () => {}, pollGapMs: 0 },
  );
  assert.equal(pollNull.kind, 'failed');

  // 2) 单次 GET 挂住不回时，maxWaitMs 定时器主动中止内部请求并按 timeout 收尾
  const ctrl = new AbortController();
  const hung = runHistorySearch(
    { query: '熔断保护', signal: ctrl.signal },
    {
      post: async () => ({ ok: true, op_id: 'op_hang', state: 'new', message: '' }),
      poll: (_id, _w, sig) => new Promise((_, rej) => sig.addEventListener('abort', () => rej(Object.assign(new Error('aborted'), { name: 'AbortError' })))),
      newOpId: () => 'op_hang',
      maxWaitMs: 50,
      pollGapMs: 0,
    },
  );
  const winner = await Promise.race([
    hung,
    new Promise((r) => setTimeout(() => r('STILL_WAITING'), 300)),
  ]);
  assert.notEqual(winner, 'STILL_WAITING', '单跳挂死必须在 maxWaitMs 到点后中止收尾');
  assert.equal(winner.kind, 'failed');
  assert.equal(winner.stopped?.stopped, 'timeout');
  assert.equal(winner.opId, 'op_hang');

  // 3) 异常服务端每次秒回 new 时受 65 秒安全上限保护
  let clock = 0;
  let polls = 0;
  const rapid = await runHistorySearch(
    { query: '熔断保护', signal: new AbortController().signal },
    {
      post: async () => ({ ok: true, op_id: 'op_rapid', state: 'new', message: '' }),
      poll: async () => {
        polls += 1;
        clock += 5;
        return { op_id: 'op_rapid', kind: 'history_search', state: 'new', message: '' };
      },
      newOpId: () => 'op_rapid',
      now: () => clock,
      sleep: async (ms) => {
        clock += ms;
      },
    },
  );
  assert.equal(rapid.kind, 'failed');
  assert.equal(rapid.stopped?.stopped, 'timeout');
  assert.ok(polls < 300);
});

test('范围过滤：管家/私聊范围按 chat === "" 过滤，排除群聊、负责人与活跃专项话题', () => {
  const activeProjects = new Set(['p1']);
  const dmTopic = { kind: 'topic', project_key: null, chat: '' };
  const deletedProjDm = { kind: 'topic', project_key: 'p_gone', chat: '' };
  const groupTopic = { kind: 'topic', project_key: null, chat: 'c_team' };
  const projTopic = { kind: 'topic', project_key: 'p1', chat: '' };
  const leadTopic = { kind: 'lead', project_key: 'p1', chat: '' };

  assert.equal(historyGroupInScope(dmTopic, 'butler', activeProjects), true);
  assert.equal(historyGroupInScope(deletedProjDm, 'butler', activeProjects), true);
  assert.equal(historyGroupInScope(groupTopic, 'butler', activeProjects), false, '群聊必须从管家范围排除');
  assert.equal(historyGroupInScope(projTopic, 'butler', activeProjects), false, '活跃专项话题不进管家范围');
  assert.equal(historyGroupInScope(leadTopic, 'butler', activeProjects), false, '负责人不进管家范围');

  assert.equal(historyGroupInScope(projTopic, 'p1', activeProjects), true);
  assert.equal(historyGroupInScope(leadTopic, 'p1', activeProjects), true);
  assert.equal(historyGroupInScope(dmTopic, 'p1', activeProjects), false);
});

test('老对话索引状态：building 温和提示并可重试，unavailable 展示 archive_note 不给重试', () => {
  assert.equal(archiveNoticeOf(null), null);
  assert.equal(archiveNoticeOf(sampleResult({ archive: 'searched', archive_note: '' })), null);
  assert.equal(archiveNoticeOf(sampleResult({ archive: 'none', archive_note: '' })), null);

  const building = archiveNoticeOf(sampleResult({
    archive: 'building',
    archive_note: '老对话索引还在建，这次只搜了近期轮次，过几秒再点重试',
  }));
  assert.equal(building?.kind, 'building');
  assert.equal(building?.canRetry, true);
  assert.equal(building?.text, '老对话索引还在建，这次只搜了近期轮次，过几秒再点重试');

  const unavail = archiveNoticeOf(sampleResult({
    archive: 'unavailable',
    archive_note: '状态目录在网络盘且未设 COVEY_LOCK_ROOT，仅搜近期任务记录',
  }));
  assert.equal(unavail?.kind, 'unavailable');
  assert.equal(unavail?.canRetry, false);
  assert.equal(unavail?.text, '状态目录在网络盘且未设 COVEY_LOCK_ROOT，仅搜近期任务记录');
});

test('⌘K quickSections：门控「搜更早的对话」触发行并将 history_search 合并入单一 turns 分组', () => {
  const base = {
    topics: [],
    projects: [{ key: 'p1', title: '产品打磨 Covey', goal: '', status: '在做', counts: { topics: 1 }, at: 100 }],
    hasButler: true,
    memory: [],
    server: {
      terms: ['熔断'],
      groups: [
        {
          topic_key: 'k_recent',
          number: 201,
          title: '近期熔断',
          kind: 'topic',
          project_key: null,
          chat: '',
          fields: [],
          count: 1,
          at: 1_796_400_500,
          hits: [{ seq: 3, role: 'agent', by: null, snippet: '近期触发了熔断', at: 1_796_400_500 }],
        },
      ],
      projects: [],
      archived: [],
      more: false,
    },
    now: 1_796_401_000,
  };

  // 未开启 canHistorySearch：不出现 history 分组
  const offSecs = quickSections({ ...base, q: '熔断', canHistorySearch: false });
  assert.equal(offSecs.some((s) => s.key === 'history'), false);

  // 开启 canHistorySearch 但只写纯 T 号：走按号直查，不出现 history 分组
  const tOnlySecs = quickSections({ ...base, q: 'T514', canHistorySearch: true });
  assert.equal(tOnlySecs.some((s) => s.key === 'history'), false);

  // 开启 canHistorySearch 并合入 history 结果：单一 turns 组同时包含近期与更早，history 行排在 all 前面
  const mergedSecs = quickSections({
    ...base,
    q: '熔断',
    canHistorySearch: true,
    history: sampleResult(),
  });
  const keys = mergedSecs.map((s) => s.key);
  assert.deepEqual(keys, ['turns', 'history', 'all']);
  const turnItems = mergedSecs[0].items;
  assert.deepEqual(turnItems.map((i) => i.id), ['g:k_recent', 'g:k_old']);
  assert.equal(turnItems[1].older, true);
  assert.equal(turnItems[1].topicKey, 'k_old');
  assert.equal(turnItems[1].roundNote, 4);
  assert.ok(turnItems[1].highlightTerms?.some((t) => t.text === '熔断'));
  assert.equal(mergedSecs[1].items[0].sub, '已并入上方列表，可再次触发重搜');

  // 更早搜索 0 组命中时不写“已并入上方列表”
  const emptyHistorySecs = quickSections({
    ...base,
    q: '熔断',
    canHistorySearch: true,
    history: sampleResult({ groups: [], total: 0 }),
  });
  const emptyHistRow = emptyHistorySecs.find((s) => s.key === 'history')?.items[0];
  assert.equal(emptyHistRow?.sub, '更早的对话里没有找到，可再次触发重搜');

  // 已删专项的负责人标题优先采用服务端回的 title（“旧专项名 · 负责人”），而非退回“专项 · 负责人”
  const goneLeadSecs = quickSections({
    ...base,
    q: '熔断',
    canHistorySearch: true,
    history: sampleResult({
      groups: [{
        topic_key: 'lead_gone',
        number: null,
        title: '旧网关专项 · 负责人',
        kind: 'lead',
        project_key: 'p_deleted',
        chat: '',
        on_page: false,
        count: 1,
        at: 1_796_400_900,
        hits: [{ job_id: 'jl1', turn: 3, role: 'agent', where: '结果', snippet: '旧网关熔断纪要', at: 1_796_400_900, archived: true }],
      }],
    }),
  });
  const goneLeadRow = goneLeadSecs.find((s) => s.key === 'turns')?.items.find((i) => i.id === 'g:lead_gone');
  assert.equal(goneLeadRow?.title, '旧网关专项 · 负责人');
});

test('回归：⌘K 合并更早对话与搜索页渲染均清洗 Markdown 摘录并保留关键词高亮', () => {
  const recentGroups = [
    {
      topic_key: 'k_recent_md',
      number: 2383,
      title: '快捷键摘录复盘',
      kind: 'topic',
      project_key: null,
      chat: '',
      fields: [],
      count: 1,
      at: 1_796_400_800,
      hits: [{
        seq: 9,
        role: 'agent',
        by: null,
        snippet: '### 二、**熔断** 复盘：`quickSwitch.ts` | 列1 | 列2 | [回滚手册](https://example.com/docs/rol',
        at: 1_796_400_800,
      }],
    },
  ];
  const historyRes = sampleResult({
    terms: ['熔断', '回滚'],
    groups: [
      {
        topic_key: 'k_old_md',
        number: 199,
        title: '老对话里的熔断',
        kind: 'topic',
        project_key: null,
        chat: '',
        on_page: false,
        count: 1,
        at: 1_790_000_500,
        hits: [{
          job_id: 'job_md_1',
          turn: 6,
          role: 'agent',
          where: '结果',
          snippet: '…档](https://example.com/docs/deploy) **熔断保护** | `retry` | [回滚手册](https://example.com/docs/rol…',
          at: 1_790_000_500,
          archived: true,
        }],
      },
      {
        topic_key: 'k_old_list',
        number: 198,
        title: '老对话里的列表摘录',
        kind: 'topic',
        project_key: null,
        chat: '',
        on_page: false,
        count: 1,
        at: 1_790_000_400,
        hits: [{
          job_id: 'job_md_2',
          turn: 3,
          role: 'agent',
          where: '结果',
          snippet: '…- **未闭合熔断 - [ ] 待补单测 - [x] 并执行 `回滚` 操作…',
          at: 1_790_000_400,
          archived: true,
        }],
      },
    ],
  });

  // 1) ⌘K 合并更早对话路径（recent + history 两条命中）
  const qsSecs = quickSections({
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: { terms: ['熔断'], groups: recentGroups, projects: [], archived: [], more: false },
    now: 1_796_401_000,
    q: '熔断',
    canHistorySearch: true,
    history: historyRes,
  });
  const turnItems = qsSecs.find((s) => s.key === 'turns')?.items ?? [];
  assert.deepEqual(turnItems.map((i) => i.id), ['g:k_recent_md', 'g:k_old_md', 'g:k_old_list']);
  assert.equal(turnItems[0].sub, '二、熔断 复盘：quickSwitch.ts 列1 列2 回滚手册');
  assert.equal(turnItems[1].sub, '…档 熔断保护 retry 回滚手册…');
  assert.equal(turnItems[2].sub, '…未闭合熔断 待补单测 并执行 回滚 操作…');
  for (const it of turnItems) {
    assert.doesNotMatch(it.sub, /###|\*\*|`|\||\]\(https?:\/\/|\[[ xX]\]/u, `⌘K 摘录不得残留原始 Markdown 符号: ${it.sub}`);
  }
  assert.deepEqual(
    markParts(turnItems[0].sub, searchTerms('熔断')).filter(([, hit]) => hit).map(([p]) => p),
    ['熔断'],
  );
  assert.deepEqual(
    markParts(turnItems[1].sub, turnItems[1].highlightTerms ?? searchTerms('熔断')).filter(([, hit]) => hit).map(([p]) => p),
    ['熔断', '回滚'],
  );

  // 2) 搜索页 UnifiedGroupCard 路径（mergeSearchResults -> snippetText -> markParts）
  const merged = mergeSearchResults({
    recent: recentGroups,
    history: historyRes,
    recentTerms: searchTerms('熔断'),
  });
  const recentHit = merged.groups.find((g) => g.topic_key === 'k_recent_md').hits[0];
  const oldHit = merged.groups.find((g) => g.topic_key === 'k_old_md').hits[0];
  const cleanedRecent = snippetText(recentHit.snippet);
  const cleanedOld = snippetText(oldHit.snippet);
  assert.equal(cleanedRecent, turnItems[0].sub, '搜索页与 ⌘K 对同一条近期摘录的清洗结果一致');
  assert.equal(cleanedOld, turnItems[1].sub, '搜索页与 ⌘K 对同一条更早摘录的清洗结果一致');
  assert.deepEqual(
    markParts(cleanedRecent, searchTerms('熔断 quickSwitch.ts')).filter(([, hit]) => hit).map(([p]) => p),
    ['熔断', 'quickSwitch.ts'],
  );
  assert.deepEqual(
    markParts(cleanedOld, merged.historyTerms).filter(([, hit]) => hit).map(([p]) => p),
    ['熔断', '回滚'],
  );
});

test('静态源码核查：不打字自动发、全进层样式、不暴露环境变量开关、Conversation 过滤 history_search', () => {
  const searchSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/cv/Search.tsx'), 'utf8');
  const qsSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/cv/QuickSwitch.tsx'), 'utf8');
  const convSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/cv/Conversation.tsx'), 'utf8');
  const hookSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/hooks/use-history-search.ts'), 'utf8');
  const apiSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/api/workbench.ts'), 'utf8');
  const cssSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/cv/history-search.css'), 'utf8');

  // 1) 入口按 settings.ops 门控，不引入环境变量开关
  assert.match(searchSrc, /historySearchSupported\(/);
  assert.match(qsSrc, /historySearchSupported\(/);
  assert.doesNotMatch(searchSrc + qsSrc + hookSrc, /VITE_HISTORY_SEARCH|COVEY_HISTORY_SEARCH/);

  // 2) 回车与手动按钮均支持，近期不足自动无缝衔接本机历史，服务端正式透传 scope='butler' 与翻页，onChange 不触发
  assert.match(searchSrc, /!e\.nativeEvent\.isComposing && !composing\.current && e\.keyCode !== 229/);
  assert.match(searchSrc, /silentTCode: true, silentTooShort: true/);
  assert.match(searchSrc, /data-testid="history-search-btn"/);
  assert.match(searchSrc, /data-testid="search-filters"/);
  assert.match(searchSrc, /data-testid="search-load-more"/);
  assert.match(searchSrc, /AUTO_HISTORY_THRESHOLD/);
  assert.match(searchSrc, /useCatalogNumber\(/);
  assert.match(qsSrc, /data-testid="qs-filters"/);
  assert.match(qsSrc, /QS_AUTO_HISTORY_THRESHOLD/);
  assert.match(hookSrc, /targetScope === 'butler' \? 'butler' : undefined/);
  assert.match(hookSrc, /loadMore/);
  assert.match(hookSrc, /\)\.catch\(\(\) => \{/);

  // 3) Conversation 过滤掉 history_search 发件行并展示第 N 轮提示条（兼容网页新建话题，不写死飞书原话题）
  assert.match(convSrc, /o\.kind !== 'history_search'/);
  assert.match(convSrc, /data-testid="search-round-note"/);
  assert.doesNotMatch(convSrc, /可在飞书原话题里看/);

  // 4) api/workbench.ts 支持 AbortSignal 取消
  assert.match(apiSrc, /postOutbox\([^)]*signal\?: AbortSignal/);
  assert.match(apiSrc, /fetchOutboxStatus\([^)]*signal\?: AbortSignal/);

  // 5) CSS 全进 @layer，无裸色值，转圈使用 spin-l；Search 与 quickSwitch 统一经 snippetText 清洗对话摘录
  assert.match(cssSrc, /^[\s\S]*@layer ui \{/);
  assert.doesNotMatch(cssSrc, /#[0-9a-fA-F]{3,8}\b/);
  assert.match(cssSrc, /animation:\s*spin-l\b/);
  const quickSwitchLogicSrc = fs.readFileSync(path.join(WEB_ROOT, 'client/src/cv/quickSwitch.ts'), 'utf8');
  assert.match(searchSrc, /<Marked text=\{snippetText\(h\.snippet\)\}/);
  assert.match(quickSwitchLogicSrc, /sub:\s*snippetText\(top\.snippet\)/);
  assert.match(quickSwitchLogicSrc, /sub:\s*snippetText\(g\.hits\[0\]\.snippet\)/);

  // 6) 二轮与三轮审查回归守卫：旧 Bridge 能力标记降级、isPlaceholderData 占位防串台、HScroll 移动端横滑、手机端 16px 防缩放、不绕过自动历史阈值、无滚底风暴
  assert.match(searchSrc, /historySearchV2Supported\(/);
  assert.match(qsSrc, /historySearchV2Supported\(/);
  assert.match(searchSrc, /isPlaceholderData/);
  assert.match(qsSrc, /isPlaceholderData/);
  assert.match(searchSrc, /<HScroll\s+className="sr-filter-scroll"/);
  assert.match(searchSrc, /data-testid="search-scan-truncated"/);
  assert.match(qsSrc, /<HScroll\s+className="qs-filters-hs"/);
  assert.match(hookSrc, /!v2 && nf\.layer === 'butler'/);
  assert.match(hookSrc, /HISTORY_SEARCH_OFFSET_MOST/);
  assert.match(hookSrc, /loadMoreError/);
  assert.match(qsSrc, /failedOffsetRef/);
  assert.match(qsSrc, /!serverLoadError/);
  assert.match(cssSrc, /\.cv\.m\s+\.qs-filter-sel\s*\{[^}]*font-size:\s*var\(--fs-input\)/);
  assert.doesNotMatch(searchSrc, /单页上限/);
});

test('二轮回归：旧 Bridge 缺少 history_search_v2 时降级最小载荷与 2 字下限，且 ⌘K 翻页 turnsCap 不吞已加载组', async () => {
  const { historySearchV2Supported } = await import('@client/src/cv/historySearch');
  assert.equal(historySearchV2Supported(['history_search']), false);
  assert.equal(historySearchV2Supported(['history_search', 'history_search_v2']), true);
  assert.equal(checkHistorySearchQuery('锁', true).ok, true);
  assert.equal(checkHistorySearchQuery('锁', false).ok, false);
  assert.equal(checkHistorySearchQuery('锁', false).reason, 'too_short');
  assert.equal(checkHistorySearchQuery('锁超时', false).ok, true);

  // 旧 Bridge 降级请求只发 {query, project_key, limit}，不发 scope/layer/status/time/after/desk/offset
  const legacyReq = buildHistorySearchRequest('op-legacy', '锁超时', {
    projectKey: 'p123456',
    scope: 'butler',
    layer: 'butler',
    status: 'stopped',
    time: '7d',
    after: 1000,
    desk: 'closed',
    offset: 20,
    limit: 20,
    v2: false,
  });
  assert.deepEqual(legacyReq.payload, { query: '锁超时', project_key: 'p123456', limit: 20 });

  // ⌘K 翻页后 30 组 history 结果全部露出，不被 turnsCap=12/24 吞掉
  const manyHistoryGroups = Array.from({ length: 30 }, (_, idx) => ({
    topic_key: `kh_${idx}`,
    number: 500 + idx,
    title: `历史对话 ${idx}`,
    kind: 'topic',
    project_key: null,
    chat: '',
    on_page: false,
    count: 1,
    at: 1_790_000_000 + idx,
    hits: [{ job_id: `jh_${idx}`, turn: 1, role: 'agent', where: '结果', snippet: `命中翻页词 ${idx}`, at: 1_790_000_000 + idx, archived: true }],
  }));
  const secs = quickSections({
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: { terms: ['翻页词'], groups: [], projects: [], archived: [], more: false },
    now: 1_796_401_000,
    q: '翻页词',
    canHistorySearch: true,
    historyV2: true,
    history: sampleResult({ terms: ['翻页词'], groups: manyHistoryGroups, total: 30, more: false }),
  });
  const turnItems = secs.find((s) => s.key === 'turns')?.items ?? [];
  assert.equal(turnItems.length, 30, '⌘K 历史翻页后 30 组应全部展示而非被截断在 12 条');
});

test('三轮回归：负向 groupProjectIds 消除冷启动清空与历史专项分裂；老 Bridge 未知状态归档按筛选拒收', () => {
  const now = 1_765_000_000;
  // 1) P1-1: 冷启动快照未到达（groupProjectIds 为空 Set）时，layer='project_topic' 保留服务端返回的专项话题，不误清空
  const coldStart = mergeSearchResults({
    recent: [{
      topic_key: 't_proj_cold',
      number: 901,
      title: '冷启动专项话题',
      kind: 'topic',
      project_key: 'p_managed_cold',
      fields: ['title'],
      count: 1,
      hits: [{ seq: 1, role: 'agent', by: null, snippet: '命中正文', at: now - 10 }],
      at: now - 10,
      chat: '',
      tone: 'done',
    }],
    history: null,
    scope: 'all',
    filters: { layer: 'project_topic' },
    now,
    projectIds: new Set(),
    groupProjectIds: new Set(),
    snapTopics: new Map(),
  });
  assert.deepEqual(coldStart.groups.map((g) => g.topic_key), ['t_proj_cold']);

  // 已删/历史专项老话题（不在当前 snap.projects 中，也不在 groupProjectIds 中）：归 project_topic，不渗入 topic
  const histTopic = {
    topic_key: 't_deleted_proj',
    number: 902,
    title: '历史专项老话题',
    kind: 'topic',
    project_key: 'p_deleted_old',
    fields: ['title'],
    count: 1,
    hits: [{ seq: 1, role: 'agent', by: null, snippet: '历史正文', at: now - 20 }],
    at: now - 20,
    chat: '',
    tone: 'done',
  };
  const lightGroupTopic = {
    topic_key: 't_light_grp',
    number: 903,
    title: '轻分组话题',
    kind: 'topic',
    project_key: 'grp_notes',
    fields: ['title'],
    count: 1,
    hits: [{ seq: 1, role: 'agent', by: null, snippet: '轻分组正文', at: now - 15 }],
    at: now - 15,
    chat: '',
    tone: 'done',
  };
  const groupProjectIds = new Set(['grp_notes']);
  assert.deepEqual(
    mergeSearchResults({ recent: [histTopic, lightGroupTopic], history: null, filters: { layer: 'topic' }, now, groupProjectIds }).groups.map((g) => g.topic_key),
    ['t_light_grp'],
  );
  assert.deepEqual(
    mergeSearchResults({ recent: [histTopic, lightGroupTopic], history: null, filters: { layer: 'project_topic' }, now, groupProjectIds }).groups.map((g) => g.topic_key),
    ['t_deleted_proj'],
  );

  // 2) P1-4: 老 Bridge（historyV2=false 或省略）返回不在 snapTopics 中的归档老话题时，status/desk 筛选严格拒收；historyV2=true 时信任服务端筛选放行
  const archivedHistory = {
    terms: ['检索'],
    groups: [{
      topic_key: 't_old_archived',
      number: 55,
      title: '老的归档话题',
      kind: 'topic',
      project_key: null,
      chat: '',
      count: 1,
      at: now - 100,
      hits: [{ job_id: '55', turn: 1, role: 'agent', where: '结果', snippet: '检索完成', at: now - 100, archived: true }],
    }],
    total: 1,
    more: false,
    archive: 'searched',
    archive_note: '',
    ms: 5,
  };
  assert.equal(
    mergeSearchResults({ recent: [], history: archivedHistory, filters: { status: 'stopped' }, now, snapTopics: new Map(), historyV2: false }).groups.length,
    0,
  );
  assert.equal(
    mergeSearchResults({ recent: [], history: archivedHistory, filters: { desk: 'closed' }, now, snapTopics: new Map(), historyV2: false }).groups.length,
    0,
  );
  assert.equal(
    mergeSearchResults({ recent: [], history: archivedHistory, filters: { status: 'stopped' }, now, snapTopics: new Map(), historyV2: true }).groups.length,
    1,
  );
});

test('手机搜索页占位省略与作用域/筛选行横滚右缘渐变提示守卫', () => {
  const searchTsx = fs.readFileSync(new URL('../client/src/cv/Search.tsx', import.meta.url), 'utf8');
  const searchCss = fs.readFileSync(new URL('../client/src/cv/search.css', import.meta.url), 'utf8');
  const hsCss = fs.readFileSync(new URL('../client/src/cv/history-search.css', import.meta.url), 'utf8');

  assert.match(searchTsx, /desktop\s*\?\s*'搜标题、要点、正文、产物名、仓库、提交号或 T 号，空格分开几个词'\s*:\s*'搜标题、正文、仓库或 T 号'/u, '手机端搜索框占位文案须缩短以防硬裁半字');
  assert.match(searchTsx, /className="sr-scopes-wrap"/u, '作用域芯片条须包有定位容器以承接右缘渐隐提示');
  assert.match(searchCss, /\.cv\s+\.sr-in\s+input::placeholder\s*\{[^}]*text-overflow:\s*ellipsis/u, '搜索占位符须支持溢出省略');
  assert.match(hsCss, /\.cv\.m\s+\.sr-scopes-wrap:has\(>\s*\.m-hs\[data-fade~="end"\]\)::after/u, '手机作用域芯片条须在可横滑时显示右缘渐变提示');
  assert.match(hsCss, /\.cv\.m\s+\.sr-filter-group:has\(>\s*\.m-hs\[data-fade~="end"\]\)::after/u, '手机层级与状态筛选行须在可横滑时显示右缘渐变提示');
});
