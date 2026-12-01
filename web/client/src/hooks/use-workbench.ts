import { keepPreviousData, replaceEqualDeep, useQueries, useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query';
import { useEffect, useMemo, useRef, useSyncExternalStore } from 'react';
import type {
  OutboxRequest,
  ReportResponse,
  SearchHit,
  SettingsResponse,
  TidyResponse,
  StatsResponse,
  UsageDetailResponse,
  UsageResponse,
  SnapshotResponse,
  SnapshotTopic,
  TurnView,
  TurnsResponse, MainMemoryResponse, UpgradeResponse, QuotaResponse, MemoryIndex, MemoryKeyResponse, SchedulesResponse, HomeFilesResponse } from '@shared/api.interface';
import {
  fetchMe, fetchReport, fetchRoom, fetchSearch, fetchSettings, fetchStats, fetchTidy, fetchMemory, fetchMemoryKey, fetchUpgrade, fetchQuota, fetchSchedules, fetchHomeFiles,
  fetchSnapshot, fetchTurns, fetchUsage, fetchUsageDetail, postOutbox, ROOM_FIRST, TURNS_FIRST, TURNS_PAGE, TURNS_PREFETCH,
  type Intent, type RoomWire, type TurnsWire,
} from '@client/src/api/workbench';
import { isSnapshotUnchanged, type SnapshotReply, type SnapshotWire } from '@shared/api.interface';
import { askedKeys, needsWarm, warmList, warmMax, warmSig, WARM_CONCURRENCY, WARM_STALE_MS } from '@client/src/cv/warmup';
import { bootEntry } from '@client/src/cv/snapCache';
import {
  calibFailed, calibGotFull, calibHidden, calibOffline, calibOk, calibOnline, calibStart, calibVisible, changedProjects, isSnapshot, mergeSnapshot, pagePollMs, planSnapshot, pollPage,
  type Calib, type PollPage,
} from '@client/src/cv/snapshotMerge';
import { hasOlder, mergeRoomInc, mergeRoomOlder, mergeTurnsInc, mergeTurnsOlder, olderRoomBefore, olderTurnsBefore } from '@client/src/cv/feedPage';
import { setSyncedAt } from '@client/src/lib/syncMeta';
import { syncTopicIndex } from '@client/src/lib/topicIndex';
import { createPrefetchQueue } from '@client/src/lib/prefetchQueue';
import { onIntent } from '@client/src/lib/navIntent';
import { whenIdle } from '@client/src/lib/idle';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { isCompactSnap, markCompactSnap, subscribeCompactSnap } from '@client/src/lib/compactSnap';
import { useIsDesktop } from './use-breakpoint';
import type { ProjectDetailResponse, SnapshotProject } from '@shared/api.interface';
import { fetchProject } from '@client/src/api/workbench';

/**
 * 所有列表来自同一份快照，每 1 秒取一次：带 ?since= 只取变过的话题（数据约定 v38，见 cv/snapshotMerge.ts），整份只在要校准时取
 * （第一次、增量断档、断线或离线满 10 分钟、在后台待满 10 分钟切回来，另有 30 分钟的长兜底：cv/snapshotMerge.ts planSnapshot）；
 * 标签页在后台时 react-query 的定时取数本来就停（refetchIntervalInBackground 默认关），切回前台马上取一次增量（watchPage）；
 * 静置（没有在跑的任务、30 秒没碰页面）放慢到 3 秒一次，取失败按次数退避（pollMs）。
 * 旧服务端不认 since，每次都是整份（和以前一样，只是更勤了，所以旧服务端上 1 秒一份整份：699 个话题约 1 MB，库里约 76 毫秒——
 * 要退回去把 POLL_MS 改回 2000）。
 * 话题的轮次在有任务在跑（有人在等它出结果）时也是 1 秒，其余 2 秒；大厅 2 秒。发过操作的话题另由 cv/sendOp.ts 的跟踪器勤取几秒。
 */
export const POLL_MS = 1000;
/** 话题、大厅在不忙时的轮询间隔 */
export const SLOW_POLL_MS = 2000;
const KEEP_MS = 30 * 60 * 1000;

export const SNAPSHOT_KEY = ['snapshot'] as const;
export const turnsKey = (key: string): readonly unknown[] => ['turns', key];

/** 当前登录的人（头像用）；取不到就是 null，页面画中性图标 */
export const useMe = () =>
  useQuery<{ name: string | null; id?: string }>({ queryKey: ['me'], queryFn: fetchMe, staleTime: Infinity, gcTime: Infinity, retry: 1 });

/** 快照校准的状态（上一次整份的时刻、待校准的理由、切到后台的时刻、失败次数，cv/snapshotMerge.ts）和上一份响应的游标、数据版本。
 * 游标、同步时刻不放进缓存的数据里：它们每次都变，放进去的话快照没变也会让所有用它的页面每秒重画一遍
 * （数据一样时 react-query 沿用旧对象，页面不动）。同步时刻另存在 lib/syncMeta.ts，只有同步点订阅 */
let calib: Calib = calibStart();
let snapCursor: string | null = null;
let dataRev: string | null = null;
/** K7：上一份带回来的话题 key 集合哈希、开着的问题的哈希（下次增量带上，没变时服务端不再回 keys、questions） */
let keysHash: string | null = null;
let questionsHash: string | null = null;
/** 快照是不是精简版（compact=1：专项的 memory、library 没下发，进专项页另取）：可订阅，见 lib/compactSnap.ts */
export const snapshotCompact = isCompactSnap;
export const useCompactSnap = (): boolean => useSyncExternalStore(subscribeCompactSnap, isCompactSnap, isCompactSnap);
/** 上一次从线上取到快照的时刻（一碰页面、离它 2 秒以上就补取） */
let lastSnapAt = 0;
/** 这次打开网页以后从线上取到过快照没有（预热等它） */
let snapFetched = false;
export const snapshotFetched = (): boolean => snapFetched;

/** 冷启动用的本地快照：同步时刻、编号表先用它的（入口读完本地快照、渲染之前调一次，见 client/src/index.tsx） */
export function seedBootMeta(): void {
  const boot = bootEntry();
  if (boot) {
    setSyncedAt(boot.snapshot.synced_at);
    syncTopicIndex(boot.snapshot.topics);
    // 本地缓存的就是精简快照：专项页挂上就取详情，不等首份线上快照（T1089 回归 A）
    if (boot.snapshot.compact === true) markCompactSnap();
  }
}

/** 取快照：能带 since 就取增量并进上一份，并不进去（缓存和响应对不上）就再取一份整份；要不要整份照 planSnapshot。
 * 取失败了记下来（calibFailed：按次数退避，连着失败满 10 分钟后的那次成功取整份）。数据没变（K1 的 unchanged）沿用上一份 */
export async function fetchSnapshotMerged(qc: QueryClient, intent: Intent = 'poll'): Promise<SnapshotResponse> {
  const plan = planSnapshot(snapCursor, !!qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY), calib, Date.now());
  calib = plan.next;
  const get = async (since: string | null): Promise<SnapshotReply> => {
    try {
      const r: SnapshotReply = await fetchSnapshot(since, { rev: dataRev, khash: keysHash, qhash: questionsHash, intent });
      if (since && isSnapshotUnchanged(r)) return r;
      if (!isSnapshot(r)) throw new Error('快照响应不完整');
      return r as SnapshotWire;
    } catch (e) {
      calib = calibFailed(calib, Date.now());
      throw e;
    }
  };
  const got: SnapshotReply = await get(plan.since);
  const prev: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
  const keep = (r: SnapshotWire): void => {
    if (r.data_rev) dataRev = r.data_rev;
    if (r.keys_hash) keysHash = r.keys_hash;
    if (r.questions_hash) questionsHash = r.questions_hash;
    if (r.compact === true) markCompactSnap();
    lastSnapAt = Date.now();
  };
  // K1：数据没变（rev 命中）只回 { unchanged, data_rev, synced_at }：上一份和它的游标照用
  if (isSnapshotUnchanged(got)) {
    dataRev = got.data_rev;
    lastSnapAt = Date.now();
    setSyncedAt(got.synced_at);
    calib = calibOk(calib);
    snapFetched = true;
    if (prev) return prev;
  }
  let res: SnapshotWire = isSnapshotUnchanged(got) ? (await get(null)) as SnapshotWire : got;
  snapCursor = res.cursor ?? null;
  dataRev = res.data_rev ?? null;
  keep(res);
  let full: boolean = !res.partial && !res.projects_partial;
  let out: SnapshotResponse | null = mergeSnapshot(prev, res);
  if (!out) {
    // 并不进去（增量断了档、K7 说集合没变却冒出新话题）：再取一份整份（不带哈希）
    keysHash = null;
    questionsHash = null;
    res = (await get(null)) as SnapshotWire;
    snapCursor = res.cursor ?? null;
    dataRev = res.data_rev ?? null;
    keep(res);
    out = mergeSnapshot(undefined, res) as SnapshotResponse;
    full = true;
  }
  if (full) calib = calibGotFull(calib, Date.now());
  calib = calibOk(calib);
  snapFetched = true;
  setSyncedAt(res.synced_at);
  // 专项有改动（增量里带回来了，或整份时 updated_at、记忆条数、文件份数变了）：开着的专项页重取一次详情（T1089 回归 B）。
  // 只失效 active 的：没开着专项页时一个请求也不发，静置流量不变
  if (isCompactSnap()) for (const k of changedProjects(prev, res)) void qc.invalidateQueries({ queryKey: projectKey(k), refetchType: 'active' }, no);
  const { cursor: _cursor, ...data } = out;
  syncTopicIndex(data.topics);
  return { ...data, synced_at: null };
}

