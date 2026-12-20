// 统一话题界面核心纯逻辑单测：全量 T 号索引合并、catalogData 合并/检索/总数口径、专项全量成员计数与百轮到顶提示。
// 跑：node --import ./scripts/alias.mjs --test scripts/unified-topics.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { registerHooks } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  clearCatalogTopicIndex,
  mergeCatalogTopicIndex,
  syncTopicIndex,
  useTopicIndexStore,
} from '../client/src/lib/topicIndex.ts';
import {
  catalogHead,
  catalogMore,
  computeAllTopicsTotal,
  computeProjectTopicCounts,
  countOlder,
  matchCatalogTopics,
  mergeCatalogRows,
  olderCatalogRows,
} from '../client/src/data/catalogData.ts';
import { catalogRowToListRow } from '../client/src/cv/topicsList.ts';
import { olderBannerState } from '../client/src/cv/topicSlot.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

test('topicIndex 合并近期快照与全部索引：老 T 号可转链、同号以近期快照优先、清空可复原', () => {
  clearCatalogTopicIndex();
  syncTopicIndex([
    { key: 'snap-12', number: 12, kind: 'topic' },
    { key: 'snap-20', number: 20, kind: 'topic' },
  ]);
  const snapOnlySig = useTopicIndexStore.getState().sig;
  assert.equal(useTopicIndexStore.getState().byNumber.get(12), 'snap-12');
  assert.equal(useTopicIndexStore.getState().byNumber.get(3), undefined);

  // 合入更早话题索引：T3 补齐，T12 不覆盖快照里的 snap-12
  mergeCatalogTopicIndex([
    { key: 'old-3', number: 3 },
    { key: 'stale-12', number: 12 },
    { key: 'no-num', number: null },
  ]);
  const merged = useTopicIndexStore.getState();
  assert.equal(merged.byNumber.get(3), 'old-3');
  assert.equal(merged.byNumber.get(12), 'snap-12', '同号以近期快照优先');
  assert.equal(merged.byNumber.get(20), 'snap-20');

  // 重复合入同一批：表对象不变（Markdown 缓存不失效）
  mergeCatalogTopicIndex([{ key: 'old-3', number: 3 }]);
  assert.equal(useTopicIndexStore.getState(), merged);

  clearCatalogTopicIndex();
  assert.equal(useTopicIndexStore.getState().sig, snapOnlySig);
  assert.equal(useTopicIndexStore.getState().byNumber.get(3), undefined);
});

test('catalogData：分页合并去重、过滤更早行、多条件检索、全站与专项总数口径', () => {
  const row = (key, number, title, extra = {}) => ({
    key,
    number,
    title,
    project_key: null,
    essence: '',
    at: 1000,
    chat: '',
    ...extra,
  });

  const page1 = [
    row('k3', 30, '最新话题', { at: 3000 }),
    row('k2', 20, '日志排查', { project_key: 'p1', essence: '超时重试', at: 2000 }),
  ];
  const page2 = [
    row('k2', 20, '日志排查（新版）', { project_key: 'p1', essence: '超时重试', at: 2000 }),
    row('k1', 10, '老构建修复', { project_key: 'p2', at: 1000 }),
    row('g1', 15, '群聊巡检', { chat: 'c_team', at: 1500 }),
  ];
  const merged = mergeCatalogRows(page1, page2);
  assert.deepEqual(merged.map((r) => r.key), ['k3', 'k2', 'g1', 'k1']);
  assert.equal(merged[1].title, '日志排查（新版）');

  const older = olderCatalogRows(merged, new Set(['k3']));
  assert.deepEqual(older.map((r) => r.key), ['k2', 'g1', 'k1']);

  const projectTitles = new Map([['p1', '产品打磨'], ['p2', '工具链']]);
  // 标题 + 要点 + 专项名匹配
  assert.deepEqual(
    matchCatalogTopics(merged, new Set(['k3']), '产品 重试', { projectTitles }).map((r) => r.key),
    ['k2'],
  );
  // T 号精确匹配
  assert.deepEqual(
    matchCatalogTopics(merged, new Set(['k3']), 'T10', { projectTitles }).map((r) => r.key),
    ['k1'],
  );
  // 管家范围排除专项与群聊
  assert.deepEqual(
    matchCatalogTopics(merged, new Set(), '巡检', { projectKey: '__loose__', excludeGroups: true }).map((r) => r.key),
    [],
  );

  // 全站总数（老服务端不给更早数）：索引完整时加上快照里尚未进索引的新话题
  assert.equal(
    computeAllTopicsTotal({
      catalogReady: true,
      olderTotal: null,
      catalogTotal: 4,
      catalogComplete: true,
      catalogRows: merged,
      snapTopicKeys: ['k3', 'brand-new'],
      ledger: null,
    }),
    5,
  );
  // 知道准确更早数时：近期快照话题数 + 更早数，第一页就准（只拉到 1 行更早也一样）
  assert.equal(
    computeAllTopicsTotal({
      catalogReady: true,
      olderTotal: 3,
      catalogTotal: 4,
      catalogComplete: false,
      catalogRows: [merged[1]],
      snapTopicKeys: ['k3', 'brand-new'],
      ledger: null,
    }),
    5,
  );
  // 索引未就绪时退回总账（看板 + 更早 + 编号前）
  assert.equal(
    computeAllTopicsTotal({
      catalogReady: false,
      olderTotal: null,
      catalogTotal: null,
      catalogComplete: false,
      catalogRows: [],
      snapTopicKeys: ['k3'],
      ledger: {
        latest: 100,
        rows: { board: 40, archive: 50, lead: 2, empty: 3, outside: 5, unlisted: 0, missing: 0 },
        outside: { group: 5 },
        old_on_board: 4,
      },
    }),
    94,
  );

  // 专项总数：2 个近期（其中 1 个是还没跑任务的空话题）+ 服务端准确更早 8 个（已加载 3 个，另有 1 行同步时差还在近期里）= 10
  const recent = [{ key: 'r1' }, { key: 'r-empty' }];
  const projCat = [row('r1', 30, '近1'), row('o1', 11, '老1'), row('o2', 12, '老2'), row('o3', 13, '老3')];
  const counts = computeProjectTopicCounts(recent, projCat, 9, true);
  assert.equal(counts.olderRows.length, 3);
  assert.equal(counts.olderTotal, 8);
  assert.equal(counts.allTotal, 10);
  // 老服务端不给更早数：只数已加载的更早行，不把没翻到的当成更早
  assert.deepEqual(
    [computeProjectTopicCounts(recent, projCat, null, true).olderTotal, computeProjectTopicCounts(recent, projCat, null, true).allTotal],
    [3, 5],
  );
  // 拉齐后按已加载的更早行数
  assert.equal(computeProjectTopicCounts(recent, projCat, 9, false).olderTotal, 3);

  // catalogRowToListRow 生成干净直达链接，不带 ?fetch=1
  const listRow = catalogRowToListRow(page2[0], projectTitles);
  assert.equal(listRow.to, '/topics/k2');
  assert.equal(listRow.older, true);
  assert.equal(listRow.sub, '产品打磨 · 超时重试');
});

test('真数据比例：456 近期 + 0 更早的大专项四处稳显示 456，全站 1,950 近期 + 364 更早第一页就是 2,314，翻页不变', () => {
  const recent = Array.from({ length: 456 }, (_, i) => ({ key: `cov-${i}` }));
  // 服务端 older=1：这个专项没有更早成员，第一页 0 行、total 0、没有下一页
  const cov = computeProjectTopicCounts(recent, [], 0, false);
  assert.deepEqual([cov.olderTotal, cov.allTotal, cov.olderRows.length], [0, 456, 0]);

  const snapKeys = Array.from({ length: 1950 }, (_, i) => `r-${i}`);
  const olderRow = (i) => ({ key: `o-${i}`, number: i + 1, title: `更早 ${i}`, project_key: null, essence: '', at: 1000 - i, chat: '' });
  const first = Array.from({ length: 200 }, (_, i) => olderRow(i));
  const all = Array.from({ length: 364 }, (_, i) => olderRow(i));
  const totalOf = (rows, complete) => computeAllTopicsTotal({
    catalogReady: true,
    olderTotal: 364,
    catalogTotal: 2314,
    catalogComplete: complete,
    catalogRows: rows,
    snapTopicKeys: snapKeys,
    ledger: null,
  });
  assert.equal(totalOf(first, false), 2314, '第一页就是准确总数');
  assert.equal(totalOf(all, true), 2314, '拉齐后不变');
  assert.equal(countOlder(first, new Set(snapKeys), 364, false), 364, '「更早 N」第一页就是 364，不随翻页往下掉');
  assert.equal(countOlder(all, new Set(snapKeys), 364, true), 364);
});

test('olderBannerState：网页未包含更早对话时返回 capped，仅真到头且出现过续载条才返回 end', () => {
  const base = { loaded: true, canEarlier: false, hold: false, fetchingOlder: false, olderError: false, autoCapped: false };
  assert.equal(olderBannerState({ ...base, seen: false, capped: false }), 'hidden');
  assert.equal(olderBannerState({ ...base, seen: true, capped: false }), 'end');
  assert.equal(olderBannerState({ ...base, seen: false, capped: true }), 'capped');
  assert.equal(olderBannerState({ ...base, seen: true, capped: true }), 'capped');
  assert.equal(olderBannerState({ ...base, canEarlier: true, seen: true, capped: true }), 'more');
});

test('外壳与外围接入检查：预热退避续拉、仅拉齐才解除标签保护（abandoned 照旧保签）、手机不写失效路由、首页失败可重试、排除 topic_fetch 回执', () => {
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /useCatalogWarmup\(fetched\)/u);
  assert.match(shell, /for \(const k of catalogByKey\.keys\(\)\) topicKeys\.add\(k\)/u);
  assert.match(shell, /const catalogProtecting: boolean = !catalogComplete;/u, '仅在全部索引拉齐时解除保护，abandoned/未就绪/超页数时照旧保签');
  assert.doesNotMatch(shell, /warmupStatus !== 'abandoned'/u, '不得在预热放弃时解除已开老话题签保护');
  assert.doesNotMatch(shell, /&& catalogReady\s*&& catalogComplete\s*&& parsed\?\.type === 'topic'/u, '手机写 lastWorkPath 不得因等待拉齐而写入已删话题');

  const catalogHook = read('hooks/use-catalog.ts');
  assert.match(catalogHook, /export async function retryCatalog\(/u);
  assert.match(catalogHook, /if \(!cur\.next && cur\.error\)/u);
  assert.match(catalogHook, /if \(moreFlight && moreRound === catalogRound\) return moreFlight;\s*if \(cur\.complete \|\| !cur\.next\) return;/u, 'loadMoreCatalog 须先合流同一轮的在途 moreFlight，旧一轮的不合流');
  assert.match(catalogHook, /const advanced: boolean = after\.next !== prevCursor \|\| after\.rows\.length > prevRowCount;/u, '预热仅在游标或行数真实推进时计页');
  assert.match(catalogHook, /WARM_BACKOFF_MS/u);
  assert.match(catalogHook, /visibilitychange/u);
  assert.match(catalogHook, /activeKeyRef\.current !== reqKey/u, 'useProjectCatalog 须防切专项串行');

  const api = read('api/workbench.ts');
  assert.match(api, /catch \(err: unknown\)[\s\S]{0,220}status === 404 \|\| status === 501[\s\S]{0,80}EMPTY_CATALOG/u, 'fetchCatalog 须在 catch 中把 axios 404/501 温和降级');

  const topicsPage = read('cv/TopicsPage.tsx');
  assert.match(topicsPage, /onClick=\{\(\) => void retryCatalog\('user'\)\}/u);
  assert.match(topicsPage, /ledgerScrolledRef/u);
  assert.match(topicsPage, /if \(!showOlderBrowse \|\| atLedgerHash/u, '进入 #ledger 时暂停自动续载避免页底被推远');
  assert.doesNotMatch(topicsPage, /\}, \[loc\.hash, data\]\)/u, '#ledger 滚动依赖不得包含 data');

  const conv = read('cv/Conversation.tsx');
  assert.match(conv, /o\.kind !== 'topic_fetch'/u, 'recentOps 须过滤 topic_fetch 避免露出已取回网页回执');
  assert.match(conv, /更早的对话没放到网页上，可以在飞书原话题里看/u);
  assert.doesNotMatch(conv, /网页仅显示最近 100 轮对话/u);

  const mem = read('cv/MemoryPanel.tsx');
  assert.match(mem, /<TopicChip\b/u);
  const chip = read('cv/TopicChip.tsx');
  assert.match(chip, /useTopicIndexStore/u);

  const aut = read('cv/settings/AutonomyScopePanel.tsx');
  assert.doesNotMatch(aut, /历史话题（不在近期快照中）/u);

  const brief = read('cv/ProjectBriefOne.tsx');
  assert.match(brief, /allTopicsTotal=\{displayTopicTotal\}/u);
  assert.match(brief, /data-testid="brief-all-topics-btn"/u);
  const projTopics = read('cv/ProjectTopicsView.tsx');
  assert.match(projTopics, /data-testid="project-topics-older"/u);
  assert.match(projTopics, /data-testid="project-topics-load-older"/u);
  assert.match(projTopics, /<h2>更早话题<\/h2>/u);
  assert.match(projTopics, /\{olderKnownTotal\}/u);
  assert.match(projTopics, /olderRows\.length/u);
});

