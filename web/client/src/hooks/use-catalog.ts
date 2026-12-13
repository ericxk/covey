/**
 * 全部话题索引（GET /api/catalog）的前端共享状态与钩子：
 * - 全局索引仓库（catalogStore）：只拉更早话题（older=1，不在近期快照里的；近期话题快照里都有），看板、全部话题页、⌘K、
 *   侧栏筛选、正文 T 号转链和标签页恢复共用；第一页就带准确的更早数和索引总数，计数不随翻页变；
 * - 首份线上快照落地后低优先级预热，自动把所有更早 T 号并进 topicIndexStore，出错时有限退避重试、切回前台自动续拉；
 * - 首页每次到了都按它重新分页、跟缓存对齐（catalogData.ts 的 catalogHead / catalogMore）：首页没有下一页就照它替换，有下一页就
 *   按新游标从头翻一轮（首页和总数没变也可能是末页换了人），翻完、回过的行不少于总数才拿掉没见过的行，少了有限次重翻；
 *   旧一轮迟到的续页按轮次丢掉；
 * - 专项更早成员（fetchProjectHead / fetchProjectMore / useProjectCatalog）：每个专项的缓存记着自己这一轮是哪次首页起的，
 *   旧首页、旧续页迟到时按轮次和游标丢掉；同一专项在途的首页只发一次（projectHeadOnce）；更早数按成员记账，挪进挪出不重复加减；
 *   首屏失败、没有索引、刷新失败先显示上次的、确实为空分开报；
 * - 按号直查（useCatalogNumber）：⌘K 和专项简报输纯数字或 T 号时直接问这个号，不等预热；
 * - 话题掉出近期快照（adoptDroppedTopics）：先用上一份快照里的信息补成一行更早话题，再找服务端核实，核实有结论前对齐不拿掉它。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { create } from 'zustand';
import { CATALOG_PAGE_DEFAULT, CATALOG_PAGE_MOST, type SnapshotTopic, type TopicCatalogPage, type TopicCatalogRow } from '@shared/api.interface';
import { fetchCatalog, getServerDegraded, type Intent } from '@client/src/api/workbench';
import { catalogHead, catalogMore, mergeCatalogRows, type ProjectCatalogStatus } from '@client/src/data/catalogData';
import { dropCatalogTopicIndex, mergeCatalogTopicIndex } from '@client/src/lib/topicIndex';

const WARM_MAX_PAGES = 30;
const WARM_YIELD_MS = 180;
const WARM_BACKOFF_MS: readonly number[] = [2_000, 4_000, 8_000, 16_000];
const HEAD_REFRESH_STALE_MS = 60_000;
/** 一轮翻完回过的行比总数少时，最多再从首页重翻几轮；还少就记 error，等用户点重试或下次刷新 */
const SHORT_ROUNDS_MOST = 2;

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
/** 在途续页属于哪一轮：首页刷新开了新一轮后，旧一轮的续页不再合流 */
let moreRound = 0;
let warmRunning = false;
/** 第几轮翻页：每次首页到了加一，旧一轮迟到的续页按它丢掉 */
let catalogRound = 0;
/** 这一轮服务端回过的行和首页说的总数（catalogHead / catalogMore），翻完按它们对齐；roundSeen 为 null 是这一轮已经翻完 */
let roundSeen: ReadonlySet<string> | null = null;
let roundTotal: number | null = null;
/** 这一轮里核实落定、服务端有的行：翻完对齐时不拿掉，但不算进 roundSeen。缺不缺行只看分页实际回过的键，
 *  核实补进来的行顶不了分页漏掉的行 */
let roundKept = new Set<string>();
/** 连着几轮翻完回过的行比总数少：翻对一轮清零 */
let shortRounds = 0;
/** 服务端回了 ready 的首页一共几次：核实掉出近期的话题时据此判断这次首页刷新成没成 */
let headsApplied = 0;
/** 全局目录的首页、续页一共发出过几次（发请求时加一）：补行时记下当时的号，之后发出的目录页写过这一行才算服务端的新版本 */
let catalogAsks = 0;

/** 补进来、还没核实的行（key → 那一行）：在途核对的、上次没核实成等下次刷新再核的都在这里，全局和专项的首页、末页对齐都不拿掉 */
const unverified = new Map<string, TopicCatalogRow>();
/** 上次没核实成的（首页没刷新成、单查失败、服务端回降级空页或说不准）：等下一次首页刷新再核，不在同一轮里反复查 */
const verifyLater = new Set<string>();
let verifyRunning = false;
/** 补行和核实落定的先后号：补一次行、落定一行都加一。专项首页、续页发请求时记下它，回来时把这之后落定的结论盖上去、改正更早数 */
let verifySeq = 0;
/** 专项请求在途期间落定的核实结论：key → 落定号和服务端的行（null 是服务端确认没有）。在途的专项请求都回来了就清空 */
const settledFacts = new Map<string, { seq: number; row: TopicCatalogRow | null }>();
/** 在途的专项首页、续页个数 */
let projectFlights = 0;
/** 还在核实的行是在全局目录发出第几次请求之后补进来（或改记成待再核）的（catalogAsks）：比它早发出的目录页是旧的，
 *  回来得再晚也不算核实过 */
const verifyFrom = new Map<string, number>();
/** 补进来（或改记成待再核）以后才发出的服务端目录页（applyHead、applyMore）写过的、还在核实的行。单查前写过就照目录的行落定；
 *  单查途中写过，就不按单查的答复删它、改它的归属 */
const verifyRewrites = new Set<string>();

/** 目录页写进来的行里有还在核实的、这一页又是补行以后才发出的（ask 是这一页发出时的号），记下它被写过 */
function noteRewrites(rows: readonly TopicCatalogRow[], ask: number): void {
  for (const r of rows) {
    const from: number | undefined = verifyFrom.get(r.key);
    if (from !== undefined && ask > from) verifyRewrites.add(r.key);
  }
}