/* 标签页前后台、网络恢复（T876）：切到后台记下时刻；切回前台马上取一次快照和开着的话题、大厅（在后台待满 10 分钟的这次快照取整份），
 * 离线满 10 分钟后网络恢复时下一次快照取整份。用快照的组件很多，监听只挂一份：第一个挂上、最后一个卸下时摘掉。
 * 另记最近一次碰页面（按下、按键、滚轮）的时刻：静置 30 秒、没有在跑的任务时快照放慢（pollMs） */
let watchers = 0;
let unwatch: (() => void) | null = null;
let touchedAt: number = Date.now();
/** 现在在哪类页（Shell 在路由变化时告诉这里，快照按它分级节拍） */
let page: PollPage = 'board';
export const setPollPath = (pathname: string): void => {
  page = pollPage(pathname);
};
/** 取数一律“上一次还没回来就跳过”，不取消在途的请求（同 cv/sendOp.ts） */
const no = { cancelRefetch: false } as const;
function watchPage(qc: QueryClient): () => void {
  watchers += 1;
  if (watchers === 1 && typeof document !== 'undefined') {
    const pull = (): void => {
      void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
      void qc.refetchQueries({ queryKey: ['turns'], type: 'active' }, no);
      void qc.refetchQueries({ queryKey: ROOM_KEY, type: 'active' }, no);
    };
    const onVisibility = (): void => {
      if (document.visibilityState === 'hidden') {
        calib = calibHidden(calib, Date.now());
        return;
      }
      calib = calibVisible(calib, Date.now());
      touchedAt = Date.now();
      pull();
    };
    const onOnline = (): void => {
      calib = calibOnline(calib, Date.now());
      void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
    };
    const onOffline = (): void => {
      calib = calibOffline(calib, Date.now());
    };
    const onTouch = (): void => {
      touchedAt = Date.now();
      // 放慢以后一碰页面、离上次取到超过 2 秒就马上补取一次（不等那一拍）
      if (touchedAt - lastSnapAt > 2000) void qc.refetchQueries({ queryKey: SNAPSHOT_KEY, type: 'active' }, no);
    };
    const opts: AddEventListenerOptions = { passive: true, capture: true };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    document.addEventListener('pointerdown', onTouch, opts);
    document.addEventListener('keydown', onTouch, opts);
    document.addEventListener('wheel', onTouch, opts);
    unwatch = (): void => {
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
      document.removeEventListener('pointerdown', onTouch, opts);
      document.removeEventListener('keydown', onTouch, opts);
      document.removeEventListener('wheel', onTouch, opts);
    };
  }
  return (): void => {
    watchers -= 1;
    if (watchers === 0) {
      unwatch?.();
      unwatch = null;
    }
  };
}

