// 编号总账（v98 + v103 统一话题界面）的形状校验、看板一行入口与全部话题页底部去向单测：
// 1. 服务端 GET /api/ledger 与网页前端均经 web/shared/topicLedger.ts 的 ledgerOf 校验；
// 2. 看板状态机（web/client/src/cv/boardLedger.ts）收拢为一行「全部话题 N 个」，仅 unlisted/missing > 0 时给看板提醒；
// 3. 完整编号去向与编号前老话题落到全部话题页（/topics）底部小字，文案零「历史目录/搜回/取回」残留。
// 跑：npm run test:ledger
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { ledgerOf } from '../shared/topicLedger.ts';
import { LEDGER_ROWS } from '../shared/api.interface.ts';
import {
  deriveBoardLedgerView,
  formatCount,
  formatTopicNo,
} from '../client/src/cv/boardLedger.ts';
import {
  BOARD_LIVE_TONES,
  buildBoardLiveSummary,
  computeMobileBoardCounts,
  shouldShowBoardEmpty,
} from '../client/src/cv/mobileLobby.ts';

const good = () => ({
  latest: 10,
  rows: { board: 4, archive: 1, lead: 1, empty: 1, outside: 2, unlisted: 1, missing: 0 },
  outside: { group: 1, answer_only: 1 },
  old_on_board: 3,
});

const realNormal = () => ({
  latest: 2190,
  rows: { board: 1747, archive: 231, lead: 16, empty: 33, outside: 163, unlisted: 0, missing: 0 },
  outside: { group: 147, proxy: 9, answer_only: 7 },
  old_on_board: 78,
});

test('a ledger whose rows add up to the latest number comes through as it is', () => {
  assert.deepEqual(ledgerOf(good()), good());
});

test('rows that do not add up, a row missing or a count that is no count read as no ledger', () => {
  assert.equal(ledgerOf({ ...good(), latest: 11 }), null);
  const missingRow = good();
  delete missingRow.rows.missing;
  assert.equal(ledgerOf(missingRow), null);
  assert.equal(ledgerOf({ ...good(), old_on_board: -1 }), null);
  assert.equal(ledgerOf({ ...good(), rows: { ...good().rows, board: 4.5 } }), null);
  assert.equal(ledgerOf(null), null);
  assert.equal(ledgerOf('x'), null);
});

test('only the known channels of the outside row are kept, and none of zero', () => {
  const led = ledgerOf({ ...good(), outside: { group: 1, answer_only: 1, proxy: 0, elsewhere: 5 } });
  assert.deepEqual(led.outside, { group: 1, answer_only: 1 });
});

test('数字格式：T 号绝不带千分位逗号，纯计数带千分位', () => {
  assert.equal(formatTopicNo(2190), 'T2190');
  assert.equal(formatTopicNo(10000), 'T10000');
  assert.equal(formatTopicNo(18), 'T18');
  assert.equal(formatCount(1825), '1,825');
  assert.equal(formatCount(0), '0');
  assert.equal(formatCount(-5), '0');
});

test('状态 1（常态无异常）：看板只露「全部话题 N 个」不提醒，页底摘要与七行去向准确且无旧说法', () => {
  const view = deriveBoardLedgerView({
    ledger: realNormal(),
    loading: false,
    snapshotBoardTotal: 1825,
    allTopicsTotal: 2056,
  });
  assert.equal(view.mode, 'normal');
  assert.equal(view.dotTone, 'ok');
  assert.equal(view.allTotal, 2056);
  assert.equal(view.boardTotal, 1825);
  assert.equal(view.diff, 443);
  assert.equal(view.alertCount, 0);
  assert.equal(view.rowSum, 2190);
  assert.equal(view.boardEntryText, '全部话题 2,056 个');
  assert.equal(view.boardAlertText, null, '常态没列上和空号均为 0，看板不弹提醒');
  assert.match(view.topicsFooterSummary, /^编号至 T2190 · 话题 2,056（含编号前 78）/u);
  assert.match(view.topicsFooterSummary, /别的渠道 163（群聊 147 \/ 代答 9 \/ 直答 7）/u);
  assert.deepEqual(view.rows.map((r) => r.key), [...LEDGER_ROWS]);

  const boardRow = view.rows.find((r) => r.key === 'board');
  assert.equal(boardRow?.name, '近期对话');
  assert.equal(boardRow?.route, '/topics');

  const archiveRow = view.rows.find((r) => r.key === 'archive');
  assert.equal(archiveRow?.name, '更早话题');
  assert.equal(archiveRow?.route, '/topics');
  assert.doesNotMatch(`${archiveRow?.name} ${archiveRow?.desc}`, /历史目录|搜回|归档|30 天/u);

  const outsideRow = view.rows.find((r) => r.key === 'outside');
  assert.deepEqual(outsideRow?.outsideChips, [
    { kind: 'group', label: '群聊', count: 147 },
    { kind: 'proxy', label: '代答', count: 9 },
    { kind: 'answer_only', label: '直答', count: 7 },
  ]);

  const unlistedRow = view.rows.find((r) => r.key === 'unlisted');
  assert.equal(unlistedRow?.name, '没列上');
  assert.equal(unlistedRow?.isZero, true);
  assert.equal(unlistedRow?.isAlert, false);
  assert.equal(unlistedRow?.desc, '都已列进全部话题');

  const barTotal = view.barSegments.reduce((acc, s) => acc + s.count, 0);
  assert.equal(barTotal, 2190);
  assert.deepEqual(view.barSegments.map((s) => s.tone), ['board', 'archive', 'other']);
});