const verifyingKeys = (): ReadonlySet<string> => new Set<string>(unverified.keys());

function toByKey(rows: readonly TopicCatalogRow[]): Map<string, TopicCatalogRow> {
  const m = new Map<string, TopicCatalogRow>();
  for (const r of rows) m.set(r.key, r);
  return m;
}

/** 按号直查的缓存里有拿掉或换了归属的行就作废那一条，下次输这个号重查 */
function forgetNumberHits(changed: readonly TopicCatalogRow[]): void {
  if (!changed.length) return;
  const gone = new Set<string>(changed.map((r: TopicCatalogRow) => r.key));
  for (const [k, hit] of numberHits) {
    if (hit.rows.some((r: TopicCatalogRow) => gone.has(r.key))) numberHits.delete(k);
  }
}

/** 这一轮翻完时回过的行比总数少就记一次，翻齐了清零；超过 SHORT_ROUNDS_MOST 轮还少返回 true（记 error，不再自动重翻） */
function countShort(round: { short: boolean; complete: boolean }): boolean {
  if (round.complete) shortRounds = 0;
  if (round.short) shortRounds += 1;
  return round.short && shortRounds > SHORT_ROUNDS_MOST;
}

/** 首页到了：按这次首页重新分页（catalogHead）。ask 是这一页发出时的号（catalogAsks）。返回 true 表示要后台接着翻：
 *  之前已拉齐、这次要重新翻，或这一页就比总数少 */
function applyHead(page: TopicCatalogPage, ask: number): boolean {
  const cur: CatalogState = useCatalogStore.getState();
  catalogRound += 1;
  if (!page.ready) {
    // 服务端没有索引（老服务端、表没建）。之前拿到过的是临时降级（升级途中接到旧服务），记 error 留着可重试，不清现有的行和游标
    useCatalogStore.setState({ loading: false, loadingMore: false, fetched: true, complete: false, error: cur.ready, fetchedAt: Date.now() });
    return false;
  }
  headsApplied += 1;
  noteRewrites(page.rows, ask);
  const round = catalogHead({ rows: cur.rows }, page, verifyingKeys());
  roundSeen = round.seen;
  roundTotal = round.total;
  roundKept = new Set<string>();
  const stuck: boolean = countShort(round);
  if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
  if (round.removed.length) dropCatalogTopicIndex(round.removed);
  forgetNumberHits(round.removed);
  // 只有第一页带总数：带 catalog_total 说明服务端认了 older，total 就是准确的更早数；不带是老服务端，total 是索引总数
  const knowsOlder: boolean = page.catalog_total !== undefined;
  useCatalogStore.setState({
    rows: round.rows,
    byKey: toByKey(round.rows),
    olderTotal: page.total === null ? cur.olderTotal : knowsOlder ? page.total : null,
    allTotal: page.total === null ? cur.allTotal : knowsOlder ? (page.catalog_total ?? null) : page.total,
    next: round.next,
    ready: true,
    fetched: true,
    complete: round.complete,
    warmupStatus: round.complete ? 'complete' : cur.warmupStatus === 'complete' ? 'idle' : cur.warmupStatus,
    loading: false,
    loadingMore: false,
    error: stuck,
    fetchedAt: Date.now(),
  });
  // 上次没核实成的行，这次首页刷新成了就再核一遍（核实自己发的首页不算，它在核实循环里接着查）
  if (!verifyRunning && verifyLater.size) {
    verifyLater.clear();
    void verifyDropped(true);
  }
  return !round.complete && (cur.complete || round.short);
}

/** 续页到了（catalogMore）。round 是发请求时的轮次：首页已经刷新过的话这一页是旧一轮的，丢掉；ask 同 applyHead */
function applyMore(page: TopicCatalogPage, round: number, ask: number): void {
  if (round !== catalogRound) return;
  const cur: CatalogState = useCatalogStore.getState();
  // 续页临时退回 ready: false（404/501 降级空页，升级途中接到旧服务）：游标、总数都留着，记 error 可重试，不误标拉齐
  if (!page.ready) {
    useCatalogStore.setState({ loadingMore: false, error: true });
    return;
  }
  const next = catalogMore({ rows: cur.rows, seen: roundSeen, total: roundTotal }, page, new Set<string>([...verifyingKeys(), ...roundKept]));
  if (!next) {
    useCatalogStore.setState({ loadingMore: false });
    return;
  }
  roundSeen = next.seen;
  noteRewrites(page.rows, ask);
  const stuck: boolean = countShort(next);
  if (page.rows.length > 0) mergeCatalogTopicIndex(page.rows);
  if (next.removed.length) dropCatalogTopicIndex(next.removed);
  forgetNumberHits(next.removed);
  useCatalogStore.setState({
    rows: next.rows,
    byKey: toByKey(next.rows),
    next: next.next,
    complete: next.complete,
    warmupStatus: next.complete ? 'complete' : cur.warmupStatus,
    loadingMore: false,
    error: stuck,
  });
}

/** 确保第一页已加载（看板、全部话题页、预热共用，去重并发）；之前拉齐了、这次首页要重新翻时后台接着重新拉齐 */
export async function ensureCatalogFirstPage(intent: Intent = 'prefetch', force = false): Promise<void> {
  const cur: CatalogState = useCatalogStore.getState();
  if (!force && cur.fetched && !cur.error) {
    if (Date.now() - cur.fetchedAt < HEAD_REFRESH_STALE_MS) return;
  }
  if (firstPageFlight) return firstPageFlight;
  const hadData: boolean = cur.fetched && cur.rows.length > 0;
  if (!hadData) useCatalogStore.setState({ loading: true, error: false });
  let reopened = false;
  firstPageFlight = (async () => {
    try {
      catalogAsks += 1;
      const ask: number = catalogAsks;
      const page: TopicCatalogPage = await fetchCatalog({ limit: CATALOG_PAGE_MOST, older: true, intent });
      reopened = applyHead(page, ask);
    } catch {
      useCatalogStore.setState({ loading: false, fetched: true, error: true });
    } finally {
      firstPageFlight = null;
    }
  })();
  const flight: Promise<void> = firstPageFlight;
  await flight;
  if (reopened) startCatalogWarmup();
}

