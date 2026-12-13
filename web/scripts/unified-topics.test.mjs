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
  assert.match(catalogHook, /if \(moreFlight\) return moreFlight;\s*if \(cur\.complete \|\| !cur\.next \|\| cur\.loadingMore\) return;/u, 'loadMoreCatalog 须先合流在途 moreFlight 再判 loadingMore');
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
  assert.match(mem, /useTopicIndexStore/u);

  const aut = read('cv/settings/AutonomyScopePanel.tsx');
  assert.doesNotMatch(aut, /历史话题（不在近期快照中）/u);

  const brief = read('cv/ProjectBriefOne.tsx');
  assert.match(brief, /data-testid="brief-older-topics-toggle"/u);
  assert.match(brief, /更早 \{olderTotal\} 个/u);
  assert.match(brief, /allTopicsTotal=\{displayTopicTotal\}/u);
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
      } else if (p.before) {
        data = { rows: [cat('o-3', 3, '更早三', 1_000)], next: null, total: null, catalog_total: null, ready: true };
      } else if (!dropped) {
        data = { rows: [cat('o-1', 1, '更早一', 3_000), cat('o-2', 2, '更早二', 2_000)], next: 'c1', total: 3, catalog_total: 7, ready: true };
      } else {
        data = { rows: [cat('r-11', 11, '服务端十一', 8_000, 'p1'), cat('o-1', 1, '更早一', 3_000)], next: 'c2', total: 5, catalog_total: 6, ready: true };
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

    // 核实：强制重拉第一页（T11 换成服务端的行，拿到新的更早数 5），T12、T13 按号单查
    for (let i = 0; i < 80 && useCatalogStore.getState().byKey.has('r-12'); i += 1) await new Promise((r) => setTimeout(r, 25));
    const done = useCatalogStore.getState();
    assert.equal(done.byKey.get('r-11').title, '服务端十一');
    assert.equal(done.byKey.get('r-13').title, '服务端十三', '第一页没有的按号查到，换成服务端的行');
    assert.equal(done.byKey.has('r-12'), false, '真删了的（按号查不到）从索引里拿掉，外壳下次清理就关它的签');
    assert.equal(useTopicIndexStore.getState().byNumber.get(12), undefined, '真删了的 T12 不再转链');
    assert.equal(useTopicIndexStore.getState().byNumber.get(13), 'r-13');
    assert.deepEqual([done.olderTotal, done.allTotal, done.complete], [5, 6, true], '更早数换成服务端的，拉齐状态不丢');
    assert.equal(countOlder(done.rows, snapKeys, done.olderTotal, done.complete), 5);
    assert.deepEqual(asked.map((p) => (p.number !== undefined ? `number=${p.number}` : `first older=${p.older}`)), ['first older=1', 'number=12', 'number=13'],
      '只重拉一次第一页，第一页已带回的 T11 不再单查');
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
