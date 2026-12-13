/**
 * 全部话题索引（GET /api/catalog）的前端共享状态与钩子：
 * - 全局索引仓库（catalogStore）：只拉更早话题（older=1，不在近期快照里的；近期话题快照里都有），看板、全部话题页、⌘K、
 *   侧栏筛选、正文 T 号转链和标签页恢复共用；第一页就带准确的更早数和索引总数，计数不随翻页变；
 * - 首份线上快照落地后低优先级预热，自动把所有更早 T 号并进 topicIndexStore，出错时有限退避重试、切回前台自动续拉；
 * - 专项更早成员钩子（useProjectCatalog）：按 project 拉这个专项的更早话题，切专项自动中止旧续载防串行；
 * - 按号直查（useCatalogNumber）：⌘K 输纯数字或 T 号时直接问这个号，不等预热；
 * - 话题掉出近期快照（adoptDroppedTopics）：先用上一份快照里的信息补成一行更早话题，再找服务端核实。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { create } from 'zustand';
import { CATALOG_PAGE_DEFAULT, CATALOG_PAGE_MOST, type SnapshotTopic, type TopicCatalogPage, type TopicCatalogRow } from '@shared/api.interface';
import { fetchCatalog, getServerDegraded, type Intent } from '@client/src/api/workbench';
import { mergeCatalogRows } from '@client/src/data/catalogData';
import { dropCatalogTopicIndex, mergeCatalogTopicIndex } from '@client/src/lib/topicIndex';

const WARM_MAX_PAGES = 30;
const WARM_YIELD_MS = 180;
const WARM_BACKOFF_MS: readonly number[] = [2_000, 4_000, 8_000, 16_000];
const HEAD_REFRESH_STALE_MS = 60_000;

/** 后台预热状态：idle 尚未启动；running 进行中（含退避重试）；complete 已拉齐；abandoned 已放弃（达重试或页数上限，切回前台可再续拉） */
export type CatalogWarmupStatus = 'idle' | 'running' | 'complete' | 'abandoned';

export interface CatalogState {
  /** 已拉到的更早话题行（老服务端不认 older 时也含近期的，用的地方都会按快照去掉近期的） */
  rows: readonly TopicCatalogRow[];
  byKey: ReadonlyMap<string, TopicCatalogRow>;
  /** 准确的更早话题数（第一页的 total）；老服务端不认 older 时是 null */
  olderTotal: number | null;
  /** 索引一共几行（不分近期更早）；还没拿到第一页是 null */
  allTotal: number | null;
  next: string | null;
  ready: boolean;
  fetched: boolean;
  complete: boolean;
  warmupStatus: CatalogWarmupStatus;
  loading: boolean;
  loadingMore: boolean;
  error: boolean;
  fetchedAt: number;
  /** 掉出近期的话题补进来或核实完一次就加一：开着的专项页据此重读它缓存里的更早成员 */
  droppedSeq: number;
}

const INITIAL: CatalogState = {
  rows: [],
  byKey: new Map<string, TopicCatalogRow>(),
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
  droppedSeq: 0,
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
  const cur: CatalogState = useCatalogStore.getState();
  // 续拉翻页途中若接口临时退回 ready: false（如 404/501 降级空页），保留现有游标并记 error，不误清游标或误标拉齐
  if (!isFirst && !page.ready && cur.ready) {
    useCatalogStore.setState({ loadingMore: false, error: true });
    return;
  }
  if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
  const rows: TopicCatalogRow[] = mergeCatalogRows(cur.rows, page.rows);
  const byKey = toByKey(rows);
  const next: string | null = isFirst
    ? (cur.complete ? null : (cur.rows.length > page.rows.length ? cur.next : page.next))
    : page.next;
  const complete: boolean = page.ready && next === null;
  // 只有第一页带总数：带 catalog_total 说明服务端认了 older，total 就是准确的更早数；不带是老服务端，total 是索引总数
  const counted: boolean = page.total !== null;
  const knowsOlder: boolean = page.catalog_total !== undefined;
  useCatalogStore.setState({
    rows,
    byKey,
    olderTotal: counted ? (knowsOlder ? page.total : null) : cur.olderTotal,
    allTotal: counted ? (knowsOlder ? (page.catalog_total ?? null) : page.total) : cur.allTotal,
    next,
    ready: page.ready || cur.ready,
    fetched: true,
    complete,
    warmupStatus: complete ? 'complete' : cur.warmupStatus,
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
      const page: TopicCatalogPage = await fetchCatalog({ limit: CATALOG_PAGE_MOST, older: true, intent });
      applyPage(page, true);
    } catch {
      useCatalogStore.setState({ loading: false, fetched: true, error: true });
    } finally {
      firstPageFlight = null;
    }
  })();
  return firstPageFlight;
}

