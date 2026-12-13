/**
 * 全部话题索引（GET /api/catalog）的前端共享状态与钩子：
 * - 全局索引仓库（catalogStore）：看板、全部话题页、⌘K、侧栏筛选、正文 T 号转链和标签页恢复共用；
 * - 首份线上快照落地后低优先级预热，自动把所有 T 号并进 topicIndexStore；
 * - 专项全量成员钩子（useProjectCatalog）：按 project 拉取该专项全部话题，支持超过 200 条继续翻页。
 */
import { useCallback, useEffect, useState } from 'react';
import { create } from 'zustand';
import { CATALOG_PAGE_DEFAULT, CATALOG_PAGE_MOST, type TopicCatalogPage, type TopicCatalogRow } from '@shared/api.interface';
import { fetchCatalog, getServerDegraded, type Intent } from '@client/src/api/workbench';
import { mergeCatalogRows } from '@client/src/data/catalogData';
import { mergeCatalogTopicIndex } from '@client/src/lib/topicIndex';

const WARM_MAX_PAGES = 30;
const WARM_YIELD_MS = 180;
const HEAD_REFRESH_STALE_MS = 60_000;

export interface CatalogState {
  rows: readonly TopicCatalogRow[];
  byKey: ReadonlyMap<string, TopicCatalogRow>;
  total: number | null;
  next: string | null;
  ready: boolean;
  fetched: boolean;
  complete: boolean;
  loading: boolean;
  loadingMore: boolean;
  error: boolean;
  fetchedAt: number;
}

const INITIAL: CatalogState = {
  rows: [],
  byKey: new Map<string, TopicCatalogRow>(),
  total: null,
  next: null,
  ready: false,
  fetched: false,
  complete: false,
  loading: false,
  loadingMore: false,
  error: false,
  fetchedAt: 0,
};

export const useCatalogStore = create<CatalogState>(() => INITIAL);

let firstPageFlight: Promise<void> | null = null;
let moreFlight: Promise<void> | null = null;
let warmRunning = false;

function toByKey(rows: readonly TopicCatalogRow[]): Map<string, TopicCatalogRow> {
  const m = new Map<string, TopicCatalogRow>();
  for (const r of rows) m.set(r.key, r);
  return m;
}

function applyPage(page: TopicCatalogPage, isFirst: boolean): void {
  if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
  const cur: CatalogState = useCatalogStore.getState();
  const rows: TopicCatalogRow[] = mergeCatalogRows(cur.rows, page.rows);
  const byKey = toByKey(rows);
  const next: string | null = isFirst
    ? (cur.complete ? null : (cur.rows.length > page.rows.length ? cur.next : page.next))
    : page.next;
  const complete: boolean = page.ready && next === null;
  const total: number | null = page.total !== null ? page.total : cur.total;
  useCatalogStore.setState({
    rows,
    byKey,
    total,
    next,
    ready: page.ready || cur.ready,
    fetched: true,
    complete,
    loading: false,
    loadingMore: false,
    error: false,
    fetchedAt: isFirst ? Date.now() : cur.fetchedAt,
  });
}

/** 确保第一页已加载（看板、全部话题页、预热共用，去重并发） */
export async function ensureCatalogFirstPage(intent: Intent = 'prefetch', force = false): Promise<void> {
  const cur: CatalogState = useCatalogStore.getState();
  if (!force && cur.fetched && !cur.error) {
    if (Date.now() - cur.fetchedAt < HEAD_REFRESH_STALE_MS) return;
  }
  if (firstPageFlight) return firstPageFlight;
  const hadData: boolean = cur.fetched && cur.rows.length > 0;
  if (!hadData) useCatalogStore.setState({ loading: true, error: false });
  firstPageFlight = (async () => {
    try {
      const page: TopicCatalogPage = await fetchCatalog({ limit: CATALOG_PAGE_MOST, intent });
      applyPage(page, true);
    } catch {
      useCatalogStore.setState({ loading: false, fetched: true, error: true });
    } finally {
      firstPageFlight = null;
    }
  })();
  return firstPageFlight;
}

/** 继续加载下一页更早话题（/topics 点击「载入更多」或滚底触发） */
export async function loadMoreCatalog(limit: number = CATALOG_PAGE_DEFAULT, intent: Intent = 'user'): Promise<void> {
  const cur: CatalogState = useCatalogStore.getState();
  if (!cur.fetched) {
    await ensureCatalogFirstPage(intent, true);
    return;
  }
  if (cur.complete || !cur.next || cur.loadingMore) return;
  if (moreFlight) return moreFlight;
  const cursor: string = cur.next;
  useCatalogStore.setState({ loadingMore: true, error: false });
  moreFlight = (async () => {
    try {
      const page: TopicCatalogPage = await fetchCatalog({ limit, before: cursor, intent });
      applyPage(page, false);
    } catch {
      useCatalogStore.setState({ loadingMore: false, error: true });
    } finally {
      moreFlight = null;
    }
  })();
  return moreFlight;
}

const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