const anyRunning = (data: SnapshotResponse | undefined): boolean => (data?.topics ?? []).some((t: SnapshotTopic) => t.state === '在做' || t.tone === 'running');

/** 保活池里藏着的页（lib/keepAlive.tsx）：查询照常在别处用，这一页不收通知、不重画 */
const quietWhenHidden = (live: boolean): { notifyOnChangeProps?: [] } => (live ? {} : { notifyOnChangeProps: [] });

export const useSnapshot = () => {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  useEffect(() => watchPage(qc), [qc]);
  return useQuery<SnapshotResponse>({
    queryKey: SNAPSHOT_KEY,
    queryFn: () => fetchSnapshotMerged(qc),
    ...quietWhenHidden(live),
    refetchInterval: (q): number => pagePollMs(calib, page, Date.now() - touchedAt, anyRunning(q.state.data)),
    staleTime: 500,
    gcTime: KEEP_MS,
    // 首屏本地快照（T992，cv/snapCache.ts）：冷启动先用上一次存下的画出来；更新时刻是存下的那一刻，已经过了 staleTime，所以马上照常取整份
    initialData: (): SnapshotResponse | undefined => bootEntry()?.snapshot,
    initialDataUpdatedAt: (): number | undefined => bootEntry()?.at,
  });
};

/** 编号 → 话题（正文里 T12 链到它）。Markdown 不再用它（读 lib/topicIndex.ts 的小表），留给几处要整条话题的 */
export function useTopicByNumber(): Map<number, SnapshotTopic> {
  const { data } = useSnapshot();
  const topics: SnapshotTopic[] | undefined = data?.topics;
  return useMemo(() => {
    const m = new Map<number, SnapshotTopic>();
    for (const t of topics ?? []) if (t.number !== null && t.kind === 'topic') m.set(t.number, t);
    return m;
  }, [topics]);
}

/** 增量取数的起点：最大 seq；最近几轮里还有在跑/等回答的，从它前一轮开始，好让它的最终正文覆盖旧的 */
export function afterOf(prev: TurnsResponse | undefined): number | null {
  if (!prev || !prev.turns.length) return null;
  const turns: TurnView[] = prev.turns;
  const maxSeq: number = turns[turns.length - 1].seq;
  const live: TurnView | undefined = turns.slice(-5).find((t: TurnView) => t.status === 'running' || t.status === 'waiting');
  return live ? Math.min(maxSeq, live.seq - 1) : maxSeq;
}

/**
 * 话题轮次、大厅增量的游标：不放进缓存的数据里（T1081：以前在缓存里，每次都变，对话区每 1–2 秒整段重画），挂在“落进缓存的那份数据对象”上
 * （WeakMap）。取回来的结果被丢掉（cancelQueries 撤回）时缓存里还是旧对象、拿到的还是旧游标，这段变化下次照样取得到；
 * 结构共享沿用了旧对象时把新游标挪到它上面（keepCursor）。缓存被别处 setQueryData 换成新对象时没有游标：下次按 after 取（大厅取最近一段再并），不丢
 */