/** 继续加载下一页更早话题（/topics 点击「载入更多」或滚底触发）；若首页曾失败则自动重试首页，并发调用优先合流在途请求 */
export async function loadMoreCatalog(limit: number = CATALOG_PAGE_DEFAULT, intent: Intent = 'user'): Promise<void> {
  const cur: CatalogState = useCatalogStore.getState();
  if (!cur.fetched || (!cur.next && cur.error)) {
    await ensureCatalogFirstPage(intent, true);
    return;
  }
  if (moreFlight) return moreFlight;
  if (cur.complete || !cur.next || cur.loadingMore) return;
  const cursor: string = cur.next;
  useCatalogStore.setState({ loadingMore: true, error: false });
  moreFlight = (async () => {
    try {
      const page: TopicCatalogPage = await fetchCatalog({ limit, before: cursor, older: true, intent });
      applyPage(page, false);
    } catch {
      useCatalogStore.setState({ loadingMore: false, error: true });
    } finally {
      moreFlight = null;
    }
  })();
  return moreFlight;
}

/** 失败后重试：没有游标且报错时重拉首页，已有游标则续拉下一页 */
export async function retryCatalog(intent: Intent = 'user'): Promise<void> {
  const cur: CatalogState = useCatalogStore.getState();
  if (!cur.next && cur.error) {
    await ensureCatalogFirstPage(intent, true);
    return;
  }
  await loadMoreCatalog(CATALOG_PAGE_DEFAULT, intent);
}

const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

/** 低优先级后台预热全部更早话题，供正文 T 号跳转、⌘K、侧栏筛选和标签恢复使用（每页 200，几百个更早话题两三页拉齐）；
 *  遇错有限退避重试，重试耗尽记为 abandoned */
export function startCatalogWarmup(): void {
  if (warmRunning) return;
  if (useCatalogStore.getState().complete) {
    useCatalogStore.setState({ warmupStatus: 'complete' });
    return;
  }
  warmRunning = true;
  useCatalogStore.setState({ warmupStatus: 'running' });
  void (async () => {
    let retries = 0;
    let pagesPulled = 0;
    try {
      while (pagesPulled < WARM_MAX_PAGES) {
        const before: CatalogState = useCatalogStore.getState();
        if (before.complete) {
          useCatalogStore.setState({ warmupStatus: 'complete' });
          return;
        }
        if (getServerDegraded() !== 'ok') {
          if (retries >= WARM_BACKOFF_MS.length) {
            useCatalogStore.setState({ warmupStatus: 'abandoned' });
            return;
          }
          await sleep(WARM_BACKOFF_MS[retries]);
          retries += 1;
          continue;
        }

        const prevCursor: string | null = before.next;
        const prevRowCount: number = before.rows.length;
        const needFirst: boolean = !before.fetched || (!before.next && (before.error || !before.ready));
        if (needFirst) {
          await ensureCatalogFirstPage('prefetch', before.error || !before.ready);
        } else if (before.next) {
          await loadMoreCatalog(CATALOG_PAGE_MOST, 'prefetch');
        } else {
          break;
        }

        const after: CatalogState = useCatalogStore.getState();
        if (after.complete) {
          useCatalogStore.setState({ warmupStatus: 'complete' });
          return;
        }
        if (after.error || !after.ready) {
          if (retries >= WARM_BACKOFF_MS.length) {
            useCatalogStore.setState({ warmupStatus: 'abandoned' });
            return;
          }
          await sleep(WARM_BACKOFF_MS[retries]);
          retries += 1;
          continue;
        }
        const advanced: boolean = after.next !== prevCursor || after.rows.length > prevRowCount;
        if (!advanced) {
          if (retries >= WARM_BACKOFF_MS.length) {
            useCatalogStore.setState({ warmupStatus: 'abandoned' });
            return;
          }
          await sleep(WARM_BACKOFF_MS[retries]);
          retries += 1;
          continue;
        }
        retries = 0;
        pagesPulled += 1;
        if (!after.next) {
          useCatalogStore.setState({ warmupStatus: 'complete' });
          return;
        }
        await sleep(WARM_YIELD_MS);
      }
      const fin: CatalogState = useCatalogStore.getState();
      useCatalogStore.setState({ warmupStatus: fin.complete ? 'complete' : 'abandoned' });
    } finally {
      warmRunning = false;
    }
  })();
}

