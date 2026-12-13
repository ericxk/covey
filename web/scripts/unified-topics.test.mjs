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

  // 全站总数：索引完整时加上快照里尚未进索引的新话题
  const byKey = new Map(merged.map((r) => [r.key, r]));
  assert.equal(
    computeAllTopicsTotal({
      catalogReady: true,
      catalogTotal: 4,
      catalogComplete: true,
      catalogByKey: byKey,
      snapTopicKeys: ['k3', 'brand-new'],
      ledger: null,
    }),
    5,
  );
  // 索引未就绪时退回总账（看板 + 更早 + 编号前）
  assert.equal(
    computeAllTopicsTotal({
      catalogReady: false,
      catalogTotal: null,
      catalogComplete: false,
      catalogByKey: new Map(),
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

  // 专项总数：2 个近期（其中 1 个是还没跑任务的空话题不在 catalog）+ 3 个已加载更早 + 5 个未翻到的更早 = 10
  const recent = [{ key: 'r1' }, { key: 'r-empty' }];
  const projCat = [row('r1', 30, '近1'), row('o1', 11, '老1'), row('o2', 12, '老2'), row('o3', 13, '老3')];
  const counts = computeProjectTopicCounts(recent, projCat, 9, true, true);
  assert.equal(counts.olderRows.length, 3);
  assert.equal(counts.olderTotal, 8);
  assert.equal(counts.allTotal, 10);

  // catalogRowToListRow 生成干净直达链接，不带 ?fetch=1
  const listRow = catalogRowToListRow(page2[0], projectTitles);
  assert.equal(listRow.to, '/topics/k2');
  assert.equal(listRow.older, true);
  assert.equal(listRow.sub, '产品打磨 · 超时重试');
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
      total: null,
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