const cursors = new WeakMap<object, string | null>();
const cursorOf = (d: unknown): string | null => (d && typeof d === 'object' ? (cursors.get(d) ?? null) : null);
function withCursor<T extends object>(d: T, c: string | null): T {
  cursors.set(d, c);
  return d;
}
/** 结构共享（同 react-query 默认）之后，游标跟着真正进缓存的那个对象走 */
export function keepCursor(old: unknown, next: unknown): unknown {
  const r: unknown = replaceEqualDeep(old, next);
  if (r !== next && r && typeof r === 'object' && next && typeof next === 'object' && cursors.has(next)) cursors.set(r, cursors.get(next) ?? null);
  return r;
}

/** 取一个话题的轮次：有缓存就按 after（和 since 游标）取增量并进去；没有就只取最近 limit 轮（K2，旧服务端回 200 轮） */
export async function fetchMerged(
  qc: QueryClient, key: string, o: { limit?: number; intent?: Intent; signal?: AbortSignal } = {},
): Promise<TurnsWire> {
  const prev: TurnsWire | undefined = qc.getQueryData<TurnsWire>(turnsKey(key));
  const after: number | null = afterOf(prev);
  // since：排在在跑那一轮前面、后来才补全的行（你那一行的图后传上来）也要换新的；只按 after 取，它们要刷新页面才看得到（2026-11-28 T932）
  const res: TurnsWire = await fetchTurns(key, after, prev ? cursorOf(prev) : null, {
    intent: o.intent ?? (prev ? 'poll' : 'user'),
    ...(o.signal ? { signal: o.signal } : {}),
    ...(after === null ? { limit: o.limit ?? TURNS_FIRST } : {}),
  });
  // 合并进此刻缓存里的那份（取的途中往上翻并进来的更早一段不被盖掉）；游标挂在合出来的这份上
  return withCursor(mergeTurnsInc(qc.getQueryData<TurnsWire>(turnsKey(key)) ?? prev, res), res.cursor ?? null);
}

/** 一个话题的对话：合并进每话题自己的缓存；没有缓存时先拿快照里的头部当占位，不出骨架。enabled=false 不取（大厅不读管家的轮次） */
export function useTurns(key: string, enabled = true) {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  // 手机慢一拍（T1081 二期：在跑 2 秒、安静 5 秒），省主线程和流量；电脑照旧 1 秒、2 秒
  const phone: boolean = !useIsDesktop();
  return useQuery<TurnsWire>({
    queryKey: turnsKey(key),
    queryFn: () => fetchMerged(qc, key),
    structuralSharing: keepCursor,
    enabled: enabled && !!key && live,
    refetchInterval: (q): number => (q.state.data?.turns.some((t: TurnView) => t.status === 'running') ? (phone ? 2000 : POLL_MS) : (phone ? 5000 : SLOW_POLL_MS)),
    staleTime: 500,
    gcTime: KEEP_MS,
    placeholderData: (prev: TurnsWire | undefined): TurnsWire | undefined => {
      if (prev && prev.topic.key === key) return prev;
      const snap: SnapshotResponse | undefined = qc.getQueryData<SnapshotResponse>(SNAPSHOT_KEY);
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === key);
      if (!t) return undefined;
      return { topic: { ...t, workspace: '', project_title: null }, turns: [], question: null, outbox: [] };
    },
  });
}

/** 往上翻到顶：取更早的一段并进缓存（K2）。untilSeq：一直取到这一轮也在里面（跳到 ?seq= 那一轮）。返回取到了没有。
 *  同一个话题同时只取一份；旧服务端（没有 has_more）不取 */
const olderInFlight = new Map<string, Promise<boolean>>();
export function loadOlderTurns(qc: QueryClient, key: string, untilSeq?: number): Promise<boolean> {
  const busy: Promise<boolean> | undefined = olderInFlight.get(key);
  if (busy) return busy;
  const run = async (): Promise<boolean> => {
    let got = false;
    for (let i = 0; i < 12; i += 1) {
      const cur: TurnsWire | undefined = qc.getQueryData<TurnsWire>(turnsKey(key));
      const before: number | null = olderTurnsBefore(cur);
      if (!cur || before === null || !hasOlder(cur)) break;
      if (untilSeq !== undefined && before <= untilSeq) break;
      const res: TurnsWire = await fetchTurns(key, null, null, { limit: untilSeq !== undefined ? 200 : TURNS_PAGE, before, intent: 'user' });
      qc.setQueryData<TurnsWire>(turnsKey(key), (c: TurnsWire | undefined) => (c ? withCursor(mergeTurnsOlder(c, res), cursorOf(c)) : c));
      got = got || res.turns.length > 0;
      if (untilSeq === undefined) break;
    }
    return got;
  };
  const p: Promise<boolean> = run().catch(() => false).finally(() => olderInFlight.delete(key));
  olderInFlight.set(key, p);
  return p;
}

export const ROOM_KEY = ['room'] as const;
/**
 * 大厅（不给 project）或专项页负责人对话（T1144）的那一份：专项的单独一份缓存，有自己的游标、往上翻，服务端只回这个专项的部分。
 * 键以 ROOM_KEY 开头：按 ROOM_KEY 刷新、作废、停取（发件回执后取大厅、撤销记忆后改缓存）时连专项的几份一起
 */