/** 外壳在线上快照首次落地后触发后台预热；切回前台时若未拉齐则自动续拉 */
export function useCatalogWarmup(snapLive: boolean): void {
  useEffect(() => {
    if (!snapLive) return undefined;
    const t = setTimeout(() => {
      startCatalogWarmup();
    }, 350);
    const onVisible = (): void => {
      if (typeof document !== 'undefined' && document.visibilityState !== 'visible') return;
      const st: CatalogState = useCatalogStore.getState();
      if (!st.complete && !warmRunning) startCatalogWarmup();
    };
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', onVisible);
    }
    return () => {
      clearTimeout(t);
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', onVisible);
      }
    };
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
  /** 已拉到的这个专项的更早成员行 */
  rows: readonly TopicCatalogRow[];
  /** 这个专项准确的更早成员数；老服务端不认 older 时是 null */
  olderTotal: number | null;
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
  olderTotal: number | null;
  next: string | null;
  ready: boolean;
  at: number;
}

const projectCatalogCache = new Map<string, ProjectCacheEntry>();

/** 单个专项的更早成员（GET /api/catalog?project=...&older=1），首次拿 200 条并支持继续翻页，切换专项时自动中止旧续载防串行 */
export function useProjectCatalog(projectKey: string | null | undefined, enabled = true): ProjectCatalogResult {
  const key: string = projectKey ?? '';
  const activeKeyRef = useRef<string>(key);
  activeKeyRef.current = key;
  const moreCtrlRef = useRef<AbortController | null>(null);
  const cached: ProjectCacheEntry | undefined = key ? projectCatalogCache.get(key) : undefined;
  const [rows, setRows] = useState<TopicCatalogRow[]>(() => cached?.rows ?? []);
  const [olderTotal, setOlderTotal] = useState<number | null>(() => cached?.olderTotal ?? null);
  const [next, setNext] = useState<string | null>(() => cached?.next ?? null);
  const [ready, setReady] = useState<boolean>(() => cached?.ready ?? false);
  const [loading, setLoading] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [error, setError] = useState<boolean>(false);
  const [epoch, setEpoch] = useState<number>(0);

  useEffect(() => {
    moreCtrlRef.current?.abort();
    moreCtrlRef.current = null;
    setLoadingMore(false);
    if (!key || !enabled) return undefined;
    const hit: ProjectCacheEntry | undefined = projectCatalogCache.get(key);
    if (hit) {
      setRows(hit.rows);
      setOlderTotal(hit.olderTotal);
      setNext(hit.next);
      setReady(hit.ready);
      setError(false);
      if (epoch === 0 && Date.now() - hit.at < HEAD_REFRESH_STALE_MS) return undefined;
    } else {
      setRows([]);
      setOlderTotal(null);
      setNext(null);
      setReady(false);
    }
    const reqKey: string = key;
    const ctrl = new AbortController();
    setLoading(!hit);
    setError(false);
    void fetchCatalog({ project: reqKey, limit: CATALOG_PAGE_MOST, older: true, intent: 'user', signal: ctrl.signal })
      .then((page: TopicCatalogPage) => {
        if (ctrl.signal.aborted || activeKeyRef.current !== reqKey) return;
        if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
        const merged: TopicCatalogRow[] = hit ? mergeCatalogRows(hit.rows, page.rows) : page.rows;
        const entry: ProjectCacheEntry = {
          rows: merged,
          olderTotal: page.catalog_total !== undefined ? page.total : null,
          next: hit && hit.rows.length > page.rows.length ? hit.next : page.next,
          ready: page.ready,
          at: Date.now(),
        };
        projectCatalogCache.set(reqKey, entry);
        setRows(entry.rows);
        setOlderTotal(entry.olderTotal);
        setNext(entry.next);
        setReady(entry.ready);
        setLoading(false);
      })
      .catch(() => {
        if (ctrl.signal.aborted || activeKeyRef.current !== reqKey) return;
        setLoading(false);
        setError(true);
      });
    return () => {
      ctrl.abort();
      moreCtrlRef.current?.abort();
      moreCtrlRef.current = null;
    };
  }, [key, enabled, epoch]);

  const loadMore = useCallback((): void => {
    if (!key || !next || loadingMore) return;
    const reqKey: string = key;
    const cursor: string = next;
    moreCtrlRef.current?.abort();
    const ctrl = new AbortController();
    moreCtrlRef.current = ctrl;
    setLoadingMore(true);
    setError(false);
    void fetchCatalog({ project: reqKey, limit: CATALOG_PAGE_DEFAULT, before: cursor, older: true, intent: 'user', signal: ctrl.signal })
      .then((page: TopicCatalogPage) => {
        if (ctrl.signal.aborted || activeKeyRef.current !== reqKey) return;
        if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
        setRows((prev: TopicCatalogRow[]) => {
          if (activeKeyRef.current !== reqKey) return prev;
          const merged: TopicCatalogRow[] = mergeCatalogRows(prev, page.rows);
          const cur: ProjectCacheEntry | undefined = projectCatalogCache.get(reqKey);
          projectCatalogCache.set(reqKey, {
            rows: merged,
            olderTotal: cur ? cur.olderTotal : null,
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
        if (ctrl.signal.aborted || activeKeyRef.current !== reqKey) return;
        setLoadingMore(false);
        setError(true);
      });
  }, [key, next, loadingMore]);

  // 话题掉出近期时改的是缓存（adoptDroppedTopics、verifyDropped），开着的专项页跟着重读：计数不先少一个再回来
  const droppedSeq: number = useCatalogStore((s: CatalogState) => s.droppedSeq);
  useEffect(() => {
    const entry: ProjectCacheEntry | undefined = key && droppedSeq > 0 ? projectCatalogCache.get(key) : undefined;
    if (!entry) return;
    setRows(entry.rows);
    setOlderTotal(entry.olderTotal);
  }, [key, droppedSeq]);

  const retry = useCallback((): void => {
    setEpoch((n: number) => n + 1);
  }, []);

  return {
    rows,
    olderTotal,
    ready,
    loading,
    loadingMore,
    hasMore: Boolean(next),
    error,
    loadMore,
    retry,
  };
}

/* 话题掉出近期快照（Covey 整理时删掉 30 天没动的、取回过的到期、老话题取消置顶）的那一刻，它已经是更早话题，但全局索引只拉
 * older=1、页面加载时它还在近期，索引里没有它：外壳会把它开着的签当成已删关掉，话题页页头丢号和标题，正文 T 号断链，/topics
 * 更早段少一条。所以先拿它上一份快照里的信息补成一行，再找服务端核实。 */

/** 补进来、还没核实的行（key → 那一行） */
const unverified = new Map<string, TopicCatalogRow>();
let verifyRunning = false;

/** 已缓存的专项更早成员跟着改：add 并进它所在的专项（原来没有才加一个数），gone 从缓存了它的专项拿掉（减一个数），
 *  swap 换成服务端的行（只换缓存里本来有的，不动数） */
function patchProjectCaches(change: { add?: readonly TopicCatalogRow[]; gone?: ReadonlySet<string>; swap?: readonly TopicCatalogRow[] }): void {
  for (const [pk, entry] of projectCatalogCache) {
    const had = new Set<string>(entry.rows.map((r: TopicCatalogRow) => r.key));
    const gone: string[] = change.gone ? [...change.gone].filter((k: string) => had.has(k)) : [];
    const add: TopicCatalogRow[] = (change.add ?? []).filter((r: TopicCatalogRow) => r.project_key === pk && !had.has(r.key));
    const swap: TopicCatalogRow[] = (change.swap ?? []).filter((r: TopicCatalogRow) => had.has(r.key));
    if (gone.length + add.length + swap.length === 0) continue;
    const kept: TopicCatalogRow[] = gone.length ? entry.rows.filter((r: TopicCatalogRow) => !change.gone?.has(r.key)) : entry.rows;
    const delta: number = add.length - gone.length;
    projectCatalogCache.set(pk, {
      ...entry,
      rows: mergeCatalogRows(kept, [...add, ...swap]),
      olderTotal: entry.olderTotal === null ? null : Math.max(0, entry.olderTotal + delta),
    });
  }
}

/**
 * 近期快照换了一份（use-snapshot.ts 在更新 T 号表之前调）：上一份里有、这一份没有、索引里也没有的普通话题，用它在上一份里的
 * 号、标题、专项、最后活动补成更早话题行，并进全局索引、T 号表和已缓存的专项，更早数跟着加；然后核实（verifyDropped）。
 * 索引第一页还没到（到了自然带上它）、库里没有索引表、老服务端（不认 older，近期话题本来就在索引里）时不补。
 */
export function adoptDroppedTopics(prev: readonly SnapshotTopic[] | undefined, next: readonly SnapshotTopic[]): void {
  const cur: CatalogState = useCatalogStore.getState();
  if (!prev || prev === next || !cur.fetched || !cur.ready || cur.olderTotal === null) return;
  const still = new Set<string>(next.map((t: SnapshotTopic) => t.key));
  const rows: TopicCatalogRow[] = prev
    .filter((t: SnapshotTopic) => t.kind === 'topic' && !still.has(t.key) && !cur.byKey.has(t.key))
    .map((t: SnapshotTopic) => ({
      key: t.key,
      number: t.number,
      title: t.title,
      project_key: t.project_key,
      essence: t.gist?.essence ?? '',
      at: t.updated_at,
      chat: t.chat?.key ?? '',
    }));
  if (rows.length === 0) return;
  for (const r of rows) unverified.set(r.key, r);
  mergeCatalogTopicIndex(rows);
  const merged: TopicCatalogRow[] = mergeCatalogRows(cur.rows, rows);
  patchProjectCaches({ add: rows });
  useCatalogStore.setState({ rows: merged, byKey: toByKey(merged), olderTotal: cur.olderTotal + rows.length, droppedSeq: cur.droppedSeq + 1 });
  void verifyDropped();
}

/** 核实补进来的行：先等在途的第一页（掉出去之前发的，不算数），再强制重拉一次，拿到服务端新的更早数，多数掉出去的话题也就在
 *  这一页里换成了服务端的行；不在这一页的按号单查，查到就换成服务端的行，查不到（真删了，或又回到近期）就从索引、T 号表和专项
 *  缓存里拿掉，外壳下一次清理就会关掉真删了的话题的签。第一页没拉成、没号、单查失败的先留着，等以后刷新索引 */
async function verifyDropped(): Promise<void> {
  if (verifyRunning) return;
  verifyRunning = true;
  try {
    while (unverified.size > 0) {
      const batch: TopicCatalogRow[] = [...unverified.values()];
      unverified.clear();
      if (firstPageFlight) await firstPageFlight;
      await ensureCatalogFirstPage('prefetch', true);
      if (useCatalogStore.getState().error) return;
      const swapped: TopicCatalogRow[] = [];
      const gone: TopicCatalogRow[] = [];
      for (const row of batch) {
        const now: TopicCatalogRow | undefined = useCatalogStore.getState().byKey.get(row.key);
        if (now !== row) {
          if (now) swapped.push(now);
          continue;
        }
        if (row.number === null) continue;
        const page: TopicCatalogPage | null = await fetchCatalog({ number: row.number, older: true, limit: CATALOG_PAGE_DEFAULT, intent: 'prefetch' })
          // 单查失败先留着这一行（和以前全量索引时一样），等以后刷新索引
          .catch(() => null);
        if (!page) continue;
        const found: TopicCatalogRow | undefined = page.rows.find((r: TopicCatalogRow) => r.key === row.key);
        if (found) swapped.push(found);
        else gone.push(row);
      }
      if (gone.length + swapped.length === 0) continue;
      const st: CatalogState = useCatalogStore.getState();
      const goneKeys = new Set<string>(gone.map((r: TopicCatalogRow) => r.key));
      if (gone.length) dropCatalogTopicIndex(gone);
      if (swapped.length) mergeCatalogTopicIndex(swapped);
      const rows: TopicCatalogRow[] = mergeCatalogRows(st.rows.filter((r: TopicCatalogRow) => !goneKeys.has(r.key)), swapped);
      patchProjectCaches({ gone: goneKeys, swap: swapped });
      useCatalogStore.setState({ rows, byKey: toByKey(rows), droppedSeq: st.droppedSeq + 1 });
    }
  } finally {
    verifyRunning = false;
  }
}

interface NumberHit {
  rows: readonly TopicCatalogRow[];
  at: number;
}

const NO_ROWS: readonly TopicCatalogRow[] = [];
/** 按号直查过的结果，键是 `号|专项`；同一个号 HEAD_REFRESH_STALE_MS 内不重查 */
const numberHits = new Map<string, NumberHit>();

/**
 * 按号直查索引（GET /api/catalog?number=N，带 project 时只查这个专项的）：⌘K 输纯数字或 T 号、近期快照和已拉的更早话题里
 * 都没有这个号时用，不等后台预热翻到它。n 为 null 不查；查到的行顺手并进 T 号小表
 */
export function useCatalogNumber(n: number | null, project: string | null): readonly TopicCatalogRow[] {
  const cacheKey: string = n === null ? '' : `${n}|${project ?? ''}`;
  const [rows, setRows] = useState<readonly TopicCatalogRow[]>(() => numberHits.get(cacheKey)?.rows ?? NO_ROWS);
  useEffect(() => {
    if (n === null) {
      setRows(NO_ROWS);
      return undefined;
    }
    const hit: NumberHit | undefined = numberHits.get(cacheKey);
    setRows(hit ? hit.rows : NO_ROWS);
    if (hit && Date.now() - hit.at < HEAD_REFRESH_STALE_MS) return undefined;
    const ctrl = new AbortController();
    fetchCatalog({ number: n, project, limit: CATALOG_PAGE_DEFAULT, intent: 'user', signal: ctrl.signal })
      .then((page: TopicCatalogPage) => {
        if (ctrl.signal.aborted) return;
        // 老服务端不认 number，回的是普通第一页：只留号对上的
        const found: TopicCatalogRow[] = page.rows.filter((r: TopicCatalogRow) => r.number === n);
        if (found.length > 0) mergeCatalogTopicIndex(found);
        numberHits.set(cacheKey, { rows: found, at: Date.now() });
        setRows(found);
      })
      // 没查成不记缓存，下次再输这个号重查；这次 ⌘K 照旧用本地和服务端搜索的结果
      .catch(() => undefined);
    return () => ctrl.abort();
  }, [cacheKey, n, project]);
  return rows;
}