test('状态 2（异常核查态）：仅当没列上或空号 > 0 时产出看板提醒并进比例条待核查段', () => {
  const alertLedger = {
    latest: 2190,
    rows: { board: 1747, archive: 215, lead: 16, empty: 33, outside: 163, unlisted: 14, missing: 2 },
    outside: { group: 147, proxy: 9, answer_only: 7 },
    old_on_board: 78,
  };
  const view = deriveBoardLedgerView({
    ledger: alertLedger,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(view.mode, 'alert');
  assert.equal(view.dotTone, 'warn');
  assert.equal(view.alertCount, 16);
  assert.equal(view.rowSum, 2190);
  assert.equal(view.boardAlertText, '没列上 14 · 空号 2');
  assert.match(view.topicsFooterSummary, /没列上 14 · 空号 2/u);

  const unlistedRow = view.rows.find((r) => r.key === 'unlisted');
  const missingRow = view.rows.find((r) => r.key === 'missing');
  assert.equal(unlistedRow?.isAlert, true);
  assert.equal(unlistedRow?.desc, '还没列进全部话题');
  assert.equal(missingRow?.isAlert, true);
  assert.equal(missingRow?.desc, '建话题中断留下的空号');
  assert.deepEqual(view.barSegments.map((s) => s.tone), ['board', 'archive', 'other', 'warn']);

  const onlyMissing = deriveBoardLedgerView({
    ledger: { ...alertLedger, rows: { ...alertLedger.rows, archive: 229, unlisted: 0, missing: 2 } },
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(onlyMissing.boardAlertText, '空号 2');
});

test('状态 3（零差额小数据态与 0 条极简空部署）：无异常不提醒，无 0 值错链', () => {
  const cleanLedger = {
    latest: 18,
    rows: { board: 18, archive: 0, lead: 0, empty: 0, outside: 0, unlisted: 0, missing: 0 },
    outside: {},
    old_on_board: 0,
  };
  const view = deriveBoardLedgerView({
    ledger: cleanLedger,
    loading: false,
    snapshotBoardTotal: 18,
  });
  assert.equal(view.mode, 'clean');
  assert.equal(view.dotTone, 'ok');
  assert.equal(view.boardTotal, 18);
  assert.equal(view.allTotal, 18);
  assert.equal(view.boardAlertText, null);
  assert.equal(view.boardEntryText, '全部话题 18 个');
  const archiveRow = view.rows.find((r) => r.key === 'archive');
  assert.equal(archiveRow?.isZero, true);
  assert.equal(archiveRow?.route, undefined);

  const zeroLedger = {
    latest: 0,
    rows: { board: 0, archive: 0, lead: 0, empty: 0, outside: 0, unlisted: 0, missing: 0 },
    outside: {},
    old_on_board: 0,
  };
  const emptyView = deriveBoardLedgerView({
    ledger: zeroLedger,
    loading: false,
    snapshotBoardTotal: 0,
  });
  assert.equal(emptyView.mode, 'clean');
  assert.equal(emptyView.barSegments.length, 0);
  assert.equal(emptyView.topicsFooterSummary, '还没分过 T 号');
});

test('状态 4（首次加载中）与状态 5（接口降级态）：保留准数、看板不误告警、页底支持重试', () => {
  const loadingView = deriveBoardLedgerView({
    ledger: undefined,
    loading: true,
    snapshotBoardTotal: 1825,
    allTopicsTotal: 2056,
  });
  assert.equal(loadingView.mode, 'loading');
  assert.equal(loadingView.allTotal, 2056);
  assert.equal(loadingView.boardAlertText, null);
  assert.equal(loadingView.topicsFooterSummary, '编号去向核对中…');

  const fromNull = deriveBoardLedgerView({
    ledger: null,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromNull.mode, 'fallback');
  assert.equal(fromNull.boardTotal, 1825);
  assert.equal(fromNull.boardAlertText, null);
  assert.equal(fromNull.topicsFooterSummary, '编号去向暂不可用');

  const fromErr = deriveBoardLedgerView({
    ledger: realNormal(),
    loading: false,
    error: true,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromErr.mode, 'fallback');

  const broken = { ...realNormal(), latest: 9999 };
  const fromBroken = deriveBoardLedgerView({
    ledger: broken,
    loading: false,
    snapshotBoardTotal: 1825,
  });
  assert.equal(fromBroken.mode, 'fallback');
});

test('useLedger 托管前缀定时刷新：window.location.pathname 为 /app/x/ 时仍给 30 秒，保活隐藏时停轮询', () => {
  const hookPath = fileURLToPath(new URL('../client/src/hooks/use-settings-data.ts', import.meta.url));
  const { outputText } = ts.transpileModule(readFileSync(hookPath, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });

  const runUseLedger = (pathname, paneActive, enabled = true) => {
    const prevWindow = globalThis.window;
    globalThis.window = { location: { pathname } };
    let capturedOpts = null;
    try {
      const stubs = {
        '@tanstack/react-query': {
          keepPreviousData: Symbol('keepPreviousData'),
          useQueries: () => [],
          useQuery: (opts) => {
            capturedOpts = opts;
            return opts;
          },
        },
        '@client/src/api/workbench': {
          fetchSettings: () => null,
          fetchTidy: () => null,
          fetchLedger: () => null,
          fetchMemory: () => null,
          fetchMemoryKey: () => null,
          fetchUpgrade: () => null,
          fetchQuota: () => null,
          fetchSchedules: () => null,
        },
        '@client/src/lib/keepAlive': {
          usePaneActive: () => paneActive,
        },
        '@client/src/cv/deliveryPipeline': {
          pipelineNeedsFastPoll: () => false,
        },
        './query-shared': {
          KEEP_MS: 300_000,
          quietWhenHidden: (active) => (active ? {} : { notifyOnChangeProps: [] }),
        },
      };
      const mod = { exports: {} };
      const fakeRequire = (id) => {
        if (id in stubs) return stubs[id];
        throw new Error(`未提供 stub 的依赖：${id}`);
      };
      new Function('require', 'module', 'exports', outputText)(fakeRequire, mod, mod.exports);
      mod.exports.useLedger(enabled);
      const rawInterval = capturedOpts?.refetchInterval;
      const resolvedInterval = typeof rawInterval === 'function' ? rawInterval({}) : rawInterval;
      return { enabled: capturedOpts?.enabled, refetchInterval: resolvedInterval };
    } finally {
      if (prevWindow === undefined) delete globalThis.window;
      else globalThis.window = prevWindow;
    }
  };

  for (const pathname of ['/app/x/', '/app/app_local_review/', '/app/x/board', '/', '/board']) {
    const res = runUseLedger(pathname, true, true);
    assert.equal(res.enabled, true, `${pathname} 可见态应启用查询`);
    assert.equal(res.refetchInterval, 30_000, `${pathname} 可见态须给 30 秒定时刷新`);
  }

  const hidden = runUseLedger('/app/x/', false, true);
  assert.equal(hidden.enabled, false);
  assert.equal(hidden.refetchInterval, false);

  const waitingSnap = runUseLedger('/app/x/', true, false);
  assert.equal(waitingSnap.enabled, false);
});

test('前端接入守卫：看板收成一行入口，编号去向挂全部话题页底，零旧说法', () => {
  const api = readFileSync(new URL('../client/src/api/workbench.ts', import.meta.url), 'utf8');
  const ledgerFnMatch = api.match(/export async function fetchLedger\(\): Promise<TopicLedgerResponse>[\s\S]*?\n\}/u);
  assert.ok(ledgerFnMatch, 'workbench.ts 应导出 fetchLedger()');
  assert.match(ledgerFnMatch[0], /url:\s*'\/api\/ledger'/u);
  assert.match(ledgerFnMatch[0], /return ledgerOf\(res\.data\)/u);

  const board = readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  assert.match(board, /const ledgerQuery = useLedger\(Boolean\(snap\)\)/u);
  assert.match(board, /<BoardLedgerEntry\b/u);
  assert.doesNotMatch(board, /<BoardLedgerDrawer\b/u, '看板不再展开七行总账抽屉');

  const topicsPage = readFileSync(new URL('../client/src/cv/TopicsPage.tsx', import.meta.url), 'utf8');
  assert.match(topicsPage, /<TopicsLedgerFooter\b/u);
  assert.match(topicsPage, /ledgerQuery\.refetch\(\)/u);

  const comp = readFileSync(new URL('../client/src/cv/BoardLedger.tsx', import.meta.url), 'utf8');
  assert.match(comp, /data-testid="board-ledger-retry"/u);
  assert.match(comp, /重新获取/u);
  assert.doesNotMatch(comp, /历史目录|取回|看板实显|严丝合缝/u);
});

test('旧版看板顶部状态胶囊只留活态计数：与彩色进度条及手机 4 格 KPI 同源，剔除残缺历史态', () => {
  const NOW = 1_760_000_000;
  const mkTopic = (key, extra = {}) => ({
    key,
    kind: 'topic',
    number: Number(key.replace(/\D/gu, '')) || 1,
    title: key,
    updated_at: NOW - 60,
    state: '做完',
    tone: 'done',
    unseen: false,
    project_key: null,
    ...extra,
  });

  // 1) 常规混合场景：全部 6 类活态 + 大量近期历史态（做完 / 已停止 / 空闲）
  const mixedSnap = {
    projects: [
      { key: 'p-halted', title: '护栏停住专项', status: '停住', status_reason: 'token 用完了', updated_at: NOW - 30 },
    ],
    topics: [
      mkTopic('t1', { tone: 'waiting', state: '等你' }),
      mkTopic('t2', { tone: 'stopped', state: '停住了', board: 'stopped', latest_status: 'failed' }),
      mkTopic('t3', { tone: 'stuck', state: '可能卡住', running: true, maybe_stuck: true, progress: { phase: '运行', started_at: NOW - 900 } }),
      mkTopic('t4', { tone: 'result', state: '有结果', unseen: true }),
      mkTopic('t5', { tone: 'running', state: '在做', running: true }),
      mkTopic('t6', { tone: 'queued', state: '排队', running: true, queued: true }),
      mkTopic('t7', { tone: 'done', state: '做完' }),
      mkTopic('t8', { tone: 'done', state: '做完' }),
      mkTopic('t9', { tone: 'cancelled', state: '已停止', latest_status: 'cancelled' }),
      mkTopic('t10', { tone: 'idle', state: '空闲' }),
    ],
    questions: [
      { key: 'q1', topic_key: 't1', token: 'tok1', state: 'open', questions: [{ id: 'a', question: '确认吗？', options: [{ label: '确认（推荐）' }] }] },
    ],
  };
  const tidy = { proposals: [{ id: 'prop-1', state: 'open' }] };
  const mc = computeMobileBoardCounts(mixedSnap, NOW, true, tidy);
  assert.equal(mc.queuedCount, 1);
  assert.equal(mc.runningOnlyCount, 1);
  assert.equal(mc.runningCount, 2);

  const summary = buildBoardLiveSummary(mc);
  assert.deepEqual([...BOARD_LIVE_TONES], ['waiting', 'stopped', 'stuck', 'result', 'running', 'queued']);
  assert.deepEqual(summary.counts, [
    ['waiting', 2],
    ['stopped', 2],
    ['stuck', 1],
    ['result', 1],
    ['running', 1],
    ['queued', 1],
  ]);
  assert.deepEqual(summary.stateParts, summary.counts);
  assert.deepEqual(summary.mobileKpi, { waiting: 2, stoppedAndStuck: 3, result: 1, running: 2 });
  const sumPairs = (pairs) => pairs.reduce((acc, [, n]) => acc + n, 0);
  const mobileSum = summary.mobileKpi.waiting + summary.mobileKpi.stoppedAndStuck + summary.mobileKpi.result + summary.mobileKpi.running;
  assert.equal(sumPairs(summary.counts), summary.liveTotal);
  assert.equal(sumPairs(summary.stateParts), summary.liveTotal);
  assert.equal(mobileSum, summary.liveTotal);
  assert.equal(summary.liveTotal, 8);
  for (const [tone] of summary.counts) {
    assert.ok(!['done', 'cancelled', 'idle'].includes(tone), `顶部胶囊不得包含残缺历史态 ${tone}`);
  }

  // 2) 冷启缓存态（live=false）：不报 stuck，胶囊与进度条同步省略 stuck
  const cachedSummary = buildBoardLiveSummary(computeMobileBoardCounts(mixedSnap, NOW, false, tidy));
  assert.equal(cachedSummary.counts.some(([tone]) => tone === 'stuck'), false);
  assert.equal(sumPairs(cachedSummary.counts), sumPairs(cachedSummary.stateParts));
  assert.equal(cachedSummary.mobileKpi.stoppedAndStuck, 2);

  // 3) 线上高频场景：只有 6 个在做 + 53 个做完 + 54 个已停止 + 3 个空闲，顶部仅留 4 枚常驻活态胶囊
  const busyWithHistory = {
    projects: [],
    questions: [],
    topics: [
      ...Array.from({ length: 6 }, (_, i) => mkTopic(`run-${i + 1}`, { number: i + 1, tone: 'running', state: '在做', running: true })),
      ...Array.from({ length: 53 }, (_, i) => mkTopic(`done-${i + 1}`, { number: 100 + i, tone: 'done', state: '做完' })),
      ...Array.from({ length: 54 }, (_, i) => mkTopic(`cancel-${i + 1}`, { number: 200 + i, tone: 'cancelled', state: '已停止', latest_status: 'cancelled' })),
      ...Array.from({ length: 3 }, (_, i) => mkTopic(`idle-${i + 1}`, { number: 300 + i, tone: 'idle', state: '空闲' })),
    ],
  };
  const busySummary = buildBoardLiveSummary(computeMobileBoardCounts(busyWithHistory, NOW, true));
  assert.deepEqual(busySummary.counts, [
    ['waiting', 0],
    ['stopped', 0],
    ['result', 0],
    ['running', 6],
  ]);
  assert.deepEqual(busySummary.stateParts.filter(([, n]) => n > 0), [['running', 6]]);
  assert.equal(busySummary.liveTotal, 6);

  // 4) 仅有排队任务（0 在做、2 排队）：常驻「在做 0」+ 按需「排队 2」，与手机 KPI「在做 2」总和一致
  const queuedOnly = {
    projects: [],
    questions: [],
    topics: [
      mkTopic('q1', { number: 1, tone: 'queued', state: '排队', running: true, queued: true }),
      mkTopic('q2', { number: 2, tone: 'queued', state: '排队', running: true, queued: true }),
    ],
  };
  const queuedSummary = buildBoardLiveSummary(computeMobileBoardCounts(queuedOnly, NOW, true));
  assert.deepEqual(queuedSummary.counts, [
    ['waiting', 0],
    ['stopped', 0],
    ['result', 0],
    ['running', 0],
    ['queued', 2],
  ]);
  assert.equal(queuedSummary.mobileKpi.running, 2);
  assert.equal(sumPairs(queuedSummary.counts), queuedSummary.liveTotal);
  assert.equal(sumPairs(queuedSummary.stateParts), queuedSummary.liveTotal);

  // 5) 空态 / 仅有历史话题 / 仅有活态话题：全量非空时不误报「还没有话题」
  assert.equal(shouldShowBoardEmpty({ snapshotTopicCount: 0, allTopicsTotal: 0, liveTotal: 0 }), true);
  assert.equal(shouldShowBoardEmpty({ snapshotTopicCount: 0, allTopicsTotal: 150, liveTotal: 0 }), false);
  assert.equal(shouldShowBoardEmpty({ snapshotTopicCount: 0, allTopicsTotal: 0, liveTotal: 1 }), false);
  assert.equal(shouldShowBoardEmpty({ snapshotTopicCount: 2, allTopicsTotal: 2, liveTotal: 2 }), false);
  assert.equal(shouldShowBoardEmpty({ snapshotTopicCount: 12, allTopicsTotal: 12, liveTotal: 0 }), false);
});

test('Board.tsx 活态顶部胶囊防漂移守卫：移除残缺历史态计算并同源驱动胶囊、进度条与空态', () => {
  const board = readFileSync(new URL('../client/src/cv/Board.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(board, /\b(?:doneCount|cancelledCount|idleCount)\b/u, 'Board.tsx 不得再计算近期快照局部历史计数');
  assert.doesNotMatch(board, /\['(?:done|cancelled|idle)',/u, 'Board.tsx 顶部胶囊不得再出现 done/cancelled/idle');
  assert.match(board, /\bbuildBoardLiveSummary\(mc\)/u, 'Board.tsx 须经 buildBoardLiveSummary 同源生成胶囊、进度条与手机 KPI');
  assert.match(board, /counts=\{liveSummary\.counts\}/u);
  assert.match(board, /stateParts=\{liveSummary\.stateParts\}/u);
  assert.match(board, /\bshouldShowBoardEmpty\(/u, 'Board.tsx 空态判断须兼顾全量总数与活态计数');
  assert.doesNotMatch(board, /\{!topics\.length\s*\?/u, 'Board.tsx 不得仅凭近期快照 !topics.length 误报还没有话题');
});