test('loadMoreCatalog 与后台预热并发撞车时合流等待在途请求，不空耗页数额度且能完整拉齐', async () => {
  // 通过 Node 原生 module hook 拦截 @lark-apaas/client-toolkit，避免测试环境拉起浏览器 BatchLogger
  const mockSpec = 'mock:axios-for-backend';
  let mockHandler = null;
  globalThis.__TEST_AXIOS_BACKEND__ = (cfg) => mockHandler(cfg);
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === '@lark-apaas/client-toolkit/utils/getAxiosForBackend') {
        return { url: mockSpec, shortCircuit: true };
      }
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url === mockSpec) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const axiosForBackend = Object.assign((cfg) => globalThis.__TEST_AXIOS_BACKEND__(cfg), { getUri: (c) => c.url });',
        };
      }
      return nextLoad(url, context);
    },
  });

  const {
    ensureCatalogFirstPage,
    loadMoreCatalog,
    startCatalogWarmup,
    useCatalogStore,
  } = await import('../client/src/hooks/use-catalog.ts');
  const pages = {
    first: {
      rows: [{ key: 'k3', number: 3, title: '三', project_key: null, essence: '', at: 3000, chat: '' }],
      next: 'c1',
      total: 3,
      ready: true,
    },
    c1: {
      rows: [{ key: 'k2', number: 2, title: '二', project_key: null, essence: '', at: 2000, chat: '' }],
      next: 'c2',
      total: 3,
      ready: true,
    },
    c2: {
      rows: [{ key: 'k1', number: 1, title: '一', project_key: null, essence: '', at: 1000, chat: '' }],
      next: null,
      total: 3,
      ready: true,
    },
  };
  let calls = 0;
  mockHandler = async (config) => {
    calls += 1;
    const before = config.params?.before;
    const data = before ? pages[before] : pages.first;
    // 故意制造 80ms 延迟，模拟慢接口下滚动续载与预热并发撞车
    await new Promise((r) => setTimeout(r, 80));
    return { status: 200, statusText: 'OK', headers: {}, config, data };
  };
  try {
    clearCatalogTopicIndex();
    useCatalogStore.setState({
      rows: [],
      byKey: new Map(),
      olderTotal: null,
      allTotal: null,
      next: null,
      ready: false,
      fetched: false,
      complete: false,
      warmupStatus: 'idle',
      loading: false,
      loadingMore: false,
      error: false,
      fetchedAt: 0,
    });
    await ensureCatalogFirstPage('user', true);
    assert.equal(useCatalogStore.getState().next, 'c1');

    // 模拟全部话题页滚底触发 loadMoreCatalog，同时预热或另一处再次并发调用 loadMoreCatalog
    let warmJoinedEarly = false;
    const pScroll = loadMoreCatalog(20, 'user');
    const pWarmJoin = loadMoreCatalog(200, 'prefetch').then(() => {
      warmJoinedEarly = true;
    });
    // 慢接口 80ms 内，合流调用绝不能因 cur.loadingMore 立刻空返回
    await new Promise((r) => setTimeout(r, 25));
    assert.equal(warmJoinedEarly, false, '并发调用必须等待在途 moreFlight 完成，不得因 loadingMore 提前空返回');
    await Promise.all([pScroll, pWarmJoin]);
    assert.equal(warmJoinedEarly, true);
    assert.equal(calls, 2, '首页 1 次 + 并发合流续载仅 1 次请求');
    assert.equal(useCatalogStore.getState().next, 'c2');

    // 再启动后台预热并立刻与一次手动 loadMoreCatalog 撞车，最终应完整拉齐为 complete
    startCatalogWarmup();
    await loadMoreCatalog(20, 'user');
    for (let i = 0; i < 40 && !useCatalogStore.getState().complete; i += 1) {
      await new Promise((r) => setTimeout(r, 25));
    }
    const finalState = useCatalogStore.getState();
    assert.equal(finalState.complete, true, '并发续载下预热不得空耗提前放弃');
    assert.equal(finalState.warmupStatus, 'complete');
    assert.equal(finalState.rows.length, 3);
    assert.equal(calls, 3, '三页数据总共只发 3 次请求，无重复空打');
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('全局索引只拉更早（older=1）：第一页带准确更早数与索引总数，364 个更早两页拉齐；老服务端不回 catalog_total 时不把 total 当更早数', async () => {
  const mockSpec = 'mock:axios-for-backend-older';
  let mockHandler = null;
  globalThis.__TEST_AXIOS_BACKEND__ = (cfg) => mockHandler(cfg);
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === '@lark-apaas/client-toolkit/utils/getAxiosForBackend') return { url: mockSpec, shortCircuit: true };
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url === mockSpec) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const axiosForBackend = Object.assign((cfg) => globalThis.__TEST_AXIOS_BACKEND__(cfg), { getUri: (c) => c.url });',
        };
      }
      return nextLoad(url, context);
    },
  });
  const { ensureCatalogFirstPage, startCatalogWarmup, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const reset = () => useCatalogStore.setState({
    rows: [], byKey: new Map(), olderTotal: null, allTotal: null, next: null, ready: false, fetched: false, complete: false,
    warmupStatus: 'idle', loading: false, loadingMore: false, error: false, fetchedAt: 0,
  });
  const olderRow = (i) => ({ key: `o-${i}`, number: i + 1, title: `更早 ${i}`, project_key: null, essence: '', at: 10_000 - i, chat: '' });
  const asked = [];
  try {
    mockHandler = async (config) => {
      asked.push({ ...config.params });
      const data = config.params?.before
        ? { rows: Array.from({ length: 164 }, (_, i) => olderRow(200 + i)), next: null, total: null, catalog_total: null, ready: true }
        : { rows: Array.from({ length: 200 }, (_, i) => olderRow(i)), next: 'c1', total: 364, catalog_total: 2314, ready: true };
      return { status: 200, statusText: 'OK', headers: {}, config, data };
    };
    clearCatalogTopicIndex();
    reset();
    startCatalogWarmup();
    for (let i = 0; i < 80 && !useCatalogStore.getState().complete; i += 1) await new Promise((r) => setTimeout(r, 25));
    const st = useCatalogStore.getState();
    assert.deepEqual([st.complete, st.rows.length, st.olderTotal, st.allTotal], [true, 364, 364, 2314]);
    assert.equal(asked.length, 2, '364 个更早话题两页拉齐');
    assert.ok(asked.every((p) => p.older === 1), '首页和续页都带 older=1');
    assert.equal(useTopicIndexStore.getState().byNumber.get(300), 'o-299', '更早 T 号并进小表');

    // 老服务端不认 older：回全部行、total 是索引总数、没有 catalog_total
    mockHandler = async (config) => ({
      status: 200, statusText: 'OK', headers: {}, config,
      data: { rows: [olderRow(0)], next: 'c1', total: 2314, ready: true },
    });
    reset();
    await ensureCatalogFirstPage('user', true);
    const legacy = useCatalogStore.getState();
    assert.deepEqual([legacy.olderTotal, legacy.allTotal], [null, 2314]);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('近期话题掉出快照（索引已拉齐、只有更早行）：先拿上一份快照补成更早行，签、页头、T 号和更早数都不断；核实后换成服务端的行，真删了的拿掉', async () => {
  const mockSpec = 'mock:axios-for-backend-dropped';
  let mockHandler = null;
  globalThis.__TEST_AXIOS_BACKEND__ = (cfg) => mockHandler(cfg);
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === '@lark-apaas/client-toolkit/utils/getAxiosForBackend') return { url: mockSpec, shortCircuit: true };
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url === mockSpec) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const axiosForBackend = Object.assign((cfg) => globalThis.__TEST_AXIOS_BACKEND__(cfg), { getUri: (c) => c.url });',
        };
      }
      return nextLoad(url, context);
    },
  });
  const { adoptDroppedTopics, startCatalogWarmup, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const reset = (extra = {}) => useCatalogStore.setState({
    rows: [], byKey: new Map(), olderTotal: null, allTotal: null, next: null, ready: false, fetched: false, complete: false,
    warmupStatus: 'idle', loading: false, loadingMore: false, error: false, fetchedAt: 0, droppedSeq: 0, ...extra,
  });
  const cat = (key, number, title, at, project_key = null) => ({ key, number, title, project_key, essence: '', at, chat: '' });
  const snap = (key, number, title, updated_at, project_key = 'p1') => ({ key, number, title, kind: 'topic', project_key, updated_at });
  // 近期快照：T10 留在近期；T11、T12、T13 这次掉出去。T11 服务端第一页就有，T13 不在第一页、按号查得到，T12 真删了（索引行也没了）
  const prev = [snap('r-10', 10, '近期十', 9_000), snap('r-11', 11, '近期十一', 8_000), snap('r-12', 12, '近期十二', 7_900), snap('r-13', 13, '近期十三', 7_800)];
  const next = [prev[0]];
  let dropped = false;
  const asked = [];
  try {
    mockHandler = async (config) => {
      const p = { ...config.params };
      asked.push(p);
      let data;
      if (p.number !== undefined) {
        data = { rows: Number(p.number) === 13 ? [cat('r-13', 13, '服务端十三', 7_800, 'p1')] : [], next: null, total: 0, ready: true };
      } else if (p.before === 'c2') {
        data = { rows: [cat('o-2', 2, '更早二', 2_000), cat('o-3', 3, '更早三', 1_000)], next: null, total: null, catalog_total: null, ready: true };
      } else if (p.before) {
        data = { rows: [cat('o-3', 3, '更早三', 1_000)], next: null, total: null, catalog_total: null, ready: true };
      } else if (!dropped) {
        data = { rows: [cat('o-1', 1, '更早一', 3_000), cat('o-2', 2, '更早二', 2_000)], next: 'c1', total: 3, catalog_total: 7, ready: true };
      } else {
        // 服务端数更早数时 T13 还没算进去（4 个），按号单查时已经查得到
        data = { rows: [cat('r-11', 11, '服务端十一', 8_000, 'p1'), cat('o-1', 1, '更早一', 3_000)], next: 'c2', total: 4, catalog_total: 6, ready: true };
      }
      return { status: 200, statusText: 'OK', headers: {}, config, data };
    };
    clearCatalogTopicIndex();
    syncTopicIndex(prev);
    reset();
    startCatalogWarmup();
    for (let i = 0; i < 80 && !useCatalogStore.getState().complete; i += 1) await new Promise((r) => setTimeout(r, 25));
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().olderTotal], [true, 3]);
    asked.length = 0;

    // 快照换代：先补行再换 T 号表近期层（use-snapshot.ts 的顺序）
    dropped = true;
    adoptDroppedTopics(prev, next);
    syncTopicIndex(next);
    const now = useCatalogStore.getState();
    const snapKeys = new Set(next.map((t) => t.key));
    const shellKeys = new Set([...snapKeys, ...now.byKey.keys()]);
    assert.ok(['r-11', 'r-12', 'r-13'].every((k) => shellKeys.has(k)), '外壳清理标签时三个掉出去的话题都还算有效，签不关');
    assert.deepEqual([now.byKey.get('r-11').number, now.byKey.get('r-11').title, now.byKey.get('r-11').project_key], [11, '近期十一', 'p1'], '话题页页头拿得到号和标题');
    assert.equal(useTopicIndexStore.getState().byNumber.get(11), 'r-11', '正文 T11 仍然转链');
    assert.equal(now.olderTotal, 6, '更早数跟着加 3');
    assert.equal(countOlder(now.rows, snapKeys, now.olderTotal, now.complete), 6, '/topics 更早段多出这 3 个，不重复');
    assert.equal(now.complete, true);

    // 核实：强制重拉第一页（T11 换成服务端的行，拿到新的更早数 4），T12、T13 按号单查。新首页带下一页，按它的游标重新分页，
    // 后台接着翻完 c2 再对齐；T12、T13 核实有结论前对齐不拿掉它们
    for (let i = 0; i < 120 && (useCatalogStore.getState().byKey.has('r-12') || !useCatalogStore.getState().complete); i += 1) {
      await new Promise((r) => setTimeout(r, 25));
    }
    const done = useCatalogStore.getState();
    assert.equal(done.byKey.get('r-11').title, '服务端十一');
    assert.equal(done.byKey.get('r-13').title, '服务端十三', '第一页没有的按号查到，换成服务端的行');
    assert.equal(done.byKey.has('r-12'), false, '真删了的（按号查不到）从索引里拿掉，外壳下次清理就关它的签');
    assert.equal(useTopicIndexStore.getState().byNumber.get(12), undefined, '真删了的 T12 不再转链');
    assert.equal(useTopicIndexStore.getState().byNumber.get(13), 'r-13');
    assert.deepEqual([done.olderTotal, done.allTotal, done.complete], [4, 6, true], '更早数换成服务端的，重新翻完又拉齐');
    assert.deepEqual(done.rows.map((r) => r.key).sort(), ['o-1', 'o-2', 'o-3', 'r-11', 'r-13'], '按号核实过的 T13 翻完对齐时也留着');
    assert.equal(countOlder(done.rows, snapKeys, done.olderTotal, done.complete), 5);
    assert.deepEqual(asked.filter((p) => !p.before).map((p) => (p.number !== undefined ? `number=${p.number}` : `first older=${p.older}`)),
      ['first older=1', 'number=12', 'number=13'], '只重拉一次第一页，第一页已带回的 T11 不再单查');
    assert.deepEqual(asked.filter((p) => p.before).map((p) => p.before), ['c2'], '对不上的首页按它自己的游标续翻');
    assert.ok(asked.filter((p) => p.number !== undefined).every((p) => p.older === 1), '按号核实只认更早话题');

    // 第一页还没到、老服务端（不认 older，近期话题本来就在索引里）时不补
    reset({ fetched: true, ready: true, olderTotal: null, allTotal: 7 });
    adoptDroppedTopics(prev, next);
    assert.equal(useCatalogStore.getState().rows.length, 0);
    reset();
    adoptDroppedTopics(prev, next);
    assert.equal(useCatalogStore.getState().rows.length, 0);

    // 接线：快照落地时先补行、再换 T 号表近期层
    assert.match(read('hooks/use-snapshot.ts'), /adoptDroppedTopics\(prev\?\.topics, data\.topics\);\s*syncTopicIndex\(data\.topics\);/u);
    // 标签栏：不在快照里的话题签用索引行的号和标题，不露出话题 key
    assert.match(read('cv/PaneTabBar.tsx'), /const older: TopicCatalogRow \| undefined = t \? undefined : catalogByKey\.get\(tb\.key\);/u);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