export const roomKey = (project?: string | null): readonly unknown[] => (project ? [...ROOM_KEY, 'project', project] : ROOM_KEY);

/** 大厅的几路轮次：按 cursor 增量取，按 key 合并（同一轮的新内容覆盖旧的），发件取最新的。第一次只取最近 ROOM_FIRST 条（K3），往上翻再取。
 * project：专项页的负责人对话只取这个专项的（T1144；以前取大厅最近 40 条再在页面上筛，专项安静一阵就只剩一行） */
export function useRoomTurns(enabled = true, project: string | null = null) {
  const qc: QueryClient = useQueryClient();
  const live: boolean = usePaneActive();
  const key: readonly unknown[] = roomKey(project);
  // 同上：大厅最近的一段（游标没存，所以第一次取最近一段，和快照里的轮次按 key 合并）。本地快照只存大厅，专项的那份现取
  const boot = project ? {} : {
    initialData: (): RoomWire | undefined => bootEntry()?.room ?? undefined,
    initialDataUpdatedAt: (): number | undefined => bootEntry()?.roomAt || undefined,
  };
  return useQuery<RoomWire>({
    queryKey: key,
    queryFn: async (): Promise<RoomWire> => {
      const after: string | null = cursorOf(qc.getQueryData<RoomWire>(key));
      const res: RoomWire = await fetchRoom(after, after ? { intent: 'poll', project } : { limit: ROOM_FIRST, intent: 'user', project });
      return withCursor(mergeRoomInc(qc.getQueryData<RoomWire>(key), res), res.cursor ?? after);
    },
    structuralSharing: keepCursor,
    enabled: enabled && live,
    refetchInterval: SLOW_POLL_MS,
    staleTime: 1000,
    gcTime: KEEP_MS,
    ...boot,
  });
}

/** 大厅（或专项页的负责人对话，T1144）往上翻到顶：取更早的一段（K3）。旧服务端（没有 has_more）不取 */
const roomOlder = new Map<string, Promise<boolean>>();
export function loadOlderRoom(qc: QueryClient, project: string | null = null): Promise<boolean> {
  const id: string = project ?? '';
  const inFlight: Promise<boolean> | undefined = roomOlder.get(id);
  if (inFlight) return inFlight;
  const key: readonly unknown[] = roomKey(project);
  const run = async (): Promise<boolean> => {
    const cur: RoomWire | undefined = qc.getQueryData<RoomWire>(key);
    if (!cur || !hasOlder(cur)) return false;
    const before: number | null = olderRoomBefore(cur);
    if (before === null) {
      // 说还有更早的，却找不到起点（轮次都没有时刻）：当没有了，别留一个点不动的按钮
      qc.setQueryData<RoomWire>(key, (c: RoomWire | undefined) => (c ? withCursor({ ...c, has_more: false }, cursorOf(c)) : c));
      return false;
    }
    const res: RoomWire = await fetchRoom(null, { limit: ROOM_FIRST, before, intent: 'user', project });
    qc.setQueryData<RoomWire>(key, (c: RoomWire | undefined) => (c ? withCursor(mergeRoomOlder(c, res), cursorOf(c)) : c));
    return res.turns.length > 0;
  };
  const p: Promise<boolean> = run().catch(() => false).finally(() => roomOlder.delete(id));
  roomOlder.set(id, p);
  return p;
}

/* 预取（T1081）：全局一个队列，同时最多 2 个在路上，每个只取最近 25 轮、带 prefetch 意图（服务端忙时让路）；
 * 用户一点导航，排着的和在路上的都取消（只留他要去的那个话题）。 */