/** 继续加载下一页更早话题（/topics 点击「载入更多」或滚底触发）；若首页曾失败则自动重试首页，并发调用优先合流在途请求；
 *  首页正在刷新时先等它，按新一轮的游标续 */
export async function loadMoreCatalog(limit: number = CATALOG_PAGE_DEFAULT, intent: Intent = 'user'): Promise<void> {
  if (firstPageFlight) await firstPageFlight;
  const cur: CatalogState = useCatalogStore.getState();
  if (!cur.fetched || (!cur.next && cur.error)) {
    await ensureCatalogFirstPage(intent, true);
    return;
  }
  if (moreFlight && moreRound === catalogRound) return moreFlight;
  if (cur.complete || !cur.next) return;
  const cursor: string = cur.next;
  const round: number = catalogRound;
  useCatalogStore.setState({ loadingMore: true, error: false });
  catalogAsks += 1;
  const ask: number = catalogAsks;
  const flight: Promise<void> = (async () => {
    try {
      const page: TopicCatalogPage = await fetchCatalog({ limit, before: cursor, older: true, intent });
      applyMore(page, round, ask);
    } catch {
      if (round === catalogRound) useCatalogStore.setState({ loadingMore: false, error: true });
    } finally {
      if (moreFlight === flight) moreFlight = null;
    }
  })();
  moreFlight = flight;
  moreRound = round;
  return flight;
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
        // 没有游标又没拉齐（还没拉过首页、首页没拉成、上一轮翻完回过的行比总数少）就从首页重来，否则接着翻
        if (!before.fetched || !before.next) {
          await ensureCatalogFirstPage('prefetch', true);
        } else {
          await loadMoreCatalog(CATALOG_PAGE_MOST, 'prefetch');
        }

        const after: CatalogState = useCatalogStore.getState();
        if (after.complete) {
          useCatalogStore.setState({ warmupStatus: 'complete' });
          return;
        }
        if (shortRounds > SHORT_ROUNDS_MOST) {
          useCatalogStore.setState({ warmupStatus: 'abandoned' });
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
  /** 更早数能不能拿来算还剩几个没翻：这一轮有成员挪进挪出、分页还没回过它们时，首页的总数算没算它们说不准，页面先不给精确的剩余数 */
  countSure: boolean;
  ready: boolean;
  /** 首屏是在拉、拿到了、服务端没有索引、没拉成、刷新失败先显示上次的，还是翻完了比总数少：页面据此区分“这个专项还没有话题”和“没载入成功” */
  status: ProjectCatalogStatus;
  loading: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  /** 续页没拉成（游标和总数都留着）：页面在“载入更多”的位置给重试 */
  moreFailed: boolean;
  loadMore: () => void;
  /** 续页没拉成就重拉那一页，否则重拉首页 */
  retry: () => void;
}

/**
 * 这一轮更早数按补行、核实改过的一个键。member 是现在归不归这个专项；counted 是这一轮首页的总数算没算它：这一轮分页在它改之前回过它
 * 就是算了，没回过时按第一次改它那一刻缓存里有没有它猜；seq 是最近一次改它时的 verifySeq。
 * 更早数 = 首页总数 + Σ(member − counted)，同一个键只按最新的结论算一次，不重复加减。
 * 归这个专项、counted 为假的是补进来的成员：首页早于补入时没算它，晚于补入（快照滞后）时算过，之后在分页里出现也分不出是哪种，
 * 这一轮翻完或换了新首页之前都当说不准（projectCountSure 为假），翻完对齐时也不拿它凑总数
 */
interface CountMove {
  member: boolean;
  counted: boolean;
  seq: number;
}

const moveShift = (m: CountMove): number => Number(m.member) - Number(m.counted);
/** 补进来的成员：首页的总数算没算它说不准 */
const moveUnsure = (m: CountMove): boolean => m.member && !m.counted;

export interface ProjectCacheEntry {
  rows: TopicCatalogRow[];
  olderTotal: number | null;
  next: string | null;
  ready: boolean;
  /** 首页拿到的时刻：过了 HEAD_REFRESH_STALE_MS 再进这个专项就刷新首页 */
  at: number;
  /** 这一轮翻页服务端实际回过的键和首页说的总数（catalogHead / catalogMore），翻完按它们对齐、判断缺没缺行；seen 为 null 是这一轮翻完了 */
  seen: ReadonlySet<string> | null;
  total: number | null;
  /** 这一轮是哪次首页起的（fetchProjectHead 发请求时的号）：续页回来时轮次或游标对不上就丢掉，旧首页迟到也不盖新的 */
  round: number;
  /** 这一轮翻完了但回过的行比总数少，可能没列全 */
  short: boolean;
  /** 这一轮补行、核实改过归属的键。归这个专项的那些翻完对齐时留着，但不算进 seen：核实补进来的行顶不了分页漏掉的行 */
  moves: ReadonlyMap<string, CountMove>;
}

const projectCatalogCache = new Map<string, ProjectCacheEntry>();
/** 专项首页发过几次（各专项共用一个递增号，每个专项的缓存记着自己那一轮的号） */
let projectHeadSeq = 0;
/** 每个专项在途的首页（projectHeadOnce）：桌面连着切回、点重试都等这一个，不另发也不中止 */
const projectHeadFlights = new Map<string, Promise<ProjectHeadResult>>();

/** 专项缓存里拿掉的行：全局索引已拉齐、里面也没有它（真删了，不是挪去别的专项）才从 T 号小表拿掉 */
function dropProjectRows(removed: readonly TopicCatalogRow[]): void {
  if (!removed.length) return;
  forgetNumberHits(removed);
  const g: CatalogState = useCatalogStore.getState();
  if (!g.complete) return;
  const gone: TopicCatalogRow[] = removed.filter((r: TopicCatalogRow) => !g.byKey.has(r.key));
  if (gone.length) dropCatalogTopicIndex(gone);
}

const entryStatus = (e: ProjectCacheEntry): ProjectCatalogStatus => (e.short ? 'partial' : 'ready');

/** 更早数准不准：这一轮还没翻完时，有补进来的成员（moveUnsure），或有改过数的键分页还没回过（首页的总数算没算它说不准）就不准 */
export function projectCountSure(e: ProjectCacheEntry): boolean {
  const seen: ReadonlySet<string> | null = e.seen;
  return seen === null || [...e.moves].every(([k, m]: [string, CountMove]) => seen.has(k) && !moveUnsure(m));
}

/** 一次专项首页的结果：status 给页面分状态；entry 是要显示的缓存（没拉成时是上次的，第一次就没拉成是 null） */
export interface ProjectHeadResult {
  status: ProjectCatalogStatus;
  entry: ProjectCacheEntry | null;
}

/**
 * 专项请求发出（verifySeq 为 since）之后才落定的核实结论，按这个专项分成两份：ours 是核实归这个专项的服务端行，
 * out 是归了别的专项或服务端确认没有的键。旧页写回缓存前照它改：ours 留着（换成核实的行），out 拿掉
 */
function settledSince(project: string, since: number): { ours: TopicCatalogRow[]; out: Set<string>; keys: Set<string> } {
  const ours: TopicCatalogRow[] = [];
  const out = new Set<string>();
  for (const [k, f] of settledFacts) {
    if (f.seq <= since) continue;
    if (f.row && f.row.project_key === project) ours.push(f.row);
    else out.add(k);
  }
  return { ours, out, keys: new Set<string>([...out, ...ours.map((r: TopicCatalogRow) => r.key)]) };
}

/** 一个专项请求回来、写完缓存：在途的都回来了就清掉落定结论，不越攒越多 */
function leaveProjectFlight(): void {
  projectFlights -= 1;
  if (projectFlights === 0) settledFacts.clear();
}

/**
 * 拉一个专项的更早成员首页并写进缓存：按到达时的缓存和还在核实的行对齐（catalogHead；请求途中补进来的都算数），
 * 成员移出、清空在完整的首页上直接生效，多页的翻完再对齐。请求途中核实落定的结论（settledSince）比这一页新：核实归这个专项的
 * 不撤、换成核实的行，归了别处、确认没有的不写回，起这一轮的记账（moves），更早数跟着加减。后发的首页已经先写了缓存时，这次迟到的不再写。
 * 首页回 ready: false（老服务端、表没建、404/501 降级）或请求失败：有上次的就照旧显示、报 stale，第一次就这样报 unavailable、failed
 */
export async function fetchProjectHead(project: string): Promise<ProjectHeadResult> {
  projectHeadSeq += 1;
  const seq: number = projectHeadSeq;
  const since: number = verifySeq;
  projectFlights += 1;
  try {
    let page: TopicCatalogPage | null;
    try {
      page = await fetchCatalog({ project, limit: CATALOG_PAGE_MOST, older: true, intent: 'user' });
    } catch {
      // 503、断网：下面按有没有缓存报 stale 或 failed，页面给重试
      page = null;
    }
    const cur: ProjectCacheEntry | undefined = projectCatalogCache.get(project);
    if (cur && cur.round > seq) return { status: entryStatus(cur), entry: cur };
    if (!page) return { status: cur ? 'stale' : 'failed', entry: cur ?? null };
    if (!page.ready) return { status: cur ? 'stale' : 'unavailable', entry: cur ?? null };
    const late = settledSince(project, since);
    const inPage = new Set<string>(page.rows.map((r: TopicCatalogRow) => r.key));
    // 这一页没算上核实进来的、算上了核实挪走的：起这一轮的记账，更早数照它改
    const moves = new Map<string, CountMove>();
    for (const r of late.ours) moves.set(r.key, { member: true, counted: inPage.has(r.key), seq: verifySeq });
    for (const k of late.out) moves.set(k, { member: false, counted: inPage.has(k), seq: verifySeq });
    let shift = 0;
    for (const m of moves.values()) shift += moveShift(m);
    const keep = new Set<string>([...verifyingKeys(), ...late.ours.map((r: TopicCatalogRow) => r.key)]);
    const round = catalogHead({ rows: cur?.rows ?? [] }, page, keep);
    const fresh: TopicCatalogRow[] = page.rows.filter((r: TopicCatalogRow) => !late.keys.has(r.key));
    if (fresh.length > 0) mergeCatalogTopicIndex(fresh);
    dropProjectRows(round.removed);
    const entry: ProjectCacheEntry = {
      rows: mergeCatalogRows(round.rows.filter((r: TopicCatalogRow) => !late.keys.has(r.key)), late.ours),
      olderTotal: page.catalog_total !== undefined && page.total !== null ? Math.max(0, page.total + shift) : null,
      next: round.next,
      ready: true,
      at: Date.now(),
      seen: round.seen,
      total: round.total,
      round: seq,
      short: round.short,
      moves,
    };
    projectCatalogCache.set(project, entry);
    return { status: entryStatus(entry), entry };
  } finally {
    leaveProjectFlight();
  }
}

/** 拉一个专项的首页；这个专项已经有首页在途就等它（页面露出来、点重试都走这里，不连发，也不中止在途的） */
export function projectHeadOnce(project: string): Promise<ProjectHeadResult> {
  const flying: Promise<ProjectHeadResult> | undefined = projectHeadFlights.get(project);
  if (flying) return flying;
  const flight: Promise<ProjectHeadResult> = fetchProjectHead(project).finally(() => {
    projectHeadFlights.delete(project);
  });
  projectHeadFlights.set(project, flight);
  return flight;
}

/**
 * 续拉一个专项的下一页并写进缓存（catalogMore，翻完按这一轮对齐；请求途中核实落定的结论同首页一样盖上去）。回来时这个专项
 * 已经换了一轮（首页刷新过）或游标往后走了（别的续页先到了），这一页就是旧的：不写缓存，failed 为假，照当前缓存显示。
 * 续页临时不可用（升级途中接到旧服务回 404/501 降级空页）或请求失败：游标、总数、已拿到的成员都留着，failed 为真，页面给重试。
 * 更早数跟着改正：这一页发出以后才核实挪走的键出现在这一页里，说明它挪走之前就在这个专项、首页的总数算过它，按记账补扣这一笔。
 * 补进来的成员出现在页里不改记账：请求发得早也可能读到补入以后的数据，看不出首页算没算它。
 * 它在这一轮的分页里回过、翻完又要拿掉旧行时，回过的键可能是靠它才凑够首页的总数：旧行都留着、按可能没列全报，等新首页再对齐
 */
export async function fetchProjectMore(project: string, cursor: string, signal?: AbortSignal): Promise<{ entry: ProjectCacheEntry | null; failed: boolean }> {
  const round: number = projectCatalogCache.get(project)?.round ?? -1;
  const since: number = verifySeq;
  projectFlights += 1;
  try {
    let page: TopicCatalogPage | null;
    try {
      page = await fetchCatalog({ project, limit: CATALOG_PAGE_DEFAULT, before: cursor, older: true, intent: 'user', signal });
    } catch {
      page = null;
    }
    const cur: ProjectCacheEntry | undefined = projectCatalogCache.get(project);
    if (!cur || cur.round !== round || cur.next !== cursor) return { entry: cur ?? null, failed: false };
    if (!page || !page.ready) return { entry: cur, failed: true };
    const late = settledSince(project, since);
    const claimed: string[] = [...cur.moves].filter(([, m]: [string, CountMove]) => m.member).map(([k]: [string, CountMove]) => k);
    const settled = catalogMore({ rows: cur.rows, seen: cur.seen, total: cur.total }, page, new Set<string>([...verifyingKeys(), ...claimed]));
    if (!settled) return { entry: cur, failed: false };
    const inRound = new Set<string>([...(cur.seen ?? []), ...page.rows.map((r: TopicCatalogRow) => r.key)]);
    const doubt: boolean = settled.removed.length > 0 && [...cur.moves].some(([k, m]: [string, CountMove]) => moveUnsure(m) && inRound.has(k));
    const more = doubt ? { ...settled, rows: mergeCatalogRows(settled.rows, settled.removed), short: true, removed: [] } : settled;
    const moves = new Map<string, CountMove>(cur.moves);
    let shift = 0;
    for (const r of page.rows) {
      const was: CountMove | undefined = moves.get(r.key);
      // 只补扣挪走的：这一页发出之前就挪走的键，这一页是挪走以后的样子，看不出首页算没算它；缓存里本来没有、请求途中核实挪走的键补记一笔
      if (was ? was.member || was.counted || was.seq <= since : !late.out.has(r.key)) continue;
      const fixed: CountMove = { member: false, counted: true, seq: was?.seq ?? verifySeq };
      shift += moveShift(fixed) - (was ? moveShift(was) : 0);
      moves.set(r.key, fixed);
    }
    const fresh: TopicCatalogRow[] = page.rows.filter((r: TopicCatalogRow) => !late.keys.has(r.key));
    if (fresh.length > 0) mergeCatalogTopicIndex(fresh);
    dropProjectRows(more.removed);
    const entry: ProjectCacheEntry = {
      ...cur,
      rows: mergeCatalogRows(more.rows.filter((r: TopicCatalogRow) => !late.keys.has(r.key)), late.ours),
      olderTotal: cur.olderTotal === null ? null : Math.max(0, cur.olderTotal + shift),
      next: more.next,
      seen: more.seen,
      short: more.short,
      moves,
    };
    projectCatalogCache.set(project, entry);
    return { entry, failed: false };
  } finally {
    leaveProjectFlight();
  }
}

/**
 * 单个专项的更早成员（GET /api/catalog?project=...&older=1），首次拿 200 条并支持继续翻页，切换专项时自动中止旧续载防串行。
 * 取数和对齐在 fetchProjectHead / fetchProjectMore，这里只管页面状态：首屏失败、服务端没有索引、刷新失败和确实为空分开报。
 * 首页都经 projectHeadOnce，同一专项在途的只等不另发；新一轮的首页成了才停还在途的旧续页（迟到的也会按轮次丢掉），
 * 首页没刷新成时旧一轮照旧，在途的续页回来照常写。续页没拉成时游标和总数都留着，可以重试，不把没翻到的成员吞掉。
 * visible 是这一页现在露没露出来：桌面切走的专项页挂在保活池里，切回来不重挂，露出来时再看一次首页过没过期；藏起来、露出来都不中止请求
 */
export function useProjectCatalog(projectKey: string | null | undefined, enabled = true, visible = true): ProjectCatalogResult {
  const key: string = projectKey ?? '';
  const activeKeyRef = useRef<string>(key);
  activeKeyRef.current = key;
  const moreCtrlRef = useRef<AbortController | null>(null);
  /** 这个钩子在等哪个专项的首页：等着时露出来、点重试都不再发；换了专项或卸载就清掉，回来的结果不认 */
  const waitingRef = useRef<string | null>(null);
  const cached: ProjectCacheEntry | undefined = key ? projectCatalogCache.get(key) : undefined;
  const [rows, setRows] = useState<TopicCatalogRow[]>(() => cached?.rows ?? []);
  const [olderTotal, setOlderTotal] = useState<number | null>(() => cached?.olderTotal ?? null);
  const [countSure, setCountSure] = useState<boolean>(() => (cached ? projectCountSure(cached) : true));
  const [next, setNext] = useState<string | null>(() => cached?.next ?? null);
  const [ready, setReady] = useState<boolean>(() => cached?.ready ?? false);
  const [status, setStatus] = useState<ProjectCatalogStatus>(() => (cached ? entryStatus(cached) : 'loading'));
  const [loading, setLoading] = useState<boolean>(false);
  const [loadingMore, setLoadingMore] = useState<boolean>(false);
  const [moreFailed, setMoreFailed] = useState<boolean>(false);
  const shownRef = useRef<boolean>(visible);

  const show = useCallback((e: ProjectCacheEntry | null): void => {
    setRows(e ? e.rows : []);
    setOlderTotal(e ? e.olderTotal : null);
    setCountSure(e ? projectCountSure(e) : true);
    setNext(e ? e.next : null);
    setReady(e ? e.ready : false);
  }, []);

  const stopMore = useCallback((): void => {
    moreCtrlRef.current?.abort();
    moreCtrlRef.current = null;
    setLoadingMore(false);
    setMoreFailed(false);
  }, []);

  const refresh = useCallback((reqKey: string): void => {
    if (waitingRef.current === reqKey) return;
    waitingRef.current = reqKey;
    const hit: ProjectCacheEntry | undefined = projectCatalogCache.get(reqKey);
    setStatus(hit ? entryStatus(hit) : 'loading');
    setLoading(!hit);
    void projectHeadOnce(reqKey).then((res: ProjectHeadResult) => {
      if (waitingRef.current !== reqKey) return;
      waitingRef.current = null;
      setLoading(false);
      // 新一轮成了，旧游标上的续页不再等；没刷新成（stale、failed、unavailable）旧一轮照旧，在途的续页回来照常写
      if (res.status === 'ready' || res.status === 'partial') stopMore();
      show(res.entry);
      setStatus(res.status);
    });
  }, [show, stopMore]);

  // 挂上、换专项：先列缓存，没有或过期了拉首页。换走、卸载才停在途的续页，在等的首页回来不认
  useEffect(() => {
    stopMore();
    if (!key || !enabled) return undefined;
    const hit: ProjectCacheEntry | undefined = projectCatalogCache.get(key);
    show(hit ?? null);
    setStatus(hit ? entryStatus(hit) : 'loading');
    setLoading(false);
    if (!hit || Date.now() - hit.at >= HEAD_REFRESH_STALE_MS) refresh(key);
    return () => {
      waitingRef.current = null;
      moreCtrlRef.current?.abort();
      moreCtrlRef.current = null;
    };
  }, [key, enabled, show, stopMore, refresh]);

  // 从藏着切回露出来：首页过期了就拉新首页，旧行先列着；没过期不发请求，在等的首页不另发，在途的续页、输入都不动
  useEffect(() => {
    const back: boolean = visible && !shownRef.current;
    shownRef.current = visible;
    if (!back || !key || !enabled) return;
    const hit: ProjectCacheEntry | undefined = projectCatalogCache.get(key);
    if (hit && Date.now() - hit.at < HEAD_REFRESH_STALE_MS) return;
    refresh(key);
  }, [visible, key, enabled, refresh]);

  const loadMore = useCallback((): void => {
    if (!key || !next || loadingMore) return;
    const reqKey: string = key;
    moreCtrlRef.current?.abort();
    const ctrl = new AbortController();
    moreCtrlRef.current = ctrl;
    setLoadingMore(true);
    setMoreFailed(false);
    void fetchProjectMore(reqKey, next, ctrl.signal).then((res: { entry: ProjectCacheEntry | null; failed: boolean }) => {
      if (ctrl.signal.aborted || activeKeyRef.current !== reqKey) return;
      if (moreCtrlRef.current === ctrl) moreCtrlRef.current = null;
      setLoadingMore(false);
      setMoreFailed(res.failed);
      if (!res.entry) return;
      setRows(res.entry.rows);
      setOlderTotal(res.entry.olderTotal);
      setCountSure(projectCountSure(res.entry));
      setNext(res.entry.next);
      // 首页没刷新成（stale）只由下一次首页的结果改：旧一轮的续页照常写行、挪游标，但不清刷新失败的提示和重试
      const entry: ProjectCacheEntry = res.entry;
      if (!res.failed) setStatus((s: ProjectCatalogStatus) => (s === 'stale' ? s : entryStatus(entry)));
    });
  }, [key, next, loadingMore]);

  // 话题掉出近期时改的是缓存（adoptDroppedTopics、verifyDropped），开着的专项页跟着重读：计数不先少一个再回来
  const droppedSeq: number = useCatalogStore((s: CatalogState) => s.droppedSeq);
  useEffect(() => {
    const entry: ProjectCacheEntry | undefined = key && droppedSeq > 0 ? projectCatalogCache.get(key) : undefined;
    if (!entry) return;
    setRows(entry.rows);
    setOlderTotal(entry.olderTotal);
    setCountSure(projectCountSure(entry));
  }, [key, droppedSeq]);

  const retry = useCallback((): void => {
    if (moreFailed) {
      loadMore();
      return;
    }
    if (key && enabled) refresh(key);
  }, [moreFailed, loadMore, key, enabled, refresh]);

  return {
    rows,
    olderTotal,
    countSure,
    ready,
    status,
    loading,
    loadingMore,
    hasMore: Boolean(next),
    moreFailed,
    loadMore,
    retry,
  };
}

/* 话题掉出近期快照（Covey 整理时删掉 30 天没动的、取回过的到期、老话题取消置顶）的那一刻，它已经是更早话题，但全局索引只拉
 * older=1、页面加载时它还在近期，索引里没有它：外壳会把它开着的签当成已删关掉，话题页页头丢号和标题，正文 T 号断链，/topics
 * 更早段少一条。所以先拿它上一份快照里的信息补成一行，再找服务端核实。 */

/**
 * 已缓存的专项更早成员跟着改：add 并进它所在的专项（原来没有的才算）；gone 从缓存了它的专项拿掉；claim 是核实过的服务端行：
 * 归属没变的原地换上，归属变了的从原专项拿掉、并进已缓存的新专项。改到的键记进那个专项这一轮的记账（CountMove），更早数照记账加减：
 * 第一次改它时缓存里有它就当首页的总数算过它，之后同一个键只按最新的归属算，挪进挪出几次都不重复加减
 */
function patchProjectCaches(change: { add?: readonly TopicCatalogRow[]; gone?: ReadonlySet<string>; claim?: readonly TopicCatalogRow[] }): void {
  for (const [pk, entry] of projectCatalogCache) {
    const had = new Set<string>(entry.rows.map((r: TopicCatalogRow) => r.key));
    // 这次改到这个专项的键：归它的是那一行，不归它了是 null；没缓存过、也没记过账的键跟这个专项无关
    const to = new Map<string, TopicCatalogRow | null>();
    for (const r of change.add ?? []) if (r.project_key === pk && !had.has(r.key)) to.set(r.key, r);
    for (const k of change.gone ?? []) if (had.has(k) || entry.moves.has(k)) to.set(k, null);
    for (const r of change.claim ?? []) {
      if (r.project_key === pk) to.set(r.key, r);
      else if (had.has(r.key) || entry.moves.has(r.key)) to.set(r.key, null);
    }
    if (!to.size) continue;
    const moves = new Map<string, CountMove>(entry.moves);
    let shift = 0;
    for (const [k, r] of to) {
      const was: CountMove | undefined = moves.get(k);
      const m: CountMove = { member: r !== null, counted: was ? was.counted : had.has(k), seq: verifySeq };
      shift += moveShift(m) - (was ? moveShift(was) : 0);
      moves.set(k, m);
    }
    const out = new Set<string>([...to].filter(([, r]: [string, TopicCatalogRow | null]) => r === null).map(([k]: [string, TopicCatalogRow | null]) => k));
    const into: TopicCatalogRow[] = [...to.values()].filter((r: TopicCatalogRow | null): r is TopicCatalogRow => r !== null);
    projectCatalogCache.set(pk, {
      ...entry,
      rows: mergeCatalogRows(entry.rows.filter((r: TopicCatalogRow) => !out.has(r.key)), into),
      olderTotal: entry.olderTotal === null ? null : Math.max(0, entry.olderTotal + shift),
      moves,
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
  for (const r of rows) {
    unverified.set(r.key, r);
    verifyFrom.set(r.key, catalogAsks);
    verifyRewrites.delete(r.key);
    verifyLater.delete(r.key);
  }
  mergeCatalogTopicIndex(rows);
  const merged: TopicCatalogRow[] = mergeCatalogRows(cur.rows, rows);
  verifySeq += 1;
  patchProjectCaches({ add: rows });
  useCatalogStore.setState({ rows: merged, byKey: toByKey(merged), olderTotal: cur.olderTotal + rows.length, droppedSeq: cur.droppedSeq + 1 });
  void verifyDropped();
}

/** 一条补进来的行核实完：found 是服务端的行（换上它、这一轮翻完对齐时留着，归属变了跟着挪专项），null 是服务端确认没有（拿掉） */
function settleVerified(row: TopicCatalogRow, found: TopicCatalogRow | null): void {
  unverified.delete(row.key);
  verifyFrom.delete(row.key);
  verifyRewrites.delete(row.key);
  verifyLater.delete(row.key);
  verifySeq += 1;
  if (projectFlights > 0) settledFacts.set(row.key, { seq: verifySeq, row: found });
  const st: CatalogState = useCatalogStore.getState();
  forgetNumberHits([row]);
  if (found) {
    if (roundSeen) roundKept.add(found.key);
    mergeCatalogTopicIndex([found]);
    patchProjectCaches({ claim: [found] });
    const rows: TopicCatalogRow[] = mergeCatalogRows(st.rows, [found]);
    useCatalogStore.setState({ rows, byKey: toByKey(rows), droppedSeq: st.droppedSeq + 1 });
    return;
  }
  dropCatalogTopicIndex([row]);
  patchProjectCaches({ gone: new Set<string>([row.key]) });
  const rows: TopicCatalogRow[] = st.rows.filter((r: TopicCatalogRow) => r.key !== row.key);
  useCatalogStore.setState({ rows, byKey: toByKey(rows), droppedSeq: st.droppedSeq + 1 });
}

/**
 * 核实补进来的行：先等在途的第一页（掉出去之前发的，不算数），再强制重拉一次，拿到服务端新的更早数，多数掉出去的话题也就在
 * 这一页里换成了服务端的行；不在这一页的按号单查，查到就换成服务端的行，服务端确认没有（真删了，或又回到近期）才从索引、
 * T 号表和专项缓存里拿掉，外壳下一次清理就会关掉真删了的话题的签。每一行有结论前都留在 unverified 里，期间的首页、末页对齐
 * 都不拿掉它；首页没刷新成、单查失败、服务端回降级空页或说不准的，记进 verifyLater 等下一次首页刷新再核（applyHead 里叫回来，
 * headFresh 为真时不再自己拉首页），不在同一圈里反复查。目录页只认补行（或改记成待再核）以后才发出的（verifyFrom）：更早发出的
 * 旧页晚到写进来的不算核实过，强刷之后照样按号确认。单查途中这样的目录首页、续页已经写进了这一行的服务端版本时，不按单查的
 * 答复删它或改归属，两边对不上也是等下一次首页刷新再核。没号的没法单查，交给之后的首页对齐
 */
async function verifyDropped(headFresh = false): Promise<void> {
  if (verifyRunning) return;
  verifyRunning = true;
  try {
    for (let fresh: boolean = headFresh; ; fresh = false) {
      if (![...unverified.keys()].some((k: string) => !verifyLater.has(k))) return;
      if (!fresh) {
        // 补行之前就发出的首页回来了也不算刷新成：等它落地以后才开始数
        if (firstPageFlight) await firstPageFlight;
        const applied: number = headsApplied;
        await ensureCatalogFirstPage('prefetch', true);
        if (headsApplied === applied) {
          for (const k of unverified.keys()) verifyLater.add(k);
          return;
        }
      }
      const batch: TopicCatalogRow[] = [...unverified.values()].filter((r: TopicCatalogRow) => !verifyLater.has(r.key));
      for (const row of batch) {
        // 核实途中又补了一次（换成了新的一行）的跳过，下一圈核新的
        if (unverified.get(row.key) !== row) continue;
        // 补进来（或改记成待再核）以后才发出的目录页已经写过它：照目录的行落定。更早发出的旧页回来得再晚也不算，照样按号单查
        const now: TopicCatalogRow | undefined = useCatalogStore.getState().byKey.get(row.key);
        if (now && verifyRewrites.has(row.key)) {
          settleVerified(row, now);
          continue;
        }
        if (row.number === null) {
          unverified.delete(row.key);
          verifyFrom.delete(row.key);
          continue;
        }
        const page: TopicCatalogPage | null = await fetchCatalog({ number: row.number, older: true, limit: CATALOG_PAGE_DEFAULT, intent: 'prefetch' })
          // 单查失败（503、断网）：这一行留着，下面记进 verifyLater 等下次刷新
          .catch(() => null);
        if (unverified.get(row.key) !== row) continue;
        const found: TopicCatalogRow | undefined = page?.ready ? page.rows.find((r: TopicCatalogRow) => r.key === row.key) : undefined;
        // 单查途中目录首页、续页已经把这一行换成了服务端的行：单查和那一页谁新说不准，不按单查删它、改它的归属。
        // 两边说的专项一样就照目录的行落定，对不上（单查说没有、或说在别的专项）就先列着目录的行，等下一次首页刷新再核
        const latest: TopicCatalogRow | undefined = useCatalogStore.getState().byKey.get(row.key);
        if (latest && verifyRewrites.has(row.key)) {
          if (found && found.project_key === latest.project_key) {
            settleVerified(row, latest);
          } else {
            unverified.set(row.key, latest);
            verifyFrom.set(row.key, catalogAsks);
            verifyRewrites.delete(row.key);
            verifyLater.add(row.key);
          }
          continue;
        }
        // 只有服务端按号查了、确实回了全部（ready 且没有下一页）还没有它，才算确认没有；老服务端不认 number 回的普通第一页说不准
        if (found) settleVerified(row, found);
        else if (page?.ready && page.next === null) settleVerified(row, null);
        else verifyLater.add(row.key);
      }
    }
  } finally {
    verifyRunning = false;
  }
}

interface NumberHit {
  rows: readonly TopicCatalogRow[];
  /** 服务端确实按号查了（回包没有下一页）：没查到就是这个范围里没有这个号；老服务端不认 number、回普通第一页时为 false */
  sure: boolean;
  at: number;
}

/** 按号直查的结果：rows 是号对上的行（带专项时只留这个专项的）；settled 为真表示查完了、而且服务端的回答算数 */
export interface CatalogNumberLookup {
  rows: readonly TopicCatalogRow[];
  settled: boolean;
}

const NO_ROWS: readonly TopicCatalogRow[] = [];
const NOT_YET: CatalogNumberLookup = { rows: NO_ROWS, settled: false };
/** 按号直查过的结果，键是 `号|专项`；同一个号 HEAD_REFRESH_STALE_MS 内不重查 */
const numberHits = new Map<string, NumberHit>();

/**
 * 按号直查索引（GET /api/catalog?number=N，带 project 时只查这个专项的）：⌘K 和专项简报输纯数字或 T 号、近期快照和已拉的更早话题里
 * 都没有这个号时用，不等后台预热翻到它。n 为 null 不查；查到的行顺手并进 T 号小表。换号、换专项时旧请求中止，
 * 结果按 `号|专项` 认领，带专项时只留专项键对得上的行（老服务端不认 project 也不会串进别的专项）
 */
export function useCatalogNumber(n: number | null, project: string | null): CatalogNumberLookup {
  const cacheKey: string = n === null ? '' : `${n}|${project ?? ''}`;
  const [state, setState] = useState<{ key: string; lookup: CatalogNumberLookup }>(() => {
    const hit: NumberHit | undefined = numberHits.get(cacheKey);
    return { key: cacheKey, lookup: hit ? { rows: hit.rows, settled: hit.sure } : NOT_YET };
  });
  useEffect(() => {
    if (n === null) {
      setState({ key: cacheKey, lookup: NOT_YET });
      return undefined;
    }
    const hit: NumberHit | undefined = numberHits.get(cacheKey);
    setState({ key: cacheKey, lookup: hit ? { rows: hit.rows, settled: hit.sure } : NOT_YET });
    if (hit && Date.now() - hit.at < HEAD_REFRESH_STALE_MS) return undefined;
    const ctrl = new AbortController();
    fetchCatalog({ number: n, project, limit: CATALOG_PAGE_DEFAULT, intent: 'user', signal: ctrl.signal })
      .then((page: TopicCatalogPage) => {
        if (ctrl.signal.aborted) return;
        // 老服务端不认 number，回的是普通第一页：只留号对上的，而且有下一页时“没查到”不算数
        const found: TopicCatalogRow[] = page.rows.filter((r: TopicCatalogRow) => r.number === n && (project === null || r.project_key === project));
        if (found.length > 0) mergeCatalogTopicIndex(found);
        const sure: boolean = page.ready && page.next === null;
        numberHits.set(cacheKey, { rows: found, sure, at: Date.now() });
        setState({ key: cacheKey, lookup: { rows: found, settled: sure } });
      })
      // 没查成不记缓存，下次再输这个号重查；这次照旧用本地和服务端搜索的结果
      .catch(() => undefined);
    return () => ctrl.abort();
  }, [cacheKey, n, project]);
  // 刚换了号或专项、effect 还没跑的这一帧，不拿上一个号的结果
  return state.key === cacheKey ? state.lookup : NOT_YET;
}