/** 拦下 fetchCatalog 用的 axios：每个用例自己设 globalThis.__TEST_AXIOS_BACKEND__ */
function mockAxios(spec) {
  return registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier === '@lark-apaas/client-toolkit/utils/getAxiosForBackend') return { url: spec, shortCircuit: true };
      return nextResolve(specifier, context);
    },
    load(url, context, nextLoad) {
      if (url === spec) {
        return {
          format: 'module',
          shortCircuit: true,
          source: 'export const axiosForBackend = Object.assign((cfg) => globalThis.__TEST_AXIOS_BACKEND__(cfg), { getUri: (c) => c.url });',
        };
      }
      return nextLoad(url, context);
    },
  });
}

const ok = (config, data) => ({ status: 200, statusText: 'OK', headers: {}, config, data });
const until = async (cond, rounds = 160) => {
  for (let i = 0; i < rounds && !cond(); i += 1) await new Promise((r) => setTimeout(r, 25));
};
const crow = (key, number, at, extra = {}) => ({ key, number, title: `话题 ${number}`, project_key: null, essence: '', at, chat: '', ...extra });
const resetStore = (useCatalogStore) => useCatalogStore.setState({
  rows: [], byKey: new Map(), olderTotal: null, allTotal: null, next: null, ready: false, fetched: false, complete: false,
  warmupStatus: 'idle', loading: false, loadingMore: false, error: false, fetchedAt: 0, droppedSeq: 0,
});

test('一轮翻页怎么跟缓存对齐：完整首页照它替换；有下一页就按新游标重新分页、旧行先留着，翻完且行数够数才拿掉；核实中的不拿掉；翻完的轮不再并续页', () => {
  const a = crow('a', 1, 300);
  const b = crow('b', 2, 200);
  const c = crow('c', 3, 100);
  // 首页没有下一页：就是全部，移出、清空直接生效
  const empty = catalogHead({ rows: [a, b, c] }, { rows: [], next: null, total: 0 });
  assert.deepEqual([empty.rows, empty.complete, empty.short, empty.removed.map((r) => r.key)], [[], true, false, ['a', 'b', 'c']]);
  const keepVerifying = catalogHead({ rows: [a, b] }, { rows: [a], next: null, total: 1 }, new Set(['b']));
  assert.deepEqual(keepVerifying.rows.map((r) => r.key), ['a', 'b'], '还在核实的这次不拿掉');
  // 之前拉齐了只有 1 个，新首页带下一页、总数 301：按新游标重新分页，不沿用旧的“已拉完”
  const page1 = Array.from({ length: 200 }, (_, i) => crow(`n${i}`, 100 + i, 10_000 - i));
  const grown = catalogHead({ rows: [a] }, { rows: page1, next: 'c1', total: 301 });
  assert.deepEqual([grown.next, grown.complete, grown.rows.length, grown.removed.length, grown.total], ['c1', false, 201, 0, 301], '旧行先留着显示');
  const rest = Array.from({ length: 101 }, (_, i) => crow(`m${i}`, 400 + i, 5_000 - i));
  const settled = catalogMore({ rows: grown.rows, seen: grown.seen, total: grown.total }, { rows: rest, next: null });
  assert.deepEqual([settled.complete, settled.rows.length, settled.removed.map((r) => r.key)], [true, 301, ['a']], '翻完这一轮，服务端没回过的旧行拿掉');
  // 首页和总数都没变也照样重新翻：末页可能换了人（没有覆盖整个范围的版本号，不翻完认不出来）
  const same = catalogHead({ rows: settled.rows }, { rows: page1, next: 'c1', total: 301 });
  assert.deepEqual([same.next, same.complete, same.seen.size], ['c1', false, 200]);
  const swapped = rest.slice(0, 100).concat(crow('m-new', 999, 4_000));
  const again = catalogMore({ rows: same.rows, seen: same.seen, total: same.total }, { rows: swapped, next: null });
  assert.deepEqual([again.complete, again.rows.some((r) => r.key === 'm-new'), again.removed.map((r) => r.key)], [true, true, ['m100']], '末页换的人进来、换走的拿掉');
  // 翻完了行数比首页说的少（首页说 100、只回了 2 条）：不算拉齐，旧行一条不拿
  const lying = catalogHead({ rows: [a, b, c] }, { rows: [a], next: 'x1', total: 100 });
  const shortRound = catalogMore({ rows: lying.rows, seen: lying.seen, total: lying.total }, { rows: [b], next: null });
  assert.deepEqual([shortRound.complete, shortRound.short, shortRound.removed.length, shortRound.rows.length], [false, true, 0, 3]);
  const shortHead = catalogHead({ rows: [a, b] }, { rows: [a], next: null, total: 2 });
  assert.deepEqual([shortHead.complete, shortHead.short, shortHead.rows.length], [false, true, 2], '单页也核对总数');
  // 多出来的（翻页途中有话题掉进更早）不算对不上
  const extra = catalogMore({ rows: [a], seen: new Set(['a']), total: 1 }, { rows: [b], next: null });
  assert.deepEqual([extra.complete, extra.short], [true, false]);
  // 这一轮已经翻完（seen 为 null）时迟到的续页不并
  assert.equal(catalogMore({ rows: [a], seen: null, total: 1 }, { rows: [b], next: null }), null);
});