const prefetchQueue = createPrefetchQueue(WARM_CONCURRENCY);
let prefetchQc: QueryClient | null = null;
/** 路径打开的是哪个话题（话题页、专项里点开的话题）；不是话题页是 undefined */
export function topicOfPath(path: string): string | undefined {
  const m: RegExpExecArray | null = /^\/(?:projects\/[^/]+\/t|topics)\/([^/?#]+)/u.exec(path);
  if (!m) return undefined;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return m[1];
  }
}
onIntent((to: string) => prefetchQueue.abort(topicOfPath(to)));

/** 预取一个话题最近的几轮：缓存里 5 秒内取过、或正在取，就不取 */
export function prefetchTurns(qc: QueryClient, key: string): void {
  if (!key) return;
  prefetchQc = qc;
  const st = qc.getQueryState(turnsKey(key));
  if (st?.fetchStatus === 'fetching' || (st?.data && Date.now() - st.dataUpdatedAt < 5000)) return;
  prefetchQueue.add({
    key,
    run: (signal: AbortSignal) => {
      // 被取消时交给 react-query 撤回这次取数（状态回到取之前，不留一个“出错”的话题）
      signal.addEventListener('abort', () => {
        // 这个话题正有页面在看（用户点进去了、复用了这次取数）就不撤
        const q = prefetchQc?.getQueryCache().find({ queryKey: turnsKey(key), exact: true });
        if (q && q.getObserversCount() === 0) void prefetchQc?.cancelQueries({ queryKey: turnsKey(key), exact: true });
      }, { once: true });
      return qc.prefetchQuery({
        queryKey: turnsKey(key),
        queryFn: ({ signal: s }) => fetchMerged(qc, key, { limit: TURNS_PREFETCH, intent: 'prefetch', signal: s }),
        structuralSharing: keepCursor,
        staleTime: 5000,
        gcTime: KEEP_MS,
      });
    },
  });
}

/** 悬停预取的意图延迟：鼠标停 120 毫秒才算想点（划过侧栏不发一串请求）；触屏不预取（滑动列表时手指一按就发 200 轮请求，T1073 实测） */
export const HOVER_INTENT_MS = 120;
let hoverTimer = 0;
const touchOnly = (): boolean => typeof window !== 'undefined' && !!window.matchMedia?.('(hover: none)').matches;
export function hoverPrefetch(qc: QueryClient, key: string): { onMouseEnter?: () => void; onMouseLeave?: () => void } {
  if (!key || touchOnly()) return {};
  return {
    onMouseEnter: (): void => {
      window.clearTimeout(hoverTimer);
      hoverTimer = window.setTimeout(() => prefetchTurns(qc, key), HOVER_INTENT_MS);
    },
    onMouseLeave: (): void => window.clearTimeout(hoverTimer),
  };
}

/**
 * 首屏快照从线上取到、浏览器空闲以后，把要紧的话题先取好最近几轮（等你、在做、没看过、最近的几个：电脑 6 个、手机 3 个），
 * 点进去时已在缓存里。delayMs：非话题页（记忆中心、设置）再晚一点开始，让出首屏
 */
export function useWarmup(delayMs = 0): void {
  const qc: QueryClient = useQueryClient();
  const { data } = useSnapshot();
  const phone: boolean = !useIsDesktop();
  // 依赖是集合不是顺序（cv/warmup.ts）：在做的话题一推进顺序就变，以前每变一次就把 24 个话题的轮次重取一遍
  const list: string[] = useMemo(() => warmList(data?.topics ?? [], warmMax(phone), askedKeys(data?.questions)), [data, phone]);
  const sig: string = warmSig(list);
  const latest = useRef<string[]>(list);
  latest.current = list;
  const ready: boolean = snapFetched && !!data;
  useEffect(() => {
    if (!ready) return undefined;
    let cancelIdle: (() => void) | null = null;
    const t: number = window.setTimeout(() => {
      cancelIdle = whenIdle(() => {
        const now: number = Date.now();
        for (const k of latest.current) if (needsWarm(qc.getQueryState(turnsKey(k))?.dataUpdatedAt, now)) prefetchTurns(qc, k);
      }, 3000);
    }, delayMs);
    return () => {
      window.clearTimeout(t);
      cancelIdle?.();
    };
  }, [sig, ready, qc, delayMs]);
}

/** 用户点了某处、开始导航：取消排着的预取（Shell 在路由变化时也调） */
export const abortPrefetch = (except?: string): void => prefetchQueue.abort(except);
export { WARM_STALE_MS };

export const useSearch = (q: string) =>
  useQuery<SearchHit[]>({
    queryKey: ['search', q],
    queryFn: () => fetchSearch(q),
    enabled: q.trim().length > 0,
    placeholderData: keepPreviousData,
    staleTime: 10000,
  });

export function newOpId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

/** 不在乎结果的一次性发件（seen）：失败了也不打扰 */
export function postOutboxQuiet(body: OutboxRequest): void {
  postOutbox(body).catch(() => undefined);
}

export const useStats = () => {
  const live: boolean = usePaneActive();
  return useQuery<StatsResponse>({ queryKey: ['stats'], queryFn: fetchStats, enabled: live, refetchInterval: 15000, staleTime: 10000, gcTime: KEEP_MS });
};

/** v26：按天的用量。Covey 每分钟推一次，这里一分钟取一次 */
export const useUsage = () => {
  const live: boolean = usePaneActive();
  return useQuery<UsageResponse | null>({ queryKey: ['usage'], queryFn: fetchUsage, enabled: live, refetchInterval: 60000, staleTime: 30000, gcTime: KEEP_MS });
};

/** 辅助查询（设置、整理建议、记忆索引、额度、版本、周期任务）：30 秒内算新鲜、切回窗口不重取（写操作回执后由 opTrack 主动取），
 *  藏在保活池里的页不收通知（T1081 二期：以前切回看板一下连发三四个） */
const AUX = { staleTime: 30_000, refetchOnWindowFocus: false } as const;
const useAux = (): { staleTime: number; refetchOnWindowFocus: false; notifyOnChangeProps?: [] } => ({ ...AUX, ...quietWhenHidden(usePaneActive()) });

/** 用量明细只在用量页读（几百 KB，Covey 最多 5 分钟推一次）：两分钟拉一次 */
export const useUsageDetail = () =>
  useQuery<UsageDetailResponse | null>({ queryKey: ['usage-detail'], queryFn: fetchUsageDetail, refetchInterval: 120000, staleTime: 60000, gcTime: KEEP_MS });

export const useReport = (key: string) =>
  useQuery<ReportResponse>({
    queryKey: ['report', key],
    queryFn: () => fetchReport(key),
    refetchInterval: 10000,
    staleTime: 5000,
    gcTime: KEEP_MS,
    placeholderData: keepPreviousData,
  });

export const SETTINGS_KEY = ['settings'] as const;
/** v7 设置页：打开时每 10 秒拉一次；改完另外隔 1.5 秒、4 秒各拉一次（见 Settings.tsx） */
export const useSettings = () =>
  useQuery<SettingsResponse | null>({
    queryKey: SETTINGS_KEY,
    queryFn: fetchSettings,
    refetchInterval: 10000,
    gcTime: KEEP_MS,
    ...useAux(),
  });

export const TIDY_KEY = ['tidy'] as const;
export const MEMORY_KEY = ['memory'] as const;
/** v16 整理专项的建议：看板上每 10 秒拉一次；点完按钮另外隔 1.5 秒、4 秒各拉一次（见 Tidy.tsx） */
export const useTidy = () =>
  useQuery<TidyResponse>({ queryKey: TIDY_KEY, queryFn: fetchTidy, refetchInterval: 10000, gcTime: KEEP_MS, ...useAux() });
/** v37：主记忆（设置页「记忆」）；改了以后 Covey 回执之前就推，页面收到 done 再取一次。
 *  enabled（v43）：收到了 memory:index 就不再取旧键（侧栏、记忆中心都只认新键） */
export const useMemory = (enabled = true) =>
  useQuery<MainMemoryResponse | null>({ queryKey: MEMORY_KEY, queryFn: fetchMemory, enabled, refetchInterval: 30000, staleTime: 3000, gcTime: KEEP_MS });

/** v43：记忆中心的小键 memory:index（总数、待审核角标、各键 rev、体检、⌘K 标题表）。侧栏只轮询它，15 秒一次；
 *  旧服务端不认 ?key= 时回的是 v37 的 memory，version 不是 43 就当没有（页面退回 v37）。查询键挂在 MEMORY_KEY 下，
 *  memory_edit 回执后的取数（opTrack.pullPlan 的 memory）连它和下面各键一起重取 */
export const MEMORY_INDEX_KEY = ['memory', 'memory:index'] as const;
const indexOf = async (): Promise<MemoryKeyResponse<MemoryIndex> | null> => {
  const r = await fetchMemoryKey<MemoryIndex>('memory:index');
  const v: unknown = r?.data ? (r.data as { version?: unknown }).version : undefined;
  return r && r.data && typeof v === 'number' && v >= 43 && Array.isArray(r.data.scopes) ? r : null;  // v43 起（v45 是一页式）
};
export const useMemoryIndex = (enabled = true) =>
  useQuery<MemoryKeyResponse<MemoryIndex> | null>({ queryKey: MEMORY_INDEX_KEY, queryFn: indexOf, enabled, refetchInterval: 15000, gcTime: KEEP_MS, retry: 1, ...useAux() });

/** v43 还是 v37：先取 memory:index，取到了（version 43 或更新，v45 是一页式）就是记忆页；取过了没有才退回取旧键 memory（v37 的设置页「记忆」）。
 *  mode：v43 记忆中心、v37 旧页、off 记忆关着或都没推、loading 还在判断 */
export type MemoryMode = 'v43' | 'v37' | 'off' | 'loading';
export function useMemoryMode(): { mode: MemoryMode; index: MemoryIndex | null } {
  const idx = useMemoryIndex();
  const fallback: boolean = idx.isFetched && !idx.data;
  const old = useMemory(fallback);
  const index: MemoryIndex | null = idx.data?.data ?? null;
  const mode: MemoryMode = index
    ? (index.on ? 'v43' : 'off')
    : !fallback ? 'loading'
      : old.data?.data?.on ? 'v37' : old.isLoading ? 'loading' : 'off';
  return { mode, index };
}

/** v43：记忆中心的一个数据键，按 memory:index.revs 里它的 rev 取：rev 没变就用缓存，不再取（Bridge 那头 rev 没变也不推）。
 *  key 或 rev 是空的不取（index 里没有这个键）；换 rev 时先留着上一份，免得列表闪一下 */
export const useMemoryKey = <T,>(key: string | null, rev: string | undefined) =>
  useQuery<MemoryKeyResponse<T> | null>({
    queryKey: ['memory', key ?? '', rev ?? ''],
    queryFn: () => fetchMemoryKey<T>(key ?? ''),
    enabled: !!key && !!rev,
    staleTime: Infinity,
    gcTime: KEEP_MS,
    retry: 1,
    placeholderData: keepPreviousData,
  });

export const UPGRADE_KEY = ['upgrade'] as const;
/** v39：版本与更新。只在 Covey 认 upgrade 操作（settings.ops）时取：在查、在升级时每 3 秒，其余每分钟 */
export const useUpgrade = (enabled = true) =>
  useQuery<UpgradeResponse | null>({
    queryKey: UPGRADE_KEY,
    queryFn: fetchUpgrade,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.running || q.state.data?.data.checking ? 3000 : 60000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

export const QUOTA_KEY = ['quota'] as const;
/** v42：账号与额度。只在 Covey 认 quota_refresh 操作（settings.ops）时取：在重读时每 3 秒，其余每 30 秒（Covey 每分钟写一次快照） */
export const useQuota = (enabled = true) =>
  useQuery<QuotaResponse | null>({
    queryKey: QUOTA_KEY,
    queryFn: fetchQuota,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.refresh.busy ? 3000 : 30000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

export const SCHEDULES_KEY = ['schedules'] as const;
/** v48：周期任务。只在 Covey 认 schedule_save 操作（settings.ops）时取：有一条上一次还在做时每 5 秒（看它做完），其余每 30 秒（下一次、最近几次随到点变） */
export const useSchedules = (enabled = true) =>
  useQuery<SchedulesResponse | null>({
    queryKey: SCHEDULES_KEY,
    queryFn: fetchSchedules,
    enabled,
    refetchInterval: (q): number => (q.state.data?.data.items.some((x) => x.running) ? 5000 : 30000),
    ...useAux(),
    gcTime: KEEP_MS,
    retry: 1,
  });

export const HOME_FILES_KEY = ['home-files'] as const;
/** v52：主目录的文件（AGENTS.md 全文等），只在要看的时候取（B1：工作空间里 AGENTS.md 建议「写入 AGENTS.md」的预览）；不轮询，打开预览时取一次 */
export const useHomeFiles = (enabled = true) =>
  useQuery<HomeFilesResponse | null>({ queryKey: HOME_FILES_KEY, queryFn: fetchHomeFiles, enabled, staleTime: 2000, gcTime: KEEP_MS, retry: 1 });

/** v43：一次取几个记忆键（记忆中心用，键数随专项多少变，所以用 useQueries）。返回 键 → data（没取到是 undefined）和还有没有在取的 */
export function useMemoryKeys(keys: readonly { key: string; rev: string }[]): { data: Record<string, unknown>; loading: boolean; stale: boolean } {
  const res = useQueries({
    queries: keys.map((k: { key: string; rev: string }) => ({
      queryKey: ['memory', k.key, k.rev],
      queryFn: () => fetchMemoryKey(k.key),
      staleTime: Infinity,
      gcTime: KEEP_MS,
      retry: 1,
      // 键按名字排好序，同一位置换 rev 时先留着上一份（列表不闪）
      placeholderData: keepPreviousData,
    })),
  });
  const data: Record<string, unknown> = {};
  keys.forEach((k: { key: string; rev: string }, i: number) => {
    const d = res[i]?.data?.data;
    if (d !== undefined) data[k.key] = d;
  });
  // stale：有的键换了 rev、新的还在路上，data 里那一份是上一版（keepPreviousData）。记忆画布这时不并快照（T1000）
  return { data, loading: res.some((r) => r.isLoading), stale: res.some((r) => r.isPlaceholderData) };
}

/**
 * 专项详情（T1081 二期，配 compact=1）：快照里专项的 memory、library 不再下发，进专项页（和悬停专项链接 120 毫秒）时取
 * /api/projects/:key 补上。快照不是精简版（旧服务端）时不取，照旧用快照里的
 */
export const projectKey = (key: string): readonly unknown[] => ['project', key];
export function useProjectDetail(key: string, enabled = true) {
  // 订阅精简标记（lib/compactSnap.ts）：冷启时它晚于页面挂上置位也会重画、开始取（T1089 回归 A）
  const compact: boolean = useCompactSnap();
  return useQuery<ProjectDetailResponse>({ queryKey: projectKey(key), queryFn: () => fetchProject(key), enabled: enabled && !!key && compact, staleTime: 10_000, gcTime: KEEP_MS, retry: 1 });
}

/** 专项带上详情里的记忆和文件（精简快照时）；详情还没到时 loading 为真（右栏先画“载入中”，不误闪“暂无”） */
export function withDetail<P extends Pick<SnapshotProject, 'memory' | 'library'>>(p: P, d: Pick<ProjectDetailResponse, 'memory' | 'library'> | undefined): P {
  return d ? { ...p, memory: d.memory ?? p.memory, library: d.library ?? p.library } : p;
}
export function useProjectFull<P extends Pick<SnapshotProject, 'key' | 'memory' | 'library'>>(p: P): { p: P; loading: boolean } {
  const compact: boolean = useCompactSnap();
  const q = useProjectDetail(p.key);
  return { p: withDetail(p, q.data), loading: compact && !q.data && !q.isError };
}

/** 悬停专项链接 120 毫秒先取它的详情（精简快照时；触屏不取） */
let projTimer = 0;
export function hoverProject(qc: QueryClient, key: string): { onMouseEnter?: () => void; onMouseLeave?: () => void } {
  if (!key || touchOnly()) return {};
  return {
    onMouseEnter: (): void => {
      window.clearTimeout(projTimer);
      projTimer = window.setTimeout(() => {
        if (isCompactSnap()) void qc.prefetchQuery({ queryKey: projectKey(key), queryFn: () => fetchProject(key, { intent: 'prefetch' }), staleTime: 10_000, gcTime: KEEP_MS });
      }, HOVER_INTENT_MS);
    },
    onMouseLeave: (): void => window.clearTimeout(projTimer),
  };
}