/** 低优先级后台预热全部话题索引，供正文 T 号跳转、⌘K、侧栏筛选和标签恢复使用 */
export function startCatalogWarmup(): void {
  if (warmRunning) return;
  warmRunning = true;
  void (async () => {
    try {
      await ensureCatalogFirstPage('prefetch');
      for (let i = 1; i < WARM_MAX_PAGES; i += 1) {
        const st: CatalogState = useCatalogStore.getState();
        if (!st.ready || st.complete || !st.next || st.error) break;
        if (getServerDegraded() !== 'ok') break;
        await sleep(WARM_YIELD_MS);
        const again: CatalogState = useCatalogStore.getState();
        if (!again.ready || again.complete || !again.next || again.error) break;
        if (getServerDegraded() !== 'ok') break;
        await loadMoreCatalog(CATALOG_PAGE_MOST, 'prefetch');
      }
    } finally {
      warmRunning = false;
    }
  })();
}

/** 外壳在线上快照首次落地后触发一次后台预热 */
export function useCatalogWarmup(snapLive: boolean): void {
  useEffect(() => {
    if (!snapLive) return;
    const t = setTimeout(() => {
      startCatalogWarmup();
    }, 350);
    return () => clearTimeout(t);
  }, [snapLive]);
}

/** 订阅全部话题索引全局状态（并可按需触发首屏刷新） */
export function useCatalogSummary(autoFetch = false): CatalogState {
  const state = useCatalogStore();
  useEffect(() => {
    if (!autoFetch) return;
    void ensureCatalogFirstPage('user');
  }, [autoFetch]);
  return state;
}

/** 按 key 查一条索引行（用于老话题打开过渡页、标签标题与托管范围兜底） */
export function useCatalogRow(key: string | null | undefined): TopicCatalogRow | undefined {
  return useCatalogStore((s: CatalogState) => (key ? s.byKey.get(key) : undefined));
}

export interface ProjectCatalogResult {
  rows: readonly TopicCatalogRow[];
  total: number | null;
  ready: boolean;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  error: boolean;
  loadMore: () => void;
  retry: () => void;
}

interface ProjectCacheEntry {
  rows: TopicCatalogRow[];
  total: number | null;
  next: string | null;
  ready: boolean;
  at: number;
}

const projectCatalogCache = new Map<string, ProjectCacheEntry>();

/** 单个专项的全部成员索引（GET /api/catalog?project=...），首次拿 200 条并支持继续翻页 */
export function useProjectCatalog(projectKey: string | null | undefined, enabled = true): ProjectCatalogResult {
  const key: string = projectKey ?? '';
  const cached: ProjectCacheEntry | undefined = key ? projectCatalogCache.get(key) : undefined;
  const [rows, setRows] = useState<TopicCatalogRow[]>(() => cached?.rows ?? []);
  const [total, setTotal] = useState<number | null>(() => cached?.total ?? null);
  const [next, setNext] = useState<string | null>(() => cached?.next ?? null);
  const [ready, setReady] = useState<boolean>(() => cached?.ready ?? false);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [error, setError] = useState<boolean>(false);
  const [epoch, setEpoch] = useState<number>(0);

  useEffect(() => {
    if (!key || !enabled) return;
    const hit: ProjectCacheEntry | undefined = projectCatalogCache.get(key);
    if (hit) {
      setRows(hit.rows);
      setTotal(hit.total);
      setNext(hit.next);
      setReady(hit.ready);
      setError(false);
      if (epoch === 0 && Date.now() - hit.at < HEAD_REFRESH_STALE_MS) return;
    } else {
      setRows([]);
      setTotal(null);
      setNext(null);
      setReady(false);
    }
    const ctrl = new AbortController();
    setLoading(!hit);
    setError(false);
    void fetchCatalog({ project: key, limit: CATALOG_PAGE_MOST, intent: 'user', signal: ctrl.signal })
      .then((page: TopicCatalogPage) => {
        if (ctrl.signal.aborted) return;
        if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
        const merged: TopicCatalogRow[] = hit ? mergeCatalogRows(hit.rows, page.rows) : page.rows;
        const entry: ProjectCacheEntry = {
          rows: merged,
          total: page.total,
          next: hit && hit.rows.length > page.rows.length ? hit.next : page.next,
          ready: page.ready,
          at: Date.now(),
        };
        projectCatalogCache.set(key, entry);
        setRows(entry.rows);
        setTotal(entry.total);
        setNext(entry.next);
        setReady(entry.ready);
        setLoading(false);
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        setLoading(false);
        setError(true);
      });
    return () => ctrl.abort();
  }, [key, enabled, epoch]);

  const loadMore = useCallback((): void => {
    if (!key || !next || loadingMore) return;
    const cursor: string = next;
    setLoadingMore(true);
    setError(false);
    void fetchCatalog({ project: key, limit: CATALOG_PAGE_DEFAULT, before: cursor, intent: 'user' })
      .then((page: TopicCatalogPage) => {
        if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
        setRows((prev: TopicCatalogRow[]) => {
          const merged: TopicCatalogRow[] = mergeCatalogRows(prev, page.rows);
          const cur: ProjectCacheEntry | undefined = projectCatalogCache.get(key);
          projectCatalogCache.set(key, {
            rows: merged,
            total: cur?.total ?? page.total,
            next: page.next,
            ready: page.ready || Boolean(cur?.ready),
            at: Date.now(),
          });
          return merged;
        });
        setNext(page.next);
        setLoadingMore(false);
      })
      .catch(() => {
        setLoadingMore(false);
        setError(true);
      });
  }, [key, next, loadingMore]);

  const retry = useCallback((): void => {
    setEpoch((n: number) => n + 1);
  }, []);

  return {
    rows,
    total,
    ready,
    loading,
    loadingMore,
    hasMore: Boolean(next),
    error,
    loadMore,
    retry,
  };
}