test('首次同步回填：空表 → 1 条 → 301 条，看板刷新首页按新游标重新分页并在后台拉齐；旧一轮的续页迟到时丢掉', async () => {
  const hooks = mockAxios('mock:axios-backfill');
  const { ensureCatalogFirstPage, loadMoreCatalog, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const one = crow('only', 1, 9_000);
  const head = Array.from({ length: 200 }, (_, i) => crow(`h${i}`, 1000 + i, 8_000 - i));
  const tail = Array.from({ length: 101 }, (_, i) => crow(`t${i}`, 2000 + i, 7_000 - i));
  let stage = 'empty';
  const asked = [];
  let releaseStale = null;
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    asked.push(p.before ? `before=${p.before}` : 'first');
    if (stage === 'empty') return ok(config, { rows: [], next: null, total: 0, catalog_total: 3, ready: true });
    if (stage === 'one') return ok(config, { rows: [one], next: null, total: 1, catalog_total: 4, ready: true });
    if (stage === 'stale') {
      // 旧一轮的续页：卡住，等新一轮首页到了再放回来
      if (p.before === 'old') return new Promise((r) => { releaseStale = () => r(ok(config, { rows: [crow('ghost', 9, 1)], next: null, total: null, ready: true })); });
      return ok(config, { rows: [one], next: null, total: 1, catalog_total: 4, ready: true });
    }
    if (p.before === 'c1') return ok(config, { rows: tail, next: null, total: null, catalog_total: null, ready: true });
    return ok(config, { rows: [one, ...head.slice(0, 199)], next: 'c1', total: 301, catalog_total: 304, ready: true });
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    await ensureCatalogFirstPage('user', true);
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().rows.length], [true, 0], '空表：拉齐，0 条');
    stage = 'one';
    await ensureCatalogFirstPage('user', true);
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().rows.length, useCatalogStore.getState().olderTotal], [true, 1, 1]);

    // 旧一轮的续页还在路上时首页刷新：迟到的那页丢掉，不混进新一轮
    useCatalogStore.setState({ next: 'old', complete: false });
    stage = 'stale';
    const lagging = loadMoreCatalog(50, 'user');
    await until(() => releaseStale !== null);
    await ensureCatalogFirstPage('user', true);
    releaseStale();
    await lagging;
    assert.equal(useCatalogStore.getState().byKey.has('ghost'), false, '旧一轮迟到的续页不并进来');
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().rows.length], [true, 1]);

    // 后台补进 301 条：看板再刷新首页，新首页带游标——之前“已拉完”不再算数，按新游标续翻并在后台拉齐
    stage = 'backfill';
    asked.length = 0;
    await ensureCatalogFirstPage('user', true);
    const mid = useCatalogStore.getState();
    assert.equal(mid.olderTotal, 301);
    assert.ok(mid.next === 'c1' || mid.complete, '首页的游标留下来了');
    await until(() => useCatalogStore.getState().complete);
    const st = useCatalogStore.getState();
    assert.deepEqual([st.complete, st.rows.length, st.olderTotal, st.next], [true, 301, 301, null]);
    assert.deepEqual(asked, ['first', 'before=c1'], '首页之后接着请求了下一页');
    assert.equal(useTopicIndexStore.getState().byNumber.get(2100), 't100', '补进来的历史 T 号能转链');
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('全局索引刷新：完整首页从 4 条变 0 条时照它清空，T 号小表跟着拿掉；续页 501 降级时游标和总数都留着、可重试', async () => {
  const hooks = mockAxios('mock:axios-shrink');
  const { ensureCatalogFirstPage, loadMoreCatalog, retryCatalog, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const four = [1, 2, 3, 4].map((n) => crow(`k${n}`, 40 + n, 1_000 - n));
  let mode = 'four';
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    if (mode === 'four') return ok(config, { rows: four, next: null, total: 4, catalog_total: 9, ready: true });
    if (mode === 'none') return ok(config, { rows: [], next: null, total: 0, catalog_total: 5, ready: true });
    if (mode === 'paged' && !p.before) return ok(config, { rows: four.slice(0, 2), next: 'c1', total: 4, catalog_total: 9, ready: true });
    if (mode === 'paged') return { status: 501, statusText: 'Not Implemented', headers: {}, config, data: null };
    return ok(config, { rows: four.slice(2), next: null, total: null, catalog_total: null, ready: true });
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    await ensureCatalogFirstPage('user', true);
    assert.equal(useTopicIndexStore.getState().byNumber.get(41), 'k1');
    mode = 'none';
    await ensureCatalogFirstPage('user', true);
    const st = useCatalogStore.getState();
    assert.deepEqual([st.rows.length, st.olderTotal, st.complete], [0, 0, true], '刷新成功、明确为空：不再展示旧的 4 条');
    assert.equal(useTopicIndexStore.getState().byNumber.get(41), undefined, '旧 T 号不再转链');

    resetStore(useCatalogStore);
    mode = 'paged';
    await ensureCatalogFirstPage('user', true);
    await loadMoreCatalog(50, 'user');
    const degraded = useCatalogStore.getState();
    assert.deepEqual([degraded.next, degraded.olderTotal, degraded.error, degraded.complete, degraded.rows.length], ['c1', 4, true, false, 2],
      '续页 501：游标、总数留着，不误标拉齐');
    mode = 'healed';
    await retryCatalog('user');
    const healed = useCatalogStore.getState();
    assert.deepEqual([healed.complete, healed.rows.length, healed.error], [true, 4, false]);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('专项更早成员：甲乙甲切回后移出的成员不再滞留；首屏 503 报失败不报空、404 报查不到；续页 501 保留游标和总数，重试后翻完对齐', async () => {
  const hooks = mockAxios('mock:axios-project');
  const { fetchProjectHead, fetchProjectMore, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const t19 = crow('k19', 19, 500, { project_key: 'jia' });
  const members = Array.from({ length: 223 }, (_, i) => crow(`m${i}`, i + 1, 9_000 - i, { project_key: 'big' }));
  const plan = { jia: 'member', yi: 'empty', bad: '503', old: '404', big: 'paged' };
  const asked = [];
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    asked.push(`${p.project}${p.before ? `@${p.before}` : ''}`);
    const how = plan[p.project];
    if (how === '503') return { status: 503, statusText: 'Busy', headers: {}, config, data: null };
    if (how === '404') return { status: 404, statusText: 'Not Found', headers: {}, config, data: null };
    if (how === 'member') return ok(config, { rows: [t19], next: null, total: 1, catalog_total: 3, ready: true });
    if (how === 'empty') return ok(config, { rows: [], next: null, total: 0, catalog_total: 2, ready: true });
    if (how === 'paged') return ok(config, { rows: members.slice(0, 200), next: 'c200', total: 223, catalog_total: 230, ready: true });
    if (how === 'more501') return { status: 501, statusText: 'Not Implemented', headers: {}, config, data: null };
    return ok(config, { rows: members.slice(200), next: null, total: null, catalog_total: null, ready: true });
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    // 甲有一条更早成员 T19；切乙；回甲时 T19 已移出，甲的首页明确返回空、总数 0
    const first = await fetchProjectHead('jia');
    assert.deepEqual([first.status, first.entry.rows.map((r) => r.key), first.entry.olderTotal], ['ready', ['k19'], 1]);
    assert.equal((await fetchProjectHead('yi')).status, 'ready');
    plan.jia = 'empty';
    const back = await fetchProjectHead('jia');
    assert.deepEqual([back.status, back.entry.rows, back.entry.olderTotal, back.entry.next], ['ready', [], 0, null], '移出的 T19 不再留在甲');
    const search = briefOlderSearch({
      query: 'T19', loaded: back.entry.rows, byNumber: { rows: [], settled: true }, projectKey: 'jia', recent: [],
      hasMore: false, status: 'ready', moreFailed: false,
    });
    assert.deepEqual([search.rows, search.done], [[], true], '简报里搜 T19 也点不到旧成员了');

    // 首屏 503：第一次就没拉成是 failed（页面给重试），不是“这个专项还没有话题”；404 是服务端没有索引
    assert.deepEqual(await fetchProjectHead('bad'), { status: 'failed', entry: null });
    assert.deepEqual(await fetchProjectHead('old'), { status: 'unavailable', entry: null });
    // 有过一份的专项，刷新失败时照旧用上次的
    plan.jia = '503';
    const stale = await fetchProjectHead('jia');
    assert.deepEqual([stale.status, stale.entry.olderTotal], ['stale', 0], '刷新没成功：照旧显示上次的，状态报 stale 给重试');

    // 先拿到 200 条、总数 223，续页 501：游标和总数都留着，不吞掉余下 23 个
    const big = await fetchProjectHead('big');
    assert.deepEqual([big.entry.rows.length, big.entry.olderTotal, big.entry.next], [200, 223, 'c200']);
    plan.big = 'more501';
    const failed = await fetchProjectMore('big', 'c200');
    assert.deepEqual([failed.failed, failed.entry.rows.length, failed.entry.next, failed.entry.olderTotal], [true, 200, 'c200', 223]);
    const counts = computeProjectTopicCounts([], failed.entry.rows, failed.entry.olderTotal, Boolean(failed.entry.next));
    assert.equal(counts.olderTotal, 223, '更早数还是 223，不缩成已加载的 200');
    plan.big = 'rest';
    const healed = await fetchProjectMore('big', 'c200');
    assert.deepEqual([healed.failed, healed.entry.rows.length, healed.entry.next], [false, 223, null]);
    assert.deepEqual(asked.filter((a) => a.startsWith('big')), ['big', 'big@c200', 'big@c200']);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

/** 拦下来手动放行的请求：held.get(名字)(data) 让它带着 data 回来 */
function holdable() {
  const held = new Map();
  // 放行时给 503 就按服务端报错回
  const hold = (name, config) => new Promise((resolve) => held.set(name, (data) => resolve(data === 503 ? fail(config, 503) : ok(config, data))));
  return { held, hold };
}
const fail = (config, status) => ({ status, statusText: String(status), headers: {}, config, data: null });

test('掉出近期的话题核实中：末页先到也不拿掉它，目录和 T 号链接一直在；单查 503、降级空页时留着，下次刷新再核、不在同一圈里反复查；服务端确认没有才拿掉', async () => {
  const hooks = mockAxios('mock:axios-verify-flight');
  const { adoptDroppedTopics, ensureCatalogFirstPage, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const snap = (key, number) => ({ key, number, title: `近期${number}`, kind: 'topic', project_key: null, updated_at: 9_000 - number });
  const served = (n) => crow(`r-${n}`, n, 450 - n, { title: `服务端${n}` });
  const o1 = crow('o1', 1, 500);
  const o2 = crow('o2', 2, 400);
  let stage = 'base';
  let lookup = 'hold';
  let serverRows = [];
  const asked = [];
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    const name = p.number !== undefined ? `n${p.number}` : p.before ? `@${p.before}` : 'head';
    asked.push(name);
    if (p.number !== undefined) {
      if (lookup === 'hold') return hold(name, config);
      if (lookup === '503') return fail(config, 503);
      if (lookup === '501') return fail(config, 501);
      if (lookup === 'found') return ok(config, { rows: [served(Number(p.number))], next: null, total: 1, ready: true });
      return ok(config, { rows: [], next: null, total: 0, ready: true });
    }
    if (stage === 'base') return ok(config, { rows: [o1], next: null, total: 1, catalog_total: 5, ready: true });
    if (stage === 'paged') return p.before === 'c1' ? hold('c1', config) : ok(config, { rows: [o1], next: 'c1', total: 2, catalog_total: 6, ready: true });
    return ok(config, { rows: serverRows, next: null, total: serverRows.length, catalog_total: 9, ready: true });
  };
  const linked = (n) => useTopicIndexStore.getState().byNumber.get(n);
  const drop = (n) => {
    const prev = [snap(`r-${n}`, n)];
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
  };
  const count = (name) => asked.filter((a) => a === name).length;
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    await ensureCatalogFirstPage('user', true);
    assert.equal(useCatalogStore.getState().complete, true);

    // T3 掉出近期：核实时首页带下一页（后台续翻 c1），T3 按号单查。末页先回来、单查还在路上
    stage = 'paged';
    drop(3);
    await until(() => held.has('c1') && held.has('n3'));
    assert.equal(linked(3), 'r-3');
    held.get('c1')({ rows: [o2], next: null, total: null, ready: true });
    await until(() => useCatalogStore.getState().complete);
    const mid = useCatalogStore.getState();
    assert.deepEqual([mid.complete, mid.byKey.has('r-3'), linked(3)], [true, true, 'r-3'], '末页先到：T3 还在核实，目录和 T 号链接都在');
    held.get('n3')({ rows: [served(3)], next: null, total: 1, ready: true });
    await until(() => useCatalogStore.getState().byKey.get('r-3')?.title === '服务端3');
    assert.equal(linked(3), 'r-3', '核实到了换成服务端的行');

    // T4 掉出近期，单查 503：留着，不在同一圈里反复查；下一次首页刷新再核
    stage = 'full';
    serverRows = [o1, o2, served(3)];
    lookup = '503';
    drop(4);
    await until(() => count('n4') > 0);
    await new Promise((r) => setTimeout(r, 120));
    assert.deepEqual([useCatalogStore.getState().byKey.has('r-4'), linked(4), count('n4')], [true, 'r-4', 1], '单查 503：留着，只查了一次');
    lookup = 'found';
    serverRows = [o1, o2, served(3), served(4)];
    await ensureCatalogFirstPage('user', true);
    await until(() => useCatalogStore.getState().byKey.get('r-4')?.title === '服务端4');
    assert.equal(count('n4'), 1, '首页刷新时已带回 T4，换上服务端的行，不用再单查');

    // T5 掉出近期，单查回降级空页（501）：不当成删了；下次刷新时服务端确认没有才拿掉
    lookup = '501';
    drop(5);
    await until(() => count('n5') > 0);
    await new Promise((r) => setTimeout(r, 120));
    assert.deepEqual([useCatalogStore.getState().byKey.has('r-5'), linked(5), count('n5')], [true, 'r-5', 1], '降级空页说不准，留着');
    lookup = 'gone';
    await ensureCatalogFirstPage('user', true);
    await until(() => !useCatalogStore.getState().byKey.has('r-5'));
    assert.deepEqual([linked(5), count('n5')], [undefined, 2], '下次刷新再核，服务端确认没有才拿掉');
    assert.equal(useCatalogStore.getState().byKey.has('r-4'), true);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('专项按轮次写缓存：新首页先回空、旧续页迟到不写回；中止后才回来的续页、迟到的旧首页都丢；请求途中补进来的不被首页盖掉，核实改归乙的从甲挪到乙', async () => {
  const hooks = mockAxios('mock:axios-project-rounds');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const { held, hold } = holdable();
  let plan = {};
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    const name = p.number !== undefined ? `n${p.number}` : `${p.project ?? 'all'}${p.before ? `@${p.before}` : ''}`;
    const how = plan[name] ?? plan[p.project ?? 'all'];
    if (how === 'hold') return hold(name, config);
    if (how === '503') return fail(config, 503);
    return ok(config, how);
  };
  const keys = (e) => e.rows.map((r) => r.key);
  const cached = async (project) => {
    plan[project] = '503';
    return (await fetchProjectHead(project)).entry;
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    // 新首页先回来说空了，旧游标上的续页才回来：不再把成员写回去；之后刷新 503 也还是空的
    plan = { ra: { rows: [crow('a1', 1, 500, { project_key: 'ra' })], next: 'c1', total: 2, catalog_total: 9, ready: true } };
    await fetchProjectHead('ra');
    plan = { 'ra@c1': 'hold', ra: 'hold' };
    const late = fetchProjectMore('ra', 'c1');
    const fresh = fetchProjectHead('ra');
    await until(() => held.has('ra@c1') && held.has('ra'));
    held.get('ra')({ rows: [], next: null, total: 0, catalog_total: 8, ready: true });
    const head = await fresh;
    held.get('ra@c1')({ rows: [crow('a2', 2, 400, { project_key: 'ra' })], next: null, total: null, ready: true });
    const stale = await late;
    assert.deepEqual([keys(head.entry), stale.failed, keys(stale.entry)], [[], false, []], '旧续页不写回');
    plan.ra = '503';
    const after503 = await fetchProjectHead('ra');
    assert.deepEqual([after503.status, keys(after503.entry), after503.entry.olderTotal], ['stale', [], 0], '有缓存时 503：报 stale，缓存还是确认过的空');

    // 续页发出后中止、网络照样回来；先发的首页比后发的晚到：都不写缓存
    const b1 = crow('b1', 1, 500, { project_key: 'rb' });
    plan = { rb: { rows: [b1], next: 'c1', total: 2, catalog_total: 9, ready: true } };
    await fetchProjectHead('rb');
    plan = { 'rb@c1': 'hold', rb: 'hold' };
    const ctrl = new AbortController();
    const aborted = fetchProjectMore('rb', 'c1', ctrl.signal);
    const slowHead = fetchProjectHead('rb');
    await until(() => held.has('rb@c1') && held.has('rb'));
    ctrl.abort();
    const releaseSlow = held.get('rb');
    plan = { rb: { rows: [b1], next: 'c9', total: 2, catalog_total: 9, ready: true } };
    const quick = await fetchProjectHead('rb');
    releaseSlow({ rows: [crow('ghost', 7, 450, { project_key: 'rb' })], next: null, total: 1, ready: true });
    const slow = await slowHead;
    held.get('rb@c1')({ rows: [crow('b2', 2, 400, { project_key: 'rb' })], next: null, total: null, ready: true });
    const lateMore = await aborted;
    assert.deepEqual([quick.entry.next, keys(slow.entry), slow.entry.next, keys(lateMore.entry), lateMore.entry.next], ['c9', ['b1'], 'c9', ['b1'], 'c9']);

    // 全局已拉齐（空）。甲（rc）、乙（rd）都缓存了空列表；甲的首页在路上时 T9、T8 掉出近期补进甲，首页回来按到达时的缓存对齐、不盖掉它们
    plan = { all: { rows: [], next: null, total: 0, catalog_total: 5, ready: true }, rc: { rows: [], next: null, total: 0, catalog_total: 5, ready: true }, rd: { rows: [], next: null, total: 0, catalog_total: 5, ready: true } };
    await ensureCatalogFirstPage('user', true);
    await fetchProjectHead('rc');
    await fetchProjectHead('rd');
    plan.rc = 'hold';
    plan.n9 = 'hold';
    plan.n8 = 'hold';
    const inflight = fetchProjectHead('rc');
    await until(() => held.has('rc'));
    const prev = [
      { key: 'r-9', number: 9, title: '近期九', kind: 'topic', project_key: 'rc', updated_at: 800 },
      { key: 'r-8', number: 8, title: '近期八', kind: 'topic', project_key: 'rc', updated_at: 700 },
    ];
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
    await until(() => held.has('n9'));
    held.get('rc')({ rows: [], next: null, total: 0, catalog_total: 5, ready: true });
    const arrived = await inflight;
    assert.deepEqual(keys(arrived.entry).sort(), ['r-8', 'r-9'], '首页按到达时的缓存对齐，还在核实的不拿掉');
    held.get('n9')({ rows: [crow('r-9', 9, 800, { project_key: 'rc', title: '服务端九' })], next: null, total: 1, ready: true });
    await until(() => held.has('n8'));
    held.get('n8')({ rows: [crow('r-8', 8, 700, { project_key: 'rd', title: '服务端八' })], next: null, total: 1, ready: true });
    await until(() => useCatalogStore.getState().byKey.get('r-8')?.project_key === 'rd');
    const jia = await cached('rc');
    const yi = await cached('rd');
    const shown = (e) => computeProjectTopicCounts([], e.rows, e.olderTotal, Boolean(e.next)).olderTotal;
    assert.deepEqual([keys(jia), shown(jia), keys(yi), shown(yi)], [['r-9'], 1, ['r-8'], 1], 'T8 核实改归乙：从甲挪到乙，两边显示的更早数跟着变');
    assert.equal(useCatalogStore.getState().byKey.get('r-9').title, '服务端九', '全局和专项都有 T9');
    const search = (q, entry, projectKey) => briefOlderSearch({
      query: q, loaded: entry.rows, byNumber: { rows: [], settled: false }, projectKey, recent: [], hasMore: false, status: 'ready', moreFailed: false,
    }).rows.map((r) => r.key);
    assert.deepEqual([search('T8', jia, 'rc'), search('T9', jia, 'rc'), search('T8', yi, 'rd')], [[], ['r-9'], ['r-8']]);

    // 页面接线：新首页成了才停掉旧游标上的续页，没刷新成的不停
    assert.match(read('hooks/use-catalog.ts'), /if \(waitingRef\.current !== reqKey\) return;[\s\S]{0,300}if \(res\.status === 'ready' \|\| res\.status === 'partial'\) stopMore\(\);/u);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('首页和总数都没变、末页换了人：全局后台按新游标重翻，新成员进来、旧的拿掉；专项留着继续搜索入口，翻完能搜到新成员', async () => {
  const hooks = mockAxios('mock:axios-tail-swap');
  const { ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, loadMoreCatalog, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const head = Array.from({ length: 200 }, (_, i) => crow(`h${i}`, i + 1, 9_000 - i, { project_key: 'tail' }));
  const oldLast = crow('h200', 201, 100, { project_key: 'tail' });
  const newLast = crow('h-new', 202, 100, { project_key: 'tail' });
  let last = oldLast;
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    if (p.before) return ok(config, { rows: [last], next: null, total: null, ready: true });
    return ok(config, { rows: head, next: 'c200', total: 201, catalog_total: 300, ready: true });
  };
  const find = (entry, q) => briefOlderSearch({
    query: q, loaded: entry.rows, byNumber: { rows: [], settled: false }, projectKey: 'tail', recent: [], hasMore: Boolean(entry.next), status: 'ready', moreFailed: false,
  });
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    await ensureCatalogFirstPage('user', true);
    await loadMoreCatalog(200, 'user');
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().rows.length], [true, 201]);
    last = newLast;
    await ensureCatalogFirstPage('user', true);
    assert.equal(useCatalogStore.getState().complete, false, '首页有下一页就重新翻，不沿用旧的拉齐');
    await until(() => useCatalogStore.getState().complete);
    const st = useCatalogStore.getState();
    assert.deepEqual([st.byKey.has('h-new'), st.byKey.has('h200'), st.rows.length], [true, false, 201]);
    assert.deepEqual([useTopicIndexStore.getState().byNumber.get(202), useTopicIndexStore.getState().byNumber.get(201)], ['h-new', undefined]);

    last = oldLast;
    const first = await fetchProjectHead('tail');
    const full = await fetchProjectMore('tail', first.entry.next);
    assert.deepEqual([full.entry.next, full.entry.rows.length], [null, 201]);
    last = newLast;
    const again = await fetchProjectHead('tail');
    assert.equal(again.entry.next, 'c200', '专项留着继续搜索的游标');
    const before = find(again.entry, 'T202');
    assert.deepEqual([before.rows, before.done], [[], false], '还没翻到末页：不说没有 T202');
    const done = await fetchProjectMore('tail', 'c200');
    const after = find(done.entry, 'T202');
    assert.deepEqual([after.rows.map((r) => r.key), after.done, find(done.entry, 'T201').rows], [['h-new'], true, []]);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('翻完了回来的行比首页说的总数少：不标拉齐、旧行一条不拿，后台最多再重翻两轮就停下记 error，手动重试能恢复', async () => {
  const hooks = mockAxios('mock:axios-short');
  const { ensureCatalogFirstPage, retryCatalog, startCatalogWarmup, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  let mode = 'ok';
  let calls = 0;
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    calls += 1;
    if (mode === 'ok') return ok(config, { rows: [crow('z1', 1, 100)], next: null, total: 1, catalog_total: 3, ready: true });
    if (p.before) return ok(config, { rows: [crow('z2', 2, 50)], next: null, total: null, ready: true });
    return ok(config, { rows: [crow('z1', 1, 100)], next: 'c1', total: 100, catalog_total: 120, ready: true });
  };
  const realTimeout = globalThis.setTimeout;
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    await ensureCatalogFirstPage('user', true);
    assert.equal(useCatalogStore.getState().complete, true);
    resetStore(useCatalogStore);
    mode = 'short';
    calls = 0;
    // 退避和让步的等待都压成 0，看它会不会停
    globalThis.setTimeout = (fn, _ms, ...args) => realTimeout(fn, 0, ...args);
    startCatalogWarmup();
    for (let i = 0; i < 400 && !['abandoned', 'complete'].includes(useCatalogStore.getState().warmupStatus); i += 1) {
      await new Promise((r) => realTimeout(r, 5));
    }
    globalThis.setTimeout = realTimeout;
    const st = useCatalogStore.getState();
    assert.deepEqual([st.warmupStatus, st.complete, st.error, st.rows.map((r) => r.key)], ['abandoned', false, true, ['z1', 'z2']]);
    assert.equal(calls, 6, '首页加续页，一共翻三轮就停');
    mode = 'ok';
    await retryCatalog('user');
    assert.deepEqual([useCatalogStore.getState().complete, useCatalogStore.getState().error], [true, false]);
  } finally {
    globalThis.setTimeout = realTimeout;
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('旧单查晚回：单查途中目录首页、末页已写进这一行，单查回空、回别的专项都不删它、不改归属，等下一次首页刷新再核；两边一致照目录落定', async () => {
  const hooks = mockAxios('mock:axios-late-lookup');
  const { adoptDroppedTopics, ensureCatalogFirstPage, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const snap = (n, project_key = null) => ({ key: `L-${n}`, number: n, title: `近期${n}`, kind: 'topic', project_key, updated_at: 9_000 - n });
  const o1 = crow('L-1', 1, 500);
  let serverRows = [];
  let paged = false;
  const asked = [];
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    const name = p.number !== undefined ? `n${p.number}` : p.before ? `@${p.before}` : 'head';
    asked.push(name);
    if (p.number !== undefined || p.before) return hold(name, config);
    if (paged) return ok(config, { rows: [o1], next: 'c1', total: 2, catalog_total: 9, ready: true });
    return ok(config, { rows: serverRows, next: null, total: serverRows.length, catalog_total: 9, ready: true });
  };
  const count = (name) => asked.filter((a) => a === name).length;
  const linked = (n) => useTopicIndexStore.getState().byNumber.get(n);
  const drop = (n, project_key) => {
    const prev = [snap(n, project_key)];
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
  };
  const pause = () => new Promise((r) => setTimeout(r, 60));
  const row = (key) => useCatalogStore.getState().byKey.get(key);
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    serverRows = [o1];
    await ensureCatalogFirstPage('user', true);

    // T8 掉出近期在单查；这时首页刷新带回了 T8，旧单查才回“没有”：不删，目录、T 号链接、更早数都在
    drop(8);
    await until(() => held.has('n8'));
    serverRows = [o1, crow('L-8', 8, 300, { title: '目录八' })];
    await ensureCatalogFirstPage('user', true);
    held.get('n8')({ rows: [], next: null, total: 0, ready: true });
    await pause();
    let st = useCatalogStore.getState();
    assert.deepEqual([row('L-8')?.title, linked(8), st.complete, st.olderTotal, st.rows.length], ['目录八', 'L-8', true, 2, 2], '旧单查回空晚于新首页：不删新行');
    // 下一次首页刷新再核：首页带着它就换上、落定，不再单查
    serverRows = [o1, crow('L-8', 8, 300, { title: '目录八新' })];
    await ensureCatalogFirstPage('user', true);
    await until(() => row('L-8')?.title === '目录八新');
    assert.equal(count('n8'), 1, '冲突留到下次刷新，靠首页落定，不在同一圈里重查');

    // 首页带下一页（总数 2），T2 掉出近期在单查；末页先带回 T2，单查才回“没有”：不删，照旧拉齐
    paged = true;
    drop(2);
    await until(() => held.has('n2') && held.has('@c1'));
    held.get('@c1')({ rows: [crow('L-2', 2, 400, { title: '末页二' })], next: null, total: null, ready: true });
    await until(() => useCatalogStore.getState().complete);
    held.get('n2')({ rows: [], next: null, total: 0, ready: true });
    await pause();
    st = useCatalogStore.getState();
    assert.deepEqual([row('L-2')?.title, linked(2), st.complete, st.olderTotal, st.rows.length], ['末页二', 'L-2', true, 2, 2], '旧单查回空晚于末页：不删，总数和行数对得上');
    paged = false;

    // T9 在甲（pa）掉出近期在单查；首页说 T9 在甲，旧单查说在乙：不改归属，下次刷新首页还说在甲就照甲落定
    drop(9, 'pa');
    await until(() => held.has('n9'));
    serverRows = [o1, crow('L-2', 2, 400), crow('L-9', 9, 200, { project_key: 'pa', title: '目录九' })];
    await ensureCatalogFirstPage('user', true);
    held.get('n9')({ rows: [crow('L-9', 9, 200, { project_key: 'pb' })], next: null, total: 1, ready: true });
    await pause();
    assert.deepEqual([row('L-9')?.project_key, row('L-9')?.title], ['pa', '目录九'], '旧单查说在别的专项：不改');
    await ensureCatalogFirstPage('user', true);
    await pause();
    assert.deepEqual([row('L-9')?.project_key, count('n9')], ['pa', 1]);

    // T7 在甲掉出近期在单查；首页带回 T7 在甲，单查也说在甲：照目录的行落定，之后首页没有它就照常拿掉，不再单查
    drop(7, 'pa');
    await until(() => held.has('n7'));
    serverRows = [o1, crow('L-2', 2, 400), crow('L-9', 9, 200, { project_key: 'pa' }), crow('L-7', 7, 250, { project_key: 'pa', title: '目录七' })];
    await ensureCatalogFirstPage('user', true);
    held.get('n7')({ rows: [crow('L-7', 7, 250, { project_key: 'pa', title: '单查七' })], next: null, total: 1, ready: true });
    await pause();
    assert.equal(row('L-7')?.title, '目录七', '两边一致，照目录的行');
    serverRows = [o1, crow('L-2', 2, 400), crow('L-9', 9, 200, { project_key: 'pa' })];
    await ensureCatalogFirstPage('user', true);
    await pause();
    assert.deepEqual([row('L-7'), linked(7), count('n7')], [undefined, undefined, 1], '已落定成普通目录行：首页说没有就拿掉');
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('专项旧首页、旧续页晚于核实到达：核实挪到乙的不写回甲，核实归甲的不撤；两边列表、更早数和搜索都对，请求前落定的不再盖', async () => {
  const hooks = mockAxios('mock:axios-project-facts');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const { held, hold } = holdable();
  let plan = {};
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    const name = p.number !== undefined ? `n${p.number}` : `${p.project ?? 'all'}${p.before ? `@${p.before}` : ''}`;
    const how = plan[name] ?? plan[p.project ?? 'all'];
    if (how === 'hold') return hold(name, config);
    if (how === '503') return fail(config, 503);
    return ok(config, how);
  };
  const page = (rows, extra = {}) => ({ rows, next: null, total: rows.length, catalog_total: 9, ready: true, ...extra });
  const keys = (e) => e.rows.map((r) => r.key).sort();
  const cached = async (project) => {
    const save = plan[project];
    plan[project] = '503';
    const e = (await fetchProjectHead(project)).entry;
    plan[project] = save;
    return e;
  };
  const search = (q, entry, projectKey) => briefOlderSearch({
    query: q, loaded: entry.rows, byNumber: { rows: [], settled: false }, projectKey, recent: [], hasMore: Boolean(entry.next), status: 'ready', moreFailed: false,
  }).rows.map((r) => r.key);
  const drop = (key, number, project_key) => {
    const prev = [{ key, number, title: `近期${number}`, kind: 'topic', project_key, updated_at: 9_000 - number }];
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    plan = { all: page([]), fa: page([]), fb: page([]), fc: page([]), fd: page([]) };
    await ensureCatalogFirstPage('user', true);
    for (const pk of ['fa', 'fb', 'fc', 'fd']) await fetchProjectHead(pk);

    // T8 在甲掉出近期，甲、乙的首页都在路上；全局刷新说 T8 已归乙，核实先落定，两个旧首页才回来
    plan.fa = 'hold';
    plan.fb = 'hold';
    const ha = fetchProjectHead('fa');
    const hb = fetchProjectHead('fb');
    await until(() => held.has('fa') && held.has('fb'));
    const moved = crow('F-8', 8, 300, { project_key: 'fb', title: '归乙八' });
    plan.all = page([moved]);
    drop('F-8', 8, 'fa');
    await until(() => useCatalogStore.getState().byKey.get('F-8')?.project_key === 'fb');
    held.get('fa')(page([crow('F-8', 8, 300, { project_key: 'fa', title: '旧甲八' })]));
    held.get('fb')(page([]));
    const [a, b] = [(await ha).entry, (await hb).entry];
    assert.deepEqual([keys(a), a.olderTotal, keys(b), b.olderTotal], [[], 0, ['F-8'], 1], '甲的旧首页不写回 T8，乙的旧首页不撤 T8，更早数照核实改');
    assert.equal(b.rows[0].title, '归乙八');
    const [a2, b2] = [await cached('fa'), await cached('fb')];
    assert.deepEqual([search('T8', a2, 'fa'), search('归乙八', b2, 'fb')], [[], ['F-8']], '简报搜索：甲搜不到、乙搜得到');

    // T9 在甲掉出近期，甲的首页在路上；核实确认还在甲，旧首页（那时还没算上它）才回来：不撤
    plan.fa = 'hold';
    const hc = fetchProjectHead('fa');
    await until(() => held.has('fa'));
    plan.all = page([moved, crow('F-9', 9, 200, { project_key: 'fa', title: '甲九' })]);
    drop('F-9', 9, 'fa');
    await until(() => useCatalogStore.getState().byKey.get('F-9')?.title === '甲九');
    held.get('fa')(page([]));
    const c = (await hc).entry;
    assert.deepEqual([keys(c), c.olderTotal, c.rows[0].title], [['F-9'], 1, '甲九']);

    // 丙（fc）首页有下一页，续页在路上时 T7 掉出近期、核实归丁（fd）；旧续页还把 T7 算在丙：不写回丙，丁照有
    plan.fc = page([crow('C-1', 1, 500, { project_key: 'fc' })], { next: 'c1', total: 2 });
    await fetchProjectHead('fc');
    plan['fc@c1'] = 'hold';
    const more = fetchProjectMore('fc', 'c1');
    await until(() => held.has('fc@c1'));
    plan.all = page([moved, crow('F-9', 9, 200, { project_key: 'fa' }), crow('C-7', 7, 250, { project_key: 'fd', title: '归丁七' })]);
    drop('C-7', 7, 'fc');
    await until(() => useCatalogStore.getState().byKey.get('C-7')?.project_key === 'fd');
    held.get('fc@c1')({ rows: [crow('C-7', 7, 250, { project_key: 'fc' })], next: null, total: null, ready: true });
    const m = (await more).entry;
    const d = await cached('fd');
    assert.deepEqual([keys(m), m.next, keys(d)], [['C-1'], null, ['C-7']], '旧续页不把挪走的写回丙');

    // 请求发出前就落定的不再盖：服务端后来又把 T8 归回甲，新拉的甲首页照它
    plan.fa = page([crow('F-8', 8, 300, { project_key: 'fa', title: '回甲八' }), crow('F-9', 9, 200, { project_key: 'fa' })]);
    const back = (await fetchProjectHead('fa')).entry;
    assert.deepEqual(keys(back), ['F-8', 'F-9']);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

/** 这几条测试共用的假服务端：按请求起名（全局 all、专项键、续页带 @游标、按号 n号），plan 里写 hold 就扣住等放行 */
function catalogBackend(held, hold, sent) {
  const state = { plan: {} };
  globalThis.__TEST_AXIOS_BACKEND__ = async (config) => {
    const p = { ...config.params };
    const name = p.number !== undefined ? `n${p.number}` : `${p.project ?? 'all'}${p.before ? `@${p.before}` : ''}`;
    sent.push(name);
    const how = state.plan[name] ?? state.plan[p.project ?? 'all'];
    if (how === 'hold') return hold(name, config);
    if (how === '503') return fail(config, 503);
    return ok(config, how);
  };
  const release = (name, data) => {
    const go = held.get(name);
    held.delete(name);
    go(data);
  };
  return { state, release };
}

const onePage = (rows, extra = {}) => ({ rows, next: null, total: rows.length, catalog_total: 9, ready: true, ...extra });

test('专项少回一行时核实补进来的新成员顶不了缺口：首页在途、首页和续页之间、续页在途补进来，三种时机都留着缓存的旧行、报可能没列全，新成员也留着', async () => {
  const hooks = mockAxios('mock:axios-short-claim');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, projectCountSure, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    const settled = [];
    state.plan = { all: onePage([]) };
    await ensureCatalogFirstPage('user', true);
    for (const [i, mode] of ['首页在途', '首页之后', '续页在途'].entries()) {
      const pk = `s${i}`;
      const base = 10_000 * (i + 1);
      const first = Array.from({ length: 200 }, (_, j) => crow(`${pk}-${j + 1}`, base + j + 1, 5_000 - j, { project_key: pk }));
      const tail = crow(`${pk}-201`, base + 201, 4_799, { project_key: pk, title: `末页成员${i}` });
      const head = { rows: first, next: 'c200', total: 201, catalog_total: 9, ready: true };
      state.plan[pk] = head;
      state.plan[`${pk}@c200`] = { rows: [tail], next: null, total: null, ready: true };
      await fetchProjectHead(pk);
      assert.equal((await fetchProjectMore(pk, 'c200')).entry.rows.length, 201);

      // 末页成员改了最后活动、排到旧游标之前：同样的旧首页（总数 201）加沿旧游标的续页只回得来 200 行。
      // 另有一个话题掉出近期、全局核实归进这个专项
      state.plan[pk] = 'hold';
      state.plan[`${pk}@c200`] = 'hold';
      const fresh = crow(`${pk}-new`, base + 900, 6_000, { project_key: pk, title: `新成员${i}` });
      settled.push(fresh);
      const join = async () => {
        state.plan.all = onePage([...settled]);
        const prev = [{ key: fresh.key, number: fresh.number, title: '近期', kind: 'topic', project_key: pk, updated_at: 6_000 }];
        syncTopicIndex(prev);
        adoptDroppedTopics(prev, []);
        syncTopicIndex([]);
        await until(() => useCatalogStore.getState().byKey.get(fresh.key)?.title === fresh.title);
      };
      const h = fetchProjectHead(pk);
      await until(() => held.has(pk));
      if (mode === '首页在途') await join();
      release(pk, head);
      await h;
      if (mode === '首页之后') await join();
      const m = fetchProjectMore(pk, 'c200');
      await until(() => held.has(`${pk}@c200`));
      if (mode === '续页在途') await join();
      release(`${pk}@c200`, { rows: [], next: null, total: null, ready: true });
      const last = (await m).entry;
      const hit = briefOlderSearch({
        query: tail.title, loaded: last.rows, byNumber: { rows: [], settled: false }, projectKey: pk, recent: [], hasMore: false,
        status: last.short ? 'partial' : 'ready', moreFailed: false,
      });
      const has = (key) => last.rows.some((r) => r.key === key);
      assert.deepEqual(
        [mode, last.short, has(tail.key), has(fresh.key), hit.rows.map((r) => r.key), last.next],
        [mode, true, true, true, [tail.key], null],
        '缺行只看分页实际回过的键：留着旧行、报可能没列全，核实补进来的新成员也留着',
      );
      assert.equal(projectCountSure(last), true, '这一轮翻完了，页面按已列的行数');
    }
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('全局一轮少回一行时核实落定的行也顶不了缺口：留着末页的旧行、不标拉齐，后台重翻翻对了再拉齐', async () => {
  const hooks = mockAxios('mock:axios-global-short-claim');
  const { adoptDroppedTopics, ensureCatalogFirstPage, loadMoreCatalog, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    const first = Array.from({ length: 200 }, (_, j) => crow(`g-${j + 1}`, 50_000 + j + 1, 5_000 - j));
    const tail = crow('g-201', 50_201, 4_799, { title: '全局末页' });
    const extra = crow('g-new', 50_900, 4_700, { title: '核实补进来的' });
    state.plan = { all: { rows: first, next: 'g200', total: 201, catalog_total: 300, ready: true }, 'all@g200': onePage([tail], { total: null }) };
    await ensureCatalogFirstPage('user', true);
    await loadMoreCatalog();
    assert.equal(useCatalogStore.getState().complete, true);

    // 末页成员挪到旧游标之前、沿旧游标的续页回空；同时 g-new 掉出近期，强刷的首页里没有它，按号查到
    state.plan['all@g200'] = 'hold';
    state.plan.n50900 = onePage([extra]);
    const prev = [{ key: 'g-new', number: 50_900, title: '近期', kind: 'topic', project_key: null, updated_at: 4_700 }];
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
    await until(() => useCatalogStore.getState().byKey.get('g-new')?.title === '核实补进来的');
    await until(() => held.has('all@g200'));
    release('all@g200', { rows: [], next: null, total: null, ready: true });
    await until(() => !useCatalogStore.getState().loadingMore);
    const st = useCatalogStore.getState();
    assert.deepEqual([st.complete, st.byKey.has('g-201'), st.byKey.has('g-new')], [false, true, true], '缺行只看分页回过的键，旧行和核实的行都留着');

    // 后台重翻那一轮服务端回齐了：拉齐
    state.plan.all = { rows: first, next: 'g200', total: 202, catalog_total: 300, ready: true };
    state.plan['all@g200'] = onePage([extra, tail], { total: null });
    await until(() => useCatalogStore.getState().complete);
    const done = useCatalogStore.getState();
    assert.deepEqual([done.complete, done.rows.length, done.byKey.has('g-201')], [true, 202, true]);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('补行前发出的旧全局首页晚到：写进来的不算核实，强刷有这一行照它落定、缺这一行按号查、强刷失败等下次刷新再按号查', async () => {
  const hooks = mockAxios('mock:axios-stale-global-head');
  const { adoptDroppedTopics, ensureCatalogFirstPage, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const sent = [];
  const { state, release } = catalogBackend(held, hold, sent);
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    state.plan = { all: onePage([]) };
    await ensureCatalogFirstPage('user', true);
    const cases = [
      ['强刷的新首页有它', 81, onePage([crow('o-81', 81, 300, { project_key: 'ob', title: '新首页八一' })])],
      ['强刷的新首页缺它', 82, onePage([])],
      ['强刷失败', 83, '503'],
    ];
    for (const [name, n, forced] of cases) {
      const key = `o-${n}`;
      sent.length = 0;
      state.plan.all = 'hold';
      state.plan[`n${n}`] = onePage([]);
      // 首页在路上时 T 号掉出近期补进来，这一页才回来（它是补行之前发的，带着旧的一行）
      const stale = ensureCatalogFirstPage('user', true);
      await until(() => held.has('all'));
      const prev = [{ key, number: n, title: '近期', kind: 'topic', project_key: 'oa', updated_at: 300 }];
      syncTopicIndex(prev);
      adoptDroppedTopics(prev, []);
      syncTopicIndex([]);
      state.plan.all = forced;
      release('all', onePage([crow(key, n, 300, { project_key: 'oa', title: '旧首页' })]));
      await stale;
      const row = () => useCatalogStore.getState().byKey.get(key);
      if (name === '强刷的新首页有它') {
        await until(() => row()?.title === '新首页八一');
        assert.deepEqual([sent, row().project_key], [['all', 'all'], 'ob'], '强刷是补行以后发的，照它落定，不用按号查');
        continue;
      }
      if (name === '强刷失败') {
        await until(() => sent.length >= 2);
        await new Promise((r) => setTimeout(r, 60));
        assert.deepEqual([sent, row()?.title], [['all', 'all'], '旧首页'], '强刷没成：先列着，不拿旧首页当核实结果');
        // 下一次首页刷新成了、里面没有它：按号查，服务端确认没有才拿掉
        state.plan.all = onePage([]);
        await ensureCatalogFirstPage('user', true);
      }
      await until(() => !row());
      assert.ok(sent.includes(`n${n}`), `${name}：按号确认过`);
      assert.deepEqual([row(), useTopicIndexStore.getState().byNumber.has(n)], [undefined, false], `${name}：服务端没有它，目录和 T 号链接都拿掉`);
    }
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('桌面切回藏着的专项页：同一专项在途的首页只发一次，连着切回、重试都等它；新首页没刷新成时在途的续页回来照常写，成了才停旧续页', async () => {
  const hooks = mockAxios('mock:axios-revisit-head');
  const { fetchProjectHead, fetchProjectMore, projectHeadOnce } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const sent = [];
  const { state, release } = catalogBackend(held, hold, sent);
  const keys = (e) => e.rows.map((r) => r.key);
  try {
    state.plan = { pw: onePage([crow('W-1', 1, 500, { project_key: 'pw' })], { next: 'w1', total: 2 }) };
    await fetchProjectHead('pw');

    // 首页过期后连着切走切回三次：只发一次首页，三次等的是同一个
    state.plan.pw = 'hold';
    sent.length = 0;
    const flights = [projectHeadOnce('pw'), projectHeadOnce('pw'), projectHeadOnce('pw')];
    await until(() => held.has('pw'));
    assert.deepEqual([sent, flights[0] === flights[1] && flights[1] === flights[2]], [['pw'], true]);

    // 首页在路上时续页也在路上；首页回 503：续页回来照常写，末页的成员搜得到
    state.plan['pw@w1'] = 'hold';
    const more = fetchProjectMore('pw', 'w1');
    await until(() => held.has('pw@w1'));
    release('pw', 503);
    assert.equal((await flights[0]).status, 'stale');
    release('pw@w1', { rows: [crow('W-2', 2, 400, { project_key: 'pw', title: '末页成员' })], next: null, total: null, ready: true });
    const tail = await more;
    assert.deepEqual([tail.failed, keys(tail.entry), tail.entry.next], [false, ['W-1', 'W-2'], null]);

    // 在等的首页回来以后再切回，照常发新的
    state.plan.pw = onePage([crow('W-1', 1, 500, { project_key: 'pw' }), crow('W-2', 2, 400, { project_key: 'pw' })]);
    const again = projectHeadOnce('pw');
    assert.notEqual(again, flights[0]);
    assert.equal((await again).status, 'ready');
    assert.deepEqual(sent, ['pw', 'pw@w1', 'pw']);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
  // 页面接线：露出来、点重试都走 refresh（同一个钩子在等就不再发，首页经 projectHeadOnce）；新一轮成了才停旧续页；
  // 切回只看过没过期，不中止也不停任何请求；换专项、卸载才停续页
  const hook = read('hooks/use-catalog.ts');
  assert.match(read('cv/ProjectPage.tsx'), /useProjectCatalog\(rawProj\?\.key \?\? '', Boolean\(rawProj\), paneActive\)/u);
  assert.match(hook, /const refresh = useCallback\(\(reqKey: string\): void => \{\s*if \(waitingRef\.current === reqKey\) return;[\s\S]{0,300}void projectHeadOnce\(reqKey\)\.then/u);
  assert.match(hook, /if \(res\.status === 'ready' \|\| res\.status === 'partial'\) stopMore\(\);/u);
  const revisit = hook.match(/const back: boolean = visible && !shownRef\.current;[\s\S]*?\}, \[visible, key, enabled, refresh\]\);/u);
  assert.ok(revisit, '切回的 effect 只跟着露没露出来走');
  assert.match(revisit[0], /if \(hit && Date\.now\(\) - hit\.at < HEAD_REFRESH_STALE_MS\) return;\s*refresh\(key\);/u, '露出来、过期了才拉');
  assert.doesNotMatch(revisit[0], /abort|stopMore/u, '切回不中止在途的首页和续页');
  assert.match(hook, /return \(\) => \{\s*waitingRef\.current = null;\s*moreCtrlRef\.current\?\.abort\(\);/u, '换专项、卸载才停续页');
  assert.match(hook, /\}, \[key, enabled, show, stopMore, refresh\]\);/u);
  assert.match(hook, /const retry = useCallback\(\(\): void => \{[\s\S]{0,120}if \(key && enabled\) refresh\(key\);/u, '重试也等在途的首页');
});

test('续页里的成员已挪去乙：续页回来更早数跟着减、同一个成员不重复扣，剩余数算对；首页算没算它说不准时先不给精确剩余数', async () => {
  const hooks = mockAxios('mock:axios-move-count');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, projectCountSure, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  const keys = (e) => e.rows.map((r) => r.key).sort();
  const a = (n, extra = {}) => crow(`M-${n}`, 70 + n, 1_000 - n, { project_key: 'ma', ...extra });
  const cached = async (project) => {
    const save = state.plan[project];
    state.plan[project] = '503';
    const e = (await fetchProjectHead(project)).entry;
    state.plan[project] = save;
    return e;
  };
  const shown = (e) => computeProjectTopicCounts([], e.rows, e.olderTotal, Boolean(e.next)).olderTotal;
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    state.plan = { all: onePage([]), mb: onePage([]), ma: onePage([a(1), a(2), a(3)], { next: 'm3', total: 6 }) };
    await ensureCatalogFirstPage('user', true);
    await fetchProjectHead('mb');
    assert.equal((await fetchProjectHead('ma')).entry.olderTotal, 6);

    // 甲（ma）第二页在路上时，T75（还在后面的页里）和 T73（首页里有）掉出近期、核实都归了乙（mb）
    state.plan['ma@m3'] = 'hold';
    const more = fetchProjectMore('ma', 'm3');
    await until(() => held.has('ma@m3'));
    state.plan.all = onePage([a(5, { project_key: 'mb' }), a(3, { project_key: 'mb' })]);
    const prev = [5, 3].map((n) => ({ key: `M-${n}`, number: 70 + n, title: '近期', kind: 'topic', project_key: 'ma', updated_at: 1_000 - n }));
    syncTopicIndex(prev);
    adoptDroppedTopics(prev, []);
    syncTopicIndex([]);
    await until(() => ['M-5', 'M-3'].every((k) => useCatalogStore.getState().byKey.get(k)?.project_key === 'mb'));
    const mid = await cached('ma');
    assert.deepEqual([keys(mid), mid.olderTotal], [['M-1', 'M-2'], 5]);

    // 旧的第二页回来，里面还有 T73（重复）和 T75：T73 已经扣过不再扣，T75 这才知道首页算过它，补扣一个
    release('ma@m3', { rows: [a(3), a(4), a(5)], next: 'm5', total: null, ready: true });
    const page2 = (await more).entry;
    assert.deepEqual(
      [keys(page2), page2.olderTotal, shown(page2), shown(page2) - page2.rows.length],
      [['M-1', 'M-2', 'M-4'], 4, 4, 1],
      '甲还剩 T71、T72、T74、T76 四个，已列 3 个、还有 1 个没翻',
    );
    assert.deepEqual([projectCountSure(mid), projectCountSure(page2)], [false, true], 'T75 在分页里出现之前首页算没算它说不准，先不给精确剩余数；出现了就准了');
    const b = await cached('mb');
    assert.deepEqual([keys(b), b.olderTotal], [['M-3', 'M-5'], 2]);

    state.plan['ma@m5'] = { rows: [a(6)], next: null, total: null, ready: true };
    const last = (await fetchProjectMore('ma', 'm5')).entry;
    assert.deepEqual([keys(last), last.next, last.short, shown(last)], [['M-1', 'M-2', 'M-4', 'M-6'], null, false, 4]);
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('补进来的新成员自己出现在末页：拿它凑够首页的总数不算翻齐，首页在途、首页和续页之间、续页在途三种时机都留着缓存的旧行、报可能没列全', async () => {
  const hooks = mockAxios('mock:axios-tail-claim');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, projectCountSure, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { briefOlderSearch } = await import('../client/src/cv/briefOne.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    const settled = [];
    state.plan = { all: onePage([]) };
    await ensureCatalogFirstPage('user', true);
    for (const [i, mode] of ['首页在途', '首页之后', '续页在途'].entries()) {
      const pk = `u${i}`;
      const base = 110_000 + 1_000 * i;
      const first = Array.from({ length: 200 }, (_, j) => crow(`${pk}-${j + 1}`, base + j + 1, 5_000 - j, { project_key: pk }));
      const tail = crow(`${pk}-201`, base + 201, 4_799, { project_key: pk, title: `末页旧成员${i}` });
      const head = { rows: first, next: 'c200', total: 201, catalog_total: 9, ready: true };
      state.plan[pk] = head;
      state.plan[`${pk}@c200`] = { rows: [tail], next: null, total: null, ready: true };
      await fetchProjectHead(pk);
      assert.equal((await fetchProjectMore(pk, 'c200')).entry.rows.length, 201);

      // 末页旧成员排到旧游标之前；另一个话题掉出近期、核实归进这个专项，它排在旧游标之后：
      // 同样的旧首页（总数 201）加沿旧游标的续页只回它一个，回过的键正好 201 个
      state.plan[pk] = 'hold';
      state.plan[`${pk}@c200`] = 'hold';
      const fresh = crow(`${pk}-new`, base + 900, 4_700, { project_key: pk, title: `末页新成员${i}` });
      settled.push(fresh);
      const join = async () => {
        state.plan.all = onePage([...settled]);
        const prev = [{ key: fresh.key, number: fresh.number, title: '近期', kind: 'topic', project_key: pk, updated_at: 4_700 }];
        syncTopicIndex(prev);
        adoptDroppedTopics(prev, []);
        syncTopicIndex([]);
        await until(() => useCatalogStore.getState().byKey.get(fresh.key)?.title === fresh.title);
      };
      const h = fetchProjectHead(pk);
      await until(() => held.has(pk));
      if (mode === '首页在途') await join();
      release(pk, head);
      await h;
      if (mode === '首页之后') await join();
      const m = fetchProjectMore(pk, 'c200');
      await until(() => held.has(`${pk}@c200`));
      if (mode === '续页在途') await join();
      release(`${pk}@c200`, { rows: [fresh], next: null, total: null, ready: true });
      const last = (await m).entry;
      const hit = briefOlderSearch({
        query: tail.title, loaded: last.rows, byNumber: { rows: [], settled: false }, projectKey: pk, recent: [], hasMore: false,
        status: last.short ? 'partial' : 'ready', moreFailed: false,
      });
      const has = (key) => last.rows.some((r) => r.key === key);
      assert.deepEqual(
        [mode, last.short, has(tail.key), has(fresh.key), hit.rows.map((r) => r.key), last.next, last.olderTotal],
        [mode, true, true, true, [tail.key], null, 202],
        '首页算没算新成员说不准：旧行留着、报可能没列全，更早数不按凑够的总数改',
      );
      assert.equal(projectCountSure(last), true, '这一轮翻完了，页面按已列的行数');
    }
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('补进来的成员出现在续页里：不按续页发得早晚猜首页算过它，更早数照记账、翻完前不给精确剩余数，快照滞后多算的翻完按行数纠正', async () => {
  const hooks = mockAxios('mock:axios-claim-count');
  const { adoptDroppedTopics, ensureCatalogFirstPage, fetchProjectHead, fetchProjectMore, projectCountSure, useCatalogStore } = await import('../client/src/hooks/use-catalog.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  const shown = (e) => computeProjectTopicCounts([], e.rows, e.olderTotal, Boolean(e.next)).olderTotal;
  const cached = async (project) => {
    const save = state.plan[project];
    state.plan[project] = '503';
    const e = (await fetchProjectHead(project)).entry;
    state.plan[project] = save;
    return e;
  };
  try {
    clearCatalogTopicIndex();
    resetStore(useCatalogStore);
    const settled = [];
    state.plan = { all: onePage([]) };
    await ensureCatalogFirstPage('user', true);
    // 首页总数：前两种首页早于补入（6），第三种快照滞后、首页已经算过新成员（7）
    for (const [i, [mode, total]] of [['补入之后才发续页', 6], ['续页途中补入', 6], ['首页已算过它', 7]].entries()) {
      const pk = `q${i}`;
      const r = (n, at = 1_000 - n) => crow(`${pk}-${n}`, 120_000 + 100 * i + n, at, { project_key: pk });
      const fresh = r(9, 995.5);
      settled.push(fresh);
      state.plan[pk] = onePage([r(1), r(2), r(3)], { next: 'q3', total });
      assert.equal((await fetchProjectHead(pk)).entry.olderTotal, total);
      const join = async () => {
        state.plan.all = onePage([...settled]);
        const prev = [{ key: fresh.key, number: fresh.number, title: '近期', kind: 'topic', project_key: pk, updated_at: fresh.at }];
        syncTopicIndex(prev);
        adoptDroppedTopics(prev, []);
        syncTopicIndex([]);
        await until(() => useCatalogStore.getState().byKey.get(fresh.key)?.title === fresh.title);
      };
      const page = { rows: [r(4), fresh, r(5)], next: 'q5', total: null, ready: true };
      let mid;
      if (mode === '续页途中补入') {
        state.plan[`${pk}@q3`] = 'hold';
        const m = fetchProjectMore(pk, 'q3');
        await until(() => held.has(`${pk}@q3`));
        await join();
        release(`${pk}@q3`, page);
        mid = (await m).entry;
      } else {
        await join();
        const before = await cached(pk);
        assert.deepEqual([before.olderTotal, projectCountSure(before)], [total + 1, false]);
        state.plan[`${pk}@q3`] = page;
        mid = (await fetchProjectMore(pk, 'q3')).entry;
      }
      assert.deepEqual([mode, mid.olderTotal, projectCountSure(mid)], [mode, total + 1, false], '新成员在续页里出现了，首页算没算它照样说不准');
      state.plan[`${pk}@q5`] = { rows: [r(6)], next: null, total: null, ready: true };
      const last = (await fetchProjectMore(pk, 'q5')).entry;
      assert.deepEqual([mode, last.short, last.rows.length, shown(last), projectCountSure(last)], [mode, false, 7, 7, true], '翻完按已列的行数');
    }
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
});

test('首页刷新失败以后旧一轮的续页回来：两种返回顺序都照常写末页，刷新失败的提示和重试只由下一次首页的结果改', async () => {
  const hooks = mockAxios('mock:axios-failed-refresh');
  const { fetchProjectHead, fetchProjectMore, projectHeadOnce } = await import('../client/src/hooks/use-catalog.ts');
  const { olderCatalogNote } = await import('../client/src/cv/briefOne.ts');
  const { held, hold } = holdable();
  const { state, release } = catalogBackend(held, hold, []);
  const keys = (e) => e.rows.map((r) => r.key);
  try {
    for (const order of ['续页先回', '首页先失败']) {
      const pk = order === '续页先回' ? 'fx' : 'fy';
      state.plan[pk] = onePage([crow(`${pk}-1`, 1, 500, { project_key: pk })], { next: 'x1', total: 2 });
      await fetchProjectHead(pk);
      state.plan[pk] = 'hold';
      state.plan[`${pk}@x1`] = 'hold';
      const more = fetchProjectMore(pk, 'x1');
      await until(() => held.has(`${pk}@x1`));
      const head = projectHeadOnce(pk);
      await until(() => held.has(pk));
      const tail = { rows: [crow(`${pk}-2`, 2, 400, { project_key: pk, title: '末页成员' })], next: null, total: null, ready: true };
      const first = order === '续页先回' ? more : head;
      if (order === '续页先回') release(`${pk}@x1`, tail);
      else release(pk, 503);
      await first;
      if (order === '续页先回') release(pk, 503);
      else release(`${pk}@x1`, tail);
      const [h, m] = await Promise.all([head, more]);
      assert.deepEqual([order, h.status, m.failed, keys(m.entry), m.entry.next], [order, 'stale', false, [`${pk}-1`, `${pk}-2`], null]);
    }
  } finally {
    hooks.deregister();
    delete globalThis.__TEST_AXIOS_BACKEND__;
    clearCatalogTopicIndex();
  }
  assert.deepEqual(olderCatalogNote('stale', false), { text: '更早话题没刷新成功，先列上次的', retry: true });
  // 页面接线：续页回来时 stale 原样留着（刷新失败的提示和重试还在），别的状态照续页结果改；状态只在首页的结果里整个换掉
  const hook = read('hooks/use-catalog.ts');
  const loadMore = hook.match(/const loadMore = useCallback\(\(\): void => \{[\s\S]*?\}, \[key, next, loadingMore\]\);/u);
  assert.ok(loadMore);
  assert.match(loadMore[0], /if \(!res\.failed\) setStatus\(\(s: ProjectCatalogStatus\) => \(s === 'stale' \? s : entryStatus\(entry\)\)\);/u);
  assert.equal(loadMore[0].match(/setStatus\(/gu).length, 1, '续页只在这一处改状态');
  assert.match(hook, /show\(res\.entry\);\s*setStatus\(res\.status\);/u, '首页的结果（成了或又失败）整个换掉状态');
});
