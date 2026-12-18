import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { TurnView, TurnsResponse } from '@shared/api.interface';
import type { QueryClient } from '@tanstack/react-query';
import type { Location } from 'react-router-dom';
import { toast } from 'sonner';
import { ROOM_PAGE, ROOM_PAGE_PHONE, TURNS_PAGE, TURNS_PAGE_PHONE } from '@client/src/api/workbench';
import { loadOlderRoom, loadOlderTurns, turnsKey, type OlderLoadStatus, type RoomQuerySpec } from '@client/src/hooks/use-workbench';
import { getFeedWin, getScroll, setFeedWin } from '@client/src/lib/conv-store';
import { usePaneNavigate } from './PaneContext';
import * as F from './scrollFollow';
import { nextWin } from './feedWindow';
import * as U from './unread';
import { buildRoom, resolveJobLocateTarget, resolveRoomSeqTarget, scopeRoomTurns, type RoomScopeProjection, type RoomTurn } from './room';
import {
  buildFeedRows,
  computeLocalEarlierStep,
  computePhoneInitialWindow,
  DESKTOP_LOCAL_MAX_DIALOGS,
  estimateFeedGain,
  isOlderGainEnough,
  OLDER_ADAPTIVE_MAX_PAGES_DESKTOP,
  OLDER_ADAPTIVE_MAX_PAGES_PHONE,
  OLDER_TOPIC_MAX_PAGES_DESKTOP,
  OLDER_TOPIC_MAX_PAGES_PHONE,
  PHONE_LOCAL_MAX_DIALOGS,
  type FeedGain,
  type FeedRow,
  type FeedRowContext,
} from './feedRows';
import {
  AUTO_CHAIN_MAX,
  AUTO_LOAD_TOP_PX,
  autoChainMaxTurns,
  autoLoadTopPx,
  canFetchTopicForLocate,
  computeFeedStart,
  isAutoLoadCapped,
  isHlMatch,
  isLocateTerminal,
  locateAction,
  shouldAutoLoadOlder,
  shouldStopTopicLocateFetch,
  stripOneShotSearchParams,
  trimStartByHeight,
  trimWait,
  willWindowExpandStart,
  type HlTarget,
  type LocateAction,
} from './topicSlot';
import { groupTurns, type Group } from './collab';


/** 末屏窗口化：首帧轻绘少量组，下一帧桌面扩到 24 组（手机保持 8 组轻量），往上滚近顶部自动续载并锚定阅读位置。
 *  ?seq=、协作定位、刻度栏、未读分界线要的那一组不在窗口里时照旧展开到它 */
export const FEED_WINDOW = 24;
export const FEED_WINDOW_PHONE = 8;
/** 手机打开时第一帧只画最后这么多组（加问题面板、输入框），下一帧再扩到 FEED_WINDOW_PHONE */
const FEED_WINDOW_PHONE_FIRST = 4;
/** 电脑第一帧画最后这么多组，下一帧扩到 FEED_WINDOW */
const FEED_WINDOW_FIRST = 8;
/** 桌面往上续一次的基础步长：密集对话单帧受 40 块上限约束防卡顿，高折叠动态由 computeLocalEarlierStep 按块累加一次跨过 */
export const FEED_STEP = 40;
/** 手机上往上续一次的基础步长：密集对话守住 15 块（整分 60 轮分页防碎尾巴）保流畅，遇到连续折叠动态由 computeLocalEarlierStep 按折后可见内容自动跨越 */
export const FEED_STEP_PHONE = 15;
/** 回到最底部、手指离开、滚动停稳超过该时长（ms）后收窄扩大的滑窗，释放视口外历史 DOM；收到哪按留下的像素定（topicSlot.ts trimStartByHeight） */
const TRIM_IDLE_MS = 1500;
const TRIM_MARGIN_DESKTOP = 16;
const TRIM_MARGIN_PHONE = 8;
/**
 * 往上自动挂载更早内容前避开手指按着与顶部回弹（这两种时机 iOS 会丢掉页面对 scrollTop 的写入，导致 FeedAnchor 补位失效跳到新批最旧条）：
 * 支持原生 overflow-anchor（Chromium、iOS 27+）仅避开按着与回弹并按 MOUNT_RETRY_MS 复查；
 * 不支持的老 WebKit（iOS 26 及以前）再叠加等惯性停稳满 MOUNT_SETTLE_MS。
 */
export const MOUNT_RETRY_MS = 60;
export const MOUNT_SETTLE_MS = 220;

export interface MountDeferInput {
  touching: boolean;
  scrollTop: number;
  quietMs: number;
  nativeAnchor: boolean;
}

export function supportsNativeScrollAnchor(): boolean {
  return typeof CSS !== 'undefined' && typeof CSS.supports === 'function' && CSS.supports('overflow-anchor: auto');
}

export function mountDeferMs(p: MountDeferInput): number {
  if (p.touching || p.scrollTop < 0) return MOUNT_RETRY_MS;
  if (!p.nativeAnchor && p.quietMs < MOUNT_SETTLE_MS) {
    return Math.max(16, MOUNT_SETTLE_MS - p.quietMs);
  }
  return 0;
}

export interface TrimWindowInput {
  paneActive: boolean;
  hold: boolean;
  loaded: boolean;
  restored: boolean;
  fetchingOlder: boolean;
  hasPendingJump: boolean;
  follow: boolean;
  homing: boolean;
  distanceToBottom: number;
  groupsLen: number;
  start: number;
  baseWin: number;
  trimAbove: number;
  lineIdx: number;
}

/** 回底裁剪的前置判断（只看组数，不碰 DOM）：用户稳定停在最底部、无在途拉取/跳转、挂起组数显著高于基线且不裁掉未读分界线时返回 true；
 *  真裁到哪还要量过像素（trimStartByHeight），留不够高就不裁 */
export function shouldTrimFeedWindow(p: TrimWindowInput): boolean {
  if (!p.paneActive || p.hold || !p.loaded || !p.restored) return false;
  if (p.fetchingOlder || p.hasPendingJump) return false;
  if (!p.follow || p.homing || p.distanceToBottom >= F.NEAR_BOTTOM) return false;
  if (p.groupsLen <= p.baseWin) return false;
  if (p.groupsLen - p.start <= p.trimAbove) return false;
  const nextStart: number = computeFeedStart(p.groupsLen, p.baseWin, p.lineIdx);
  return nextStart > p.start;
}
export { AUTO_CHAIN_MAX, AUTO_LOAD_TOP_PX, autoLoadTopPx, shouldAutoLoadOlder };
/** 一组的稳定 key（分组每次重算都是新对象，按它找回上一次的同一组）：有原话按第一句原话，回答出来以后不换（和 feedRows 对话块的 key 一致） */
export const groupKey = (g: Group): string => (g.owner.length ? `o:${g.owner[0].key}` : (g.agent?.key ?? ''));

export interface GroupsHeadSnap {
  scopeId: string;
  len: number;
  head0: string;
  head1: string;
}

/** 根据前一次渲染头部两组稳定 key 推断本次增长里头插（更早历史）的组数，区分头插与尾加（新消息） */
export function countPrependedGroups(
  prev: Pick<GroupsHeadSnap, 'len' | 'head0' | 'head1'>,
  groups: readonly Group[],
): number {
  const d: number = groups.length - prev.len;
  if (prev.len <= 0 || d <= 0) return 0;
  const limit: number = Math.min(groups.length - 1, d + 2);
  if (prev.head0) {
    for (let i = 0; i <= limit; i += 1) {
      if (groupKey(groups[i]) === prev.head0) return Math.min(d, i);
    }
  }
  if (prev.head1) {
    for (let i = 1; i <= limit; i += 1) {
      if (groupKey(groups[i]) === prev.head1) return Math.max(0, Math.min(d, i - 1));
    }
  }
  return 0;
}

/** 生成当前对话视图的完整作用域标识（包含全部动态页成员/未读筛选），用于在未重挂组件时隔离旧请求与重置续载态 */
export function feedViewScopeId(p: {
  topicKey: string;
  room?: { lead?: { key: string; project: string } } | undefined;
  roomProject?: string | null;
  roomSpec?: RoomQuerySpec;
  memberKey?: string | null;
}): string {
  const scope: string = p.roomSpec?.scope ?? (p.room ? (p.room.lead ? 'lead' : 'butler') : 'topic');
  const project: string = p.roomSpec?.project ?? p.roomProject ?? '';
  const role: string = p.roomSpec?.role ?? 'all';
  const unread: string = p.roomSpec?.unreadOnly ? 'u' : 'a';
  return `${p.topicKey}|${scope}|${project}|${role}|${unread}|${p.memberKey ?? ''}`;
}

export interface OlderBatchAnalysis {
  groups: Group[];
  gain: FeedGain;
}

function analyzeOlderBatch(
  addedTurns: readonly TurnView[],
  opts: {
    isRoom: boolean;
    desktop: boolean;
    roomProjection?: RoomScopeProjection;
    feedRowCtx?: FeedRowContext;
  },
): OlderBatchAnalysis | null {
  const ctx: FeedRowContext | undefined = opts.feedRowCtx;
  if (!ctx) return null;
  if (opts.isRoom) {
    const proj: RoomScopeProjection | undefined = opts.roomProjection;
    if (!proj) return null;
    // 估算纯历史新增高度时剥离当前待答问题与待发队列，避免把现存元素重复算入新增分量
    const snapWithoutOpenQuestions = proj.snap ? { ...proj.snap, questions: [] } : undefined;
    const built: RoomTurn[] = buildRoom({
      turns: [...addedTurns],
      outbox: [],
      snap: snapWithoutOpenQuestions,
      butler: proj.butlerKey,
      wakes: Boolean(proj.lead),
      hasOlder: true,
    });
    const scoped: RoomTurn[] = scopeRoomTurns(built, { ...proj, snap: snapWithoutOpenQuestions });
    const grouped: Group[] = groupTurns(scoped);
    const rows: FeedRow[] = buildFeedRows(grouped, { ...ctx, snap: snapWithoutOpenQuestions, replyMap: undefined });
    return { groups: grouped, gain: estimateFeedGain(rows, opts.desktop) };
  }
  const grouped: Group[] = groupTurns([...addedTurns]);
  const rows: FeedRow[] = buildFeedRows(grouped, { ...ctx, replyMap: undefined });
  return { groups: grouped, gain: estimateFeedGain(rows, opts.desktop) };
}

/** 计算网络补拉回来的历史批次本帧应挂载多少组：高折叠整批一次跨过，密集纯对话按单帧对话块上限分段挂载 */
export function computeFetchedExpandStep(p: {
  batch: OlderBatchAnalysis | null;
  desktop: boolean;
  clientHeight: number;
  baseStep: number;
  ctx?: FeedRowContext;
}): number {
  const { batch, desktop, clientHeight, baseStep, ctx } = p;
  if (!batch) return baseStep;
  if (!batch.groups.length) return 0;
  const maxDialogs: number = desktop ? DESKTOP_LOCAL_MAX_DIALOGS : PHONE_LOCAL_MAX_DIALOGS;
  if (batch.gain.dialogs <= maxDialogs) return batch.groups.length;
  if (!ctx) return baseStep;
  return computeLocalEarlierStep({
    groups: batch.groups,
    start: batch.groups.length,
    desktop,
    clientHeight,
    baseStep,
    ctx,
  }).step;
}

export { isHlMatch, type HlTarget };

/**
 * 每组在滚动内容里的上沿（像素），按组里各轮画出来的块（data-seq，再对 data-topic-key）找；折进动态组、
 * 没单独画出来的组是 null。只在回底裁剪那一下量一次
 */
function groupTops(root: HTMLElement, groups: readonly Group[], topicKey: string): (number | null)[] {
  const base: number = root.getBoundingClientRect().top - root.scrollTop;
  const at = new Map<string, number>();
  for (const el of root.querySelectorAll<HTMLElement>('[data-seq]')) {
    const key = `${el.dataset.topicKey ?? ''}:${el.dataset.seq ?? ''}`;
    const r: DOMRect = el.getBoundingClientRect();
    // 没排版的（藏起来的）量出来是 0×0，位置不可信，跳过
    if (at.has(key) || (r.width === 0 && r.height === 0)) continue;
    at.set(key, r.top - base);
  }
  return groups.map((g: Group): number | null => {
    let top: number | null = null;
    for (const t of g.agent ? [...g.owner, g.agent] : g.owner) {
      const y: number | undefined = at.get(`${t.topic_key || topicKey}:${t.seq}`) ?? at.get(`:${t.seq}`);
      if (y !== undefined && (top === null || y < top)) top = y;
    }
    return top;
  });
}

function findSeqElement(root: HTMLElement | null, seq: number, topicKey: string | null): Element | null {
  if (!root) return null;
  if (!topicKey) return root.querySelector(`[data-seq="${seq}"]`);
  for (const node of root.querySelectorAll(`[data-seq="${seq}"]`)) {
    if (node.getAttribute('data-topic-key') === topicKey) return node;
  }
  return null;
}

/**
 * 对话的末屏窗口：首帧轻绘下一帧扩窗、主动往上翻阅时提前静默预载更早对话并稳稳锚定阅读位置，
 * 对高折叠动态房间按折后可见内容自适应补拉，以及按 ?seq=、?turn=、刻度栏、?collab= 定位到那一轮。
 */
export function useFeedWindow({ topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, roomSpec, roomProjection, feedRowCtx, older, qc, box, fs, scrollCause, touching, quietFor, restored, hold, loaded, refreshForLocate, paneActive, turns, location, syncLatest, setHl }: {
  topicKey: string;
  desktop: boolean;
  groups: Group[];
  hall: boolean;
  anchor: U.ReadMark | null;
  roomTurns: RoomTurn[];
  room: { lead?: { key: string; project: string } } | undefined;
  roomProject: string | null;
  roomSpec?: RoomQuerySpec;
  /** 房间投影上下文：供向上翻页自适应补拉按当前视图口径估算折后新增高度 */
  roomProjection?: RoomScopeProjection;
  /** 折叠行分类上下文：供本地扩窗与网络补拉按 buildFeedRows 折后结果衡量新增内容 */
  feedRowCtx?: FeedRowContext;
  /** 服务端说还有更早的（K2/K3 的 has_more） */
  older: boolean;
  qc: QueryClient;
  box: React.RefObject<HTMLDivElement>;
  fs: React.MutableRefObject<F.Follow>;
  /** 最近一次滚动是谁滚的（useFeedScroll 记）：只有你滚的才把自动续载计数清零 */
  scrollCause: React.MutableRefObject<F.Cause>;
  /** 手指是否正按在滚动区上（useFeedScroll 导出）：自动向上挂载须避开触摸期 */
  touching: React.MutableRefObject<boolean>;
  /** 离你最后一次动手或滚动过了多少毫秒，手指按着是 0（useFeedScroll）：回底裁剪与老 WebKit 挂载停稳判断共用 */
  quietFor: () => number;
  restored: React.MutableRefObject<boolean>;
  hold: boolean;
  loaded: boolean;
  /** ?job= / ?job_key= 未命中本地缓存时主动触发一次实时刷新（绕过保活缓存与 15s staleTime），返回后仍未命中再静默清理参数 */
  refreshForLocate?: () => Promise<unknown>;
  paneActive: boolean;
  turns: TurnView[];
  location: Location;
  syncLatest: () => void;
  setHl: (target: HlTarget | null) => void;
}) {
  // -- 末屏窗口化：首帧轻绘，下一帧扩窗到电脑 24 组 / 手机 8 组，往上滚近顶部自动续载并锚定阅读位置 ----------------------
  const saved: number | undefined = getFeedWin(topicKey);
  // 上次读到一半离开（手机进二级页再回来整页重挂）：第一帧就按整窗画。先画少几组的话，按上次记的滚动位置落下去
  // 内容不够高会先夹到底露出最新几条，下一帧扩窗后再跳回原处；够高也会停偏几组
  const [win, setWinState] = useState<number>(() => {
    if (saved !== undefined) return saved;
    const resumeMid: boolean = getScroll(topicKey)?.bottom === false;
    if (desktop) return resumeMid ? FEED_WINDOW : FEED_WINDOW_FIRST;
    return resumeMid ? FEED_WINDOW_PHONE : FEED_WINDOW_PHONE_FIRST;
  });
  const setWin = (f: number | ((w: number) => number)): void => setWinState((w: number) => {
    const n: number = typeof f === 'function' ? f(w) : f;
    setFeedWin(topicKey, n);
    return n;
  });
  const viewScopeId: string = feedViewScopeId({
    topicKey,
    room,
    roomProject,
    roomSpec,
    memberKey: roomProjection?.memberKey,
  });
  // 大厅第一次进来停在未读分界线上：分界线所在的那组要在窗口里
  const lineIdx: number = hall && anchor ? groups.findIndex((g: Group) => g.agent?.key === (roomTurns[U.lineBefore(roomTurns, anchor)]?.key ?? '')) : -1;
  // 你翻在上面看历史时新来了几组（尾加）：窗口跟着变大，起点不动（不然最上面那组被卸掉，眼前的内容往上跳；首屏异步数据到达 prev===0 不算新消息）；
  // 头插进来的更早历史不直接整批扩窗，交给随后的 earlier 事件按单帧对话块上限分段挂载。
  // 在这次渲染里就补上：放到提交以后的 effect 里补，中间那次提交已经把最上面几组卸掉了，补回来是新挂的，图重取、展开态复位、锚点丢
  const curHead0: string = groups[0] ? groupKey(groups[0]) : '';
  const curHead1: string = groups[1] ? groupKey(groups[1]) : '';
  const [scopeWas, setScopeWas] = useState<string>(viewScopeId);
  const [headsWas, setHeadsWas] = useState<{ head0: string; head1: string }>(() => ({ head0: curHead0, head1: curHead1 }));
  const [lenWas, setLenWas] = useState<number>(groups.length);
  if (lenWas !== groups.length) {
    setLenWas(groups.length);
    if (scopeWas === viewScopeId) {
      const prepended: number = countPrependedGroups({ len: lenWas, head0: headsWas.head0, head1: headsWas.head1 }, groups);
      const grown: number = nextWin(win, { t: 'groups', lenWas, len: groups.length, follow: fs.current.follow, lineIdx, prepended });
      if (grown !== win) setWin(grown);
    }
  }
  if (scopeWas !== viewScopeId) {
    setScopeWas(viewScopeId);
    const resetWin: number = desktop ? FEED_WINDOW : FEED_WINDOW_PHONE;
    if (win !== resetWin) setWinState(resetWin);
  }
  if (headsWas.head0 !== curHead0 || headsWas.head1 !== curHead1) {
    setHeadsWas({ head0: curHead0, head1: curHead1 });
  }
  const start: number = computeFeedStart(groups.length, win, lineIdx);
  const shown: Group[] = useMemo(() => (start ? groups.slice(start) : groups), [groups, start]);
  const canEarlier: boolean = start > 0 || older;
  // 这一屏里出现过续载条（还有更早的能载）：载到最早一轮时顶上留一条同样高的「已经是最早的对话」，不让下面整段往上跳
  // （topicSlot.ts olderBannerState）
  const olderSeenRef = useRef<{ key: string; seen: boolean }>({ key: viewScopeId, seen: false });
  if (olderSeenRef.current.key !== viewScopeId) olderSeenRef.current = { key: viewScopeId, seen: false };
  if (loaded && !hold && canEarlier) olderSeenRef.current.seen = true;
  /** 往上挂一段时记下离底部多远：挂上之前不再自动续载；跟随时挂上以后贴回底部（没跟随时阅读位置由 FeedAnchor 稳住） */
  const grow = useRef<number | null>(null);
  const growTimer = useRef<number>(0);
  const winRef = useRef<number>(win);
  winRef.current = win;
  const lineIdxRef = useRef<number>(lineIdx);
  lineIdxRef.current = lineIdx;
  const startRef = useRef<number>(start);
  startRef.current = start;
  const groupsLenRef = useRef<number>(groups.length);
  groupsLenRef.current = groups.length;
  const groupsRef = useRef<Group[]>(groups);
  groupsRef.current = groups;
  const canEarlierRef = useRef<boolean>(canEarlier);
  canEarlierRef.current = canEarlier;
  const desktopRef = useRef<boolean>(desktop);
  desktopRef.current = desktop;
  const roomProjectionRef = useRef<RoomScopeProjection | undefined>(roomProjection);
  roomProjectionRef.current = roomProjection;
  const feedRowCtxRef = useRef<FeedRowContext | undefined>(feedRowCtx);
  feedRowCtxRef.current = feedRowCtx;
  const [fetchingOlder, setFetchingOlder] = useState<boolean>(false);
  const [olderError, setOlderError] = useState<boolean>(false);
  const [autoCapped, setAutoCapped] = useState<boolean>(false);
  const fetchingOlderRef = useRef<boolean>(false);
  const olderErrorRef = useRef<boolean>(false);
  const autoChainRef = useRef<number>(0);
  const autoTurnsRef = useRef<number>(0);
  const reqGenRef = useRef<number>(0);
  const trimTimerRef = useRef<number>(0);
  const trimStickRef = useRef<boolean>(false);
  /** 待挂载的扩窗步长队列：每帧最多挂一步（守住单帧上限），手指按着/回弹/老 WebKit 惯性期间暂存 */
  const mountQueueRef = useRef<number[]>([]);
  const mountTimerRef = useRef<number>(0);
  const mountRafRef = useRef<number>(0);
  const touchingRef = useRef<React.MutableRefObject<boolean>>(touching);
  touchingRef.current = touching;
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const quietForRef = useRef<() => number>(quietFor);
  quietForRef.current = quietFor;
  /** 按视图记住手机按高度算出的首窗目标组数，供回底裁剪对齐基线（避免首窗超 16 组后停底 1.5 秒被裁） */
  const initWinRef = useRef<number>(0);

  const cancelMount = useCallback((): void => {
    mountQueueRef.current = [];
    if (mountTimerRef.current) {
      window.clearTimeout(mountTimerRef.current);
      mountTimerRef.current = 0;
    }
    if (mountRafRef.current) {
      window.cancelAnimationFrame(mountRafRef.current);
      mountRafRef.current = 0;
    }
  }, []);

  const cancelTrim = useCallback((): void => {
    if (trimTimerRef.current) {
      window.clearTimeout(trimTimerRef.current);
      trimTimerRef.current = 0;
    }
  }, []);

  const clearGrow = useCallback((): void => {
    grow.current = null;
    if (growTimer.current) {
      window.clearTimeout(growTimer.current);
      growTimer.current = 0;
    }
  }, []);

  const armGrow = useCallback((dist: number, withSafetyTimeout = true): void => {
    grow.current = dist;
    if (growTimer.current) {
      window.clearTimeout(growTimer.current);
      growTimer.current = 0;
    }
    if (withSafetyTimeout) {
      growTimer.current = window.setTimeout(() => {
        growTimer.current = 0;
        if (!fetchingOlderRef.current) {
          grow.current = null;
          window.requestAnimationFrame(() => checkAutoLoadRef.current());
        }
      }, 600);
    }
  }, []);

  useEffect(() => () => {
    reqGenRef.current += 1;
    clearGrow();
    cancelTrim();
    cancelMount();
  }, [clearGrow, cancelTrim, cancelMount]);

  useEffect(() => {
    reqGenRef.current += 1;
    fetchingOlderRef.current = false;
    setFetchingOlder(false);
    setOlderError(false);
    olderErrorRef.current = false;
    setAutoCapped(false);
    autoChainRef.current = 0;
    autoTurnsRef.current = 0;
    initWinRef.current = 0;
    clearGrow();
    cancelTrim();
    cancelMount();
  }, [viewScopeId, clearGrow, cancelTrim, cancelMount]);

  const initExpandedScopeRef = useRef<string>('');
  const hasGroups: boolean = groups.length > 0;
  // 第一帧轻绘，首份数据就位后的下一帧桌面扩到 24 组、手机按高度扩到约 4 屏（长对话仍守 8 组，记过窗口的话题照记下的画）；
  // 遇到手指按着或顶部回弹时同样复用 mountDeferMs 延后到松手再挂；只有扩窗后起始下标真会往前推才记录离底距离
  useEffect(() => {
    if (saved !== undefined || !hasGroups || initExpandedScopeRef.current === viewScopeId) return undefined;
    let rafId = 0;
    let timerId = 0;
    let cancelled = false;
    const run = (): void => {
      if (cancelled) return;
      const el: HTMLDivElement | null = box.current;
      if (!paneActiveRef.current || el?.closest('.kp-off')) return;
      const delay: number = mountDeferMs({
        touching: touchingRef.current.current,
        scrollTop: el ? el.scrollTop : 0,
        quietMs: quietForRef.current(),
        nativeAnchor: supportsNativeScrollAnchor(),
      });
      if (delay > 0) {
        timerId = window.setTimeout(() => {
          timerId = 0;
          run();
        }, delay);
        return;
      }
      initExpandedScopeRef.current = viewScopeId;
      const target: number = desktopRef.current
        ? FEED_WINDOW
        : computePhoneInitialWindow({
            groups: groupsRef.current,
            baseWin: FEED_WINDOW_PHONE,
            clientHeight: el?.clientHeight ?? 0,
            ctx: feedRowCtxRef.current,
          });
      if (!desktopRef.current) initWinRef.current = target;
      if (
        el
        && el.scrollHeight > 0
        && !el.closest('.kp-off')
        && willWindowExpandStart(groupsLenRef.current, winRef.current, target, lineIdxRef.current)
      ) {
        armGrow(el.scrollHeight - el.scrollTop);
      }
      // 手机按高度扩得比基线大时记进窗口记忆：读到一半离开、刷新再回来按同样大的窗口落位，不然先按 8 组落下去会偏到下面
      if (!desktopRef.current && target > FEED_WINDOW_PHONE) {
        setWin((w: number) => nextWin(w, { t: 'expand', target }));
      } else {
        setWinState((w: number) => nextWin(w, { t: 'expand', target }));
      }
    };
    rafId = window.requestAnimationFrame(() => {
      rafId = 0;
      run();
    });
    return () => {
      cancelled = true;
      if (rafId) window.cancelAnimationFrame(rafId);
      if (timerId) window.clearTimeout(timerId);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewScopeId, hasGroups, paneActive]);

  const flushMount = (): void => {
    if (mountRafRef.current || !mountQueueRef.current.length) return;
    const el: HTMLDivElement | null = box.current;
    if (!paneActiveRef.current || el?.closest('.kp-off')) {
      cancelMount();
      return;
    }
    const delay: number = mountDeferMs({
      touching: touchingRef.current.current,
      scrollTop: el ? el.scrollTop : 0,
      quietMs: quietForRef.current(),
      nativeAnchor: supportsNativeScrollAnchor(),
    });
    if (delay > 0) {
      if (!mountTimerRef.current) {
        mountTimerRef.current = window.setTimeout(() => {
          mountTimerRef.current = 0;
          flushMountRef.current();
        }, delay);
      }
      return;
    }
    const step: number = mountQueueRef.current.shift()!;
    if (el) armGrow(el.scrollHeight - el.scrollTop, !fetchingOlderRef.current);
    setWin((w: number) => nextWin(w, { t: 'earlier', len: groupsLenRef.current, start: startRef.current, step }));
    // 每帧最多挂一步，防止攒下的本地扩窗与网络回填在同帧叠挂突破单帧上限
    mountRafRef.current = window.requestAnimationFrame(() => {
      mountRafRef.current = 0;
      if (mountQueueRef.current.length) flushMountRef.current();
    });
  };
  const flushMountRef = useRef<() => void>(flushMount);
  flushMountRef.current = flushMount;

  const mountEarlier = (step: number, manual: boolean): void => {
    if (step <= 0) return;
    if (manual) {
      cancelMount();
      const el: HTMLDivElement | null = box.current;
      if (el) armGrow(el.scrollHeight - el.scrollTop, !fetchingOlderRef.current);
      setWin((w: number) => nextWin(w, { t: 'earlier', len: groupsLenRef.current, start: startRef.current, step }));
      return;
    }
    mountQueueRef.current.push(step);
    flushMount();
  };

  const earlier = (manual = false): void => {
    const el: HTMLDivElement | null = box.current;
    const snapDesktop: boolean = desktop;
    const snapClientHeight: number = el?.clientHeight ?? 0;
    const snapBaseStep: number = snapDesktop ? FEED_STEP : FEED_STEP_PHONE;
    const snapRoom = room;
    const snapRoomProject: string | null = roomProject;
    const snapRoomSpec: RoomQuerySpec | undefined = roomSpec ? { ...roomSpec } : undefined;
    const snapRoomProjection: RoomScopeProjection | undefined = roomProjectionRef.current ? { ...roomProjectionRef.current } : undefined;
    const snapFeedRowCtx: FeedRowContext | undefined = feedRowCtxRef.current ? { ...feedRowCtxRef.current } : undefined;
    const snapTopicKey: string = topicKey;
    if (manual) {
      olderErrorRef.current = false;
      setOlderError(false);
      autoChainRef.current = 0;
      autoTurnsRef.current = 0;
      setAutoCapped(false);
    }
    let carriedGain: FeedGain = { rows: 0, dialogs: 0, height: 0 };
    let countedChain = false;
    if (start > 0) {
      const local = snapFeedRowCtx
        ? computeLocalEarlierStep({
            groups: groupsRef.current,
            start,
            desktop: snapDesktop,
            clientHeight: snapClientHeight,
            baseStep: snapBaseStep,
            ctx: snapFeedRowCtx,
          })
        : { step: Math.min(start, snapBaseStep), gain: { rows: 0, dialogs: 0, height: 0 }, reachesStart: snapBaseStep >= start };
      if (!manual) {
        autoChainRef.current += 1;
        countedChain = true;
      }
      mountEarlier(local.step, manual);
      const localEnough: boolean = !snapFeedRowCtx || !local.reachesStart || isOlderGainEnough(local.gain, { desktop: snapDesktop, clientHeight: snapClientHeight });
      if (localEnough || !older || fetchingOlderRef.current) return;
      // 本地仅剩一小截折叠尾巴时，顺手直通网络补拉并共享本次续载计数，避免先停一拍再拉
      carriedGain = local.gain;
    }
    if (!older || fetchingOlderRef.current) return;
    const myGen: number = reqGenRef.current;
    const maxAutoTurns: number = autoChainMaxTurns(snapDesktop);
    fetchingOlderRef.current = true;
    setFetchingOlder(true);
    olderErrorRef.current = false;
    setOlderError(false);
    if (!manual && !countedChain) autoChainRef.current += 1;
    // 在异步请求发出去之前先记离底距离，用户等待期间若继续滚由 onFeedScroll 实时刷新，确保回填当帧即稳稳锚定
    if (el) armGrow(el.scrollHeight - el.scrollTop, false);
    let addedTurnsCount = 0;
    let lastBatch: OlderBatchAnalysis | null = null;
    const shouldContinue = (addedTurns: readonly TurnView[]): boolean => {
      addedTurnsCount = addedTurns.length;
      if (reqGenRef.current !== myGen) return false;
      const batch: OlderBatchAnalysis | null = analyzeOlderBatch(addedTurns, {
        isRoom: Boolean(snapRoom),
        desktop: snapDesktop,
        roomProjection: snapRoomProjection,
        feedRowCtx: snapFeedRowCtx,
      });
      lastBatch = batch;
      if (!manual && autoTurnsRef.current + addedTurns.length >= maxAutoTurns) return false;
      if (!addedTurns.length) return true;
      if (!batch) return false;
      return !isOlderGainEnough(batch.gain, {
        desktop: snapDesktop,
        clientHeight: snapClientHeight,
        extraHeight: carriedGain.height,
        extraRows: carriedGain.rows,
      });
    };
    const req: Promise<OlderLoadStatus> = snapRoom
      ? loadOlderRoom(qc, snapRoomSpec ?? snapRoomProject, undefined, {
          limit: snapDesktop ? ROOM_PAGE : ROOM_PAGE_PHONE,
          maxPages: snapDesktop ? OLDER_ADAPTIVE_MAX_PAGES_DESKTOP : OLDER_ADAPTIVE_MAX_PAGES_PHONE,
          shouldContinue,
        })
      : loadOlderTurns(qc, snapTopicKey, undefined, {
          limit: snapDesktop ? TURNS_PAGE : TURNS_PAGE_PHONE,
          maxPages: snapDesktop ? OLDER_TOPIC_MAX_PAGES_DESKTOP : OLDER_TOPIC_MAX_PAGES_PHONE,
          shouldContinue,
        });
    void req.then((status: OlderLoadStatus) => {
      if (reqGenRef.current !== myGen) return;
      if (status === 'error') {
        olderErrorRef.current = true;
        setOlderError(true);
        clearGrow();
        return;
      }
      if (status === 'empty') {
        clearGrow();
        return;
      }
      if (!manual) autoTurnsRef.current += addedTurnsCount;
      const expandStep: number = computeFetchedExpandStep({
        batch: lastBatch,
        desktop: snapDesktop,
        clientHeight: snapClientHeight,
        baseStep: snapBaseStep,
        ctx: snapFeedRowCtx,
      });
      if (expandStep > 0) {
        mountEarlier(expandStep, manual);
      } else {
        clearGrow();
      }
    }).finally(() => {
      if (reqGenRef.current !== myGen) return;
      fetchingOlderRef.current = false;
      setFetchingOlder(false);
      // 没长出来（取空了、失败了）已提前清掉；成功路径若当帧尚未由 useLayoutEffect 消费，则挂安全超时防锁死
      if (grow.current !== null) {
        armGrow(grow.current, true);
      }
    });
  };
  const retryOlder = (): void => earlier(true);
  const firstShown: string = shown[0] ? groupKey(shown[0]) : '';
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    if (trimStickRef.current) {
      trimStickRef.current = false;
      el.scrollTop = el.scrollHeight;
      fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
      return;
    }
    if (grow.current === null || fetchingOlderRef.current) return;
    // 跟随时锚到底；没跟随时阅读位置已经在这次提交里稳住了：浏览器自己的滚动锚定，加上 FeedAnchor 补齐它没补的那点。
    // 不再按扩窗前量的离底距离把 scrollTop 写回去：从量到画完之间你的惯性还在走、在跑的一轮也可能把下面撑高，
    // 照旧值写回去会把这段路程抹掉，内容往回跳一截（甩动中扩窗实测倒退 117px）
    if (fs.current.follow) {
      el.scrollTop = el.scrollHeight;
      fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    }
    clearGrow();
  }, [firstShown, groups.length, fetchingOlder, clearGrow]);

  // 刻度导航（JumpRail）点的跳转：和链接里的 ?seq= 走同一条路（展开那一轮、滚过去、闪一下），不改地址；换了地址就以地址为准
  const [jump, setJump] = useState<{ seq: number; topicKey?: string; id: number; at: string } | null>(null);
  const jumpNow: boolean = !!jump && jump.at === location.key;
  const searchParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
  const jobParam: string | null = searchParams.get('job');
  const jobKeyParam: string | null = searchParams.get('job_key');
  const hasJobParam: boolean = searchParams.has('job') || searchParams.has('job_key');
  const jobLocateId: string = hasJobParam ? `${location.key}:${jobParam ?? ''}:${jobKeyParam ?? ''}` : '';
  const wantTarget: { seq: number; topicKey?: string; turnKey?: string; raw: boolean } | null = (() => {
    if (jump && jumpNow) return { seq: jump.seq, topicKey: jump.topicKey || (room ? topicKey : undefined), raw: false };
    const turnKey: string | null = searchParams.get('turn');
    if (turnKey) {
      const hit: TurnView | undefined = turns.find((t: TurnView) => t.key === turnKey);
      if (hit) return { seq: hit.seq, topicKey: room ? (hit.topic_key || topicKey) : undefined, turnKey: hit.key, raw: false };
    }
    if (jobParam || jobKeyParam) {
      const hit = resolveJobLocateTarget(turns, {
        job: jobParam,
        jobKey: jobKeyParam,
        preferredTopicKey: room ? topicKey : undefined,
        isRoom: Boolean(room),
      });
      if (hit) return { seq: hit.seq, topicKey: hit.topicKey, turnKey: hit.turnKey, raw: false };
    }
    const v: string | null = searchParams.get('seq');
    if (v && Number.isFinite(Number(v))) {
      return { seq: Number(v), topicKey: room ? topicKey : undefined, raw: !!room };
    }
    return null;
  })();
  const wantSeq: number | null = wantTarget?.seq ?? null;
  const wantTopicKey: string | null = wantTarget?.topicKey ?? null;
  const wantRawRoomSeq: boolean = !!wantTarget?.raw;
  const seqId: string = wantSeq !== null ? `${location.key}:${wantTopicKey ?? ''}:${wantSeq}:${jumpNow ? jump?.id : ''}` : '';
  const fetchTopicKey: string = wantTopicKey ?? topicKey;
  const resolved = wantSeq !== null && wantRawRoomSeq ? resolveRoomSeqTarget(roomTurns, fetchTopicKey, wantSeq) : null;
  const targetSeq: number | null = wantSeq !== null ? (resolved ? resolved.displaySeq : wantSeq) : null;
  const targetTurnKey: string | undefined = wantTarget?.turnKey
    ?? (targetSeq !== null
      ? turns.find((t: TurnView) => t.seq === targetSeq && (!wantTopicKey || t.topic_key === wantTopicKey))?.key
      : undefined);
  const [doneSeqId, setDoneSeqId] = useState<string>('');
  const pendingTarget: HlTarget | null = wantSeq !== null && !hold && loaded && targetSeq !== null && doneSeqId !== seqId
    ? { seq: targetSeq, topicKey: wantTopicKey ?? undefined, key: targetTurnKey }
    : null;
  const doneFor = useRef<string>('');
  const roomFetchedFor = useRef<string>('');
  const topicLocateStoppedFor = useRef<string>('');
  const locateFetchingFor = useRef<string>('');
  const jobRefetchedFor = useRef<string>('');
  const jobSettledFor = useRef<string>('');
  const refreshForLocateRef = useRef<(() => Promise<unknown>) | undefined>(refreshForLocate);
  refreshForLocateRef.current = refreshForLocate;
  const [locateFetchTick, setLocateFetchTick] = useState<number>(0);
  const hlTimer = useRef<number | null>(null);
  const paneNav = usePaneNavigate();
  const paneNavRef = useRef(paneNav);
  paneNavRef.current = paneNav;
  const hasPendingJumpRef = useRef<boolean>(false);
  hasPendingJumpRef.current = wantSeq !== null && doneFor.current !== seqId;

  const earlierRef = useRef<(manual?: boolean) => void>(earlier);
  earlierRef.current = earlier;
  const checkAutoLoadRef = useRef<() => void>(() => undefined);
  checkAutoLoadRef.current = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !paneActiveRef.current || el.closest('.kp-off')) return;
    if (grow.current !== null || mountQueueRef.current.length > 0 || mountRafRef.current !== 0) return;
    const isDesktop: boolean = desktopRef.current;
    const isFollow: boolean = fs.current.follow;
    const topPx: number = autoLoadTopPx(el.clientHeight, { desktop: isDesktop, follow: isFollow });
    const canRun: boolean = shouldAutoLoadOlder({
      paneActive: paneActiveRef.current,
      hold,
      loaded,
      restored: restored.current,
      canEarlier: canEarlierRef.current,
      fetchingOlder: fetchingOlderRef.current,
      olderError: olderErrorRef.current,
      scrollTop: el.scrollTop,
      clientHeight: el.clientHeight,
      autoChain: autoChainRef.current,
      autoTurns: autoTurnsRef.current,
      hasPendingJump: hasPendingJumpRef.current,
      desktop: isDesktop,
      follow: isFollow,
    });
    if (canRun) {
      earlierRef.current(false);
    } else if (
      paneActiveRef.current && !hold && loaded && restored.current && canEarlierRef.current
      && !fetchingOlderRef.current && !olderErrorRef.current && !hasPendingJumpRef.current
      && el.clientHeight > 0 && el.scrollTop <= topPx
      && isAutoLoadCapped(autoChainRef.current, autoTurnsRef.current, isDesktop)
    ) {
      setAutoCapped(true);
    }
  };

  const resolveTrimBounds = (el: HTMLDivElement): { trimBase: number; trimLimit: number } => {
    if (desktopRef.current) {
      return { trimBase: FEED_WINDOW, trimLimit: FEED_WINDOW + TRIM_MARGIN_DESKTOP };
    }
    if (initWinRef.current === 0 && groupsLenRef.current > FEED_WINDOW_PHONE) {
      initWinRef.current = computePhoneInitialWindow({
        groups: groupsRef.current,
        baseWin: FEED_WINDOW_PHONE,
        clientHeight: el.clientHeight,
        ctx: feedRowCtxRef.current,
      });
    }
    const trimBase: number = Math.max(FEED_WINDOW_PHONE, initWinRef.current);
    return { trimBase, trimLimit: trimBase + TRIM_MARGIN_PHONE };
  };
  const scheduleTrimCheckRef = useRef<() => void>(() => undefined);
  scheduleTrimCheckRef.current = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    const dist: number = F.distance({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });
    const { trimBase, trimLimit } = resolveTrimBounds(el);
    const canTrim: boolean = shouldTrimFeedWindow({
      paneActive: paneActiveRef.current,
      hold,
      loaded,
      restored: restored.current,
      fetchingOlder: fetchingOlderRef.current,
      hasPendingJump: hasPendingJumpRef.current,
      follow: fs.current.follow,
      homing: fs.current.homing,
      distanceToBottom: dist,
      groupsLen: groupsLenRef.current,
      start: startRef.current,
      baseWin: trimBase,
      trimAbove: trimLimit,
      lineIdx: lineIdxRef.current,
    });
    if (!canTrim) {
      cancelTrim();
      return;
    }
    if (trimTimerRef.current) return;
    const fire = (): void => {
      trimTimerRef.current = 0;
      const curEl: HTMLDivElement | null = box.current;
      if (!curEl || !paneActiveRef.current || curEl.closest('.kp-off')) return;
      // 计时从第一次滚动算起；你还按着或刚滚过就顺延到停稳满 TRIM_IDLE_MS
      const wait: number = trimWait(quietForRef.current(), TRIM_IDLE_MS);
      if (wait > 0) {
        trimTimerRef.current = window.setTimeout(fire, wait);
        return;
      }
      const curDist: number = F.distance({ top: curEl.scrollTop, height: curEl.scrollHeight, client: curEl.clientHeight });
      const curBounds = resolveTrimBounds(curEl);
      if (!shouldTrimFeedWindow({
        paneActive: paneActiveRef.current,
        hold,
        loaded,
        restored: restored.current,
        fetchingOlder: fetchingOlderRef.current,
        hasPendingJump: hasPendingJumpRef.current,
        follow: fs.current.follow,
        homing: fs.current.homing,
        distanceToBottom: curDist,
        groupsLen: groupsLenRef.current,
        start: startRef.current,
        baseWin: curBounds.trimBase,
        trimAbove: curBounds.trimLimit,
        lineIdx: lineIdxRef.current,
      })) return;
      // 按组数裁回基线可能裁得比续载区还矮（几十条动态折成一行），下一帧又自动扩回去：量过每组的上沿，留够高度才裁
      const next: number | null = trimStartByHeight({
        start: startRef.current,
        baseStart: computeFeedStart(groupsLenRef.current, curBounds.trimBase, lineIdxRef.current),
        tops: groupTops(curEl, groupsRef.current, topicKey),
        height: curEl.scrollHeight,
        client: curEl.clientHeight,
      });
      if (next === null) return;
      trimStickRef.current = true;
      setWin((w: number) => nextWin(w, { t: 'trim', len: groupsLenRef.current, start: next }));
    };
    trimTimerRef.current = window.setTimeout(fire, TRIM_IDLE_MS);
  };

  // 由 .feed 的 JSX onScroll 直接触发：首次取数失败点重试重挂 .feed 时自动跟随新节点，绝不丢滚动监听
  const onFeedScroll = useCallback((): void => {
    const root: HTMLDivElement | null = box.current;
    if (!root || !paneActiveRef.current || root.closest('.kp-off')) return;
    if (fetchingOlderRef.current) {
      cancelTrim();
      grow.current = root.scrollHeight - root.scrollTop;
      return;
    }
    const topPx: number = autoLoadTopPx(root.clientHeight, { desktop: desktopRef.current, follow: fs.current.follow });
    if (root.scrollTop > topPx) {
      // 只有你滚离了顶部才把续载计数清零：扩窗锚定、回底裁剪这些程序自己的滚动不算，不然 AUTO_CHAIN_MAX 护栏永远拦不住自己和自己来回拉
      if (autoChainRef.current > 0 && scrollCause.current === 'user') {
        autoChainRef.current = 0;
        autoTurnsRef.current = 0;
        setAutoCapped(false);
      }
      scheduleTrimCheckRef.current();
      return;
    }
    cancelTrim();
    checkAutoLoadRef.current();
  }, [box, cancelTrim, scrollCause]);

  // 内容撑不满一屏或一页回填后仍处于顶部触发区时，下一帧自动补续（受 AUTO_CHAIN_MAX 护栏保护）
  useEffect(() => {
    if (hold || !loaded || !canEarlier || fetchingOlder || olderError || !paneActive) return undefined;
    const id: number = window.requestAnimationFrame(() => checkAutoLoadRef.current());
    return () => window.cancelAnimationFrame(id);
  }, [hold, loaded, canEarlier, fetchingOlder, olderError, firstShown, groups.length, paneActive, doneSeqId]);
  useEffect(() => () => {
    if (hlTimer.current !== null) window.clearTimeout(hlTimer.current);
  }, []);
  useLayoutEffect(() => {
    // 第 0 帧只画问题卡（hold）时对话还没画：先不定位，也不记成定位过；hold 在依赖里，放开那一下再来
    if (wantSeq === null || hold || !loaded) return;
    const id: string = seqId;
    if (doneFor.current === id) return;
    const el: Element | null = targetSeq !== null ? findSeqElement(box.current, targetSeq, wantTopicKey) : null;
    // 不在画出来的那一段（末屏窗口化）：在更早的组里就把窗口放到它；还没取到就往前取到它，取到了再来
    const matchTurn = (t: TurnView): boolean => t.seq === targetSeq && (!wantTopicKey || t.topic_key === wantTopicKey);
    const gi: number = el || targetSeq === null ? -1 : groups.findIndex((g: Group) => g.owner.some(matchTurn) || (!!g.agent && matchTurn(g.agent)));
    const canFetchRoom: boolean = !!room && wantRawRoomSeq && older && !!roomTurns.length && roomFetchedFor.current !== id
      && !resolved?.loaded;
    const canFetchTopic: boolean = canFetchTopicForLocate({
      room: !!room,
      older,
      earliestSeq: turns.length ? turns[0].seq : null,
      wantSeq,
      fetchingFor: locateFetchingFor.current,
      stoppedFor: topicLocateStoppedFor.current,
      seqId: id,
    });
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: canFetchTopic || canFetchRoom });
    if (act === 'expand') {
      setWin((w: number) => nextWin(w, { t: 'locate', len: groups.length, gi }));
      return;
    }
    // 取到以后 turns/roomTurns 变了，这个 effect 再跑一次：那时它在更早的组里，按上一行把窗口放到它
    if (act === 'fetch') {
      if (locateFetchingFor.current === id) return;
      locateFetchingFor.current = id;
      const earliestBefore: number | null = turns.length ? turns[0].seq : null;
      const req: Promise<OlderLoadStatus> = room
        ? (() => {
            roomFetchedFor.current = id;
            return loadOlderRoom(qc, roomSpec ?? roomProject, { topicKey: fetchTopicKey, seq: resolved?.fetchSeq ?? wantSeq });
          })()
        : loadOlderTurns(qc, topicKey, wantSeq);
      void req
        .then((status: OlderLoadStatus) => {
          if (room) return;
          const curTurns: TurnView[] | undefined = qc.getQueryData<TurnsResponse>(turnsKey(topicKey))?.turns;
          const earliestAfter: number | null = curTurns?.length ? curTurns[0].seq : earliestBefore;
          if (shouldStopTopicLocateFetch(status, earliestBefore, earliestAfter)) {
            topicLocateStoppedFor.current = id;
            if (status === 'error') toast.message('那一轮历史记录暂未取到，可稍后再试');
          }
        })
        .finally(() => {
          if (locateFetchingFor.current === id) locateFetchingFor.current = '';
          setLocateFetchTick((n: number) => n + 1);
        });
      return;
    }
    if (act === 'none') {
      // 补拉还在路上时先等请求落定；确认找不到目标后立即记完成、放行顶部自动续载并清掉一次性深链参数
      if (locateFetchingFor.current === id) return;
      doneFor.current = id;
      hasPendingJumpRef.current = false;
      setDoneSeqId(id);
      const cleanUrl: string | null = searchParams.has('panel')
        ? stripOneShotSearchParams(location, ['seq', 'job', 'job_key'])
        : stripOneShotSearchParams(location, ['seq', 'turn', 'job', 'job_key']);
      if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
      return;
    }
    if (!isLocateTerminal(act) || !el || targetSeq === null) return;
    doneFor.current = id;
    hasPendingJumpRef.current = false;
    setDoneSeqId(id);
    // 长的一轮居中会把开头滚出去（看着像被上面的概览卡盖住）：比半屏高就从开头露出来
    const feed: Element | null | undefined = box.current;
    const tall: boolean = !!feed && el.getBoundingClientRect().height > feed.clientHeight / 2;
    el.scrollIntoView({ block: tall ? 'start' : 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    setHl({ seq: targetSeq, topicKey: wantTopicKey ?? undefined, key: targetTurnKey });
    if (hlTimer.current !== null) window.clearTimeout(hlTimer.current);
    hlTimer.current = window.setTimeout(() => {
      hlTimer.current = null;
      setHl(null);
    }, 3000);
    const cleanUrl: string | null = searchParams.has('panel')
      ? stripOneShotSearchParams(location, ['seq', 'job', 'job_key'])
      : stripOneShotSearchParams(location, ['seq', 'turn', 'job', 'job_key']);
    if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantSeq, targetSeq, loaded, turns, roomTurns, location.key, jump, start, hold, seqId, locateFetchTick]);

  // ?job= / ?job_key= 未命中本地缓存时：先为本次导航主动刷新一次实时数据（防止保活重入或 15s staleTime 缓存过早清掉参数），
  // 待本次实时请求落定后仍未命中再平滑忽略、静默清掉一次性参数
  useLayoutEffect(() => {
    if (!hasJobParam || !jobLocateId || wantSeq !== null || hold || !loaded || !paneActive) return;
    const doRefresh = refreshForLocateRef.current;
    if (doRefresh && jobSettledFor.current !== jobLocateId) {
      if (jobRefetchedFor.current === jobLocateId) return;
      jobRefetchedFor.current = jobLocateId;
      const id: string = jobLocateId;
      void Promise.resolve(doRefresh())
        .catch(() => undefined)
        .finally(() => {
          jobSettledFor.current = id;
          setLocateFetchTick((n: number) => n + 1);
        });
      return;
    }
    const cleanUrl: string | null = stripOneShotSearchParams(location, ['job', 'job_key']);
    if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
  }, [hasJobParam, jobLocateId, wantSeq, hold, loaded, paneActive, location, locateFetchTick]);

  // 链接里的 ?collab=：滚到那次协作的往返（或回执），先展开所在动态组与协作块，消费后静默清掉参数并保留本地高亮态
  const urlCollab: string | null = new URLSearchParams(location.search).get('collab');
  const [consumedCollab, setConsumedCollab] = useState<string | null>(null);
  useEffect(() => {
    setConsumedCollab(null);
  }, [topicKey]);
  const focusCollab: string | null = urlCollab ?? consumedCollab;
  const collabFor = useRef<string>('');
  useLayoutEffect(() => {
    // 同 ?seq=：hold 那一帧不定位、不记成定位过，hold 在依赖里
    if (!urlCollab || hold || !loaded) return;
    const id = `${location.key}:${urlCollab}`;
    if (collabFor.current === id) return;
    const el: Element | null | undefined = box.current?.querySelector(`[data-collab="${CSS.escape(urlCollab)}"]`);
    const gi: number = el ? -1 : groups.findIndex((g: Group) => (g.agent as RoomTurn | null)?.ref === urlCollab);
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: false });
    if (act === 'expand') {
      setWin((w: number) => nextWin(w, { t: 'locate', len: groups.length, gi }));
      return;
    }
    if (act === 'none') {
      collabFor.current = id;
      const cleanUrl: string | null = stripOneShotSearchParams(location, ['collab']);
      if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
      return;
    }
    if (act !== 'scroll' || !el) return;
    collabFor.current = id;
    setConsumedCollab(urlCollab);
    el.scrollIntoView({ block: 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    const cleanUrl: string | null = stripOneShotSearchParams(location, ['collab']);
    if (cleanUrl) paneNavRef.current(cleanUrl, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [urlCollab, loaded, groups, location.key, start, hold]);
  return { start, shown, canEarlier, olderSeen: olderSeenRef.current.seen, retryOlder, fetchingOlder, olderError, autoCapped, setJump, focusCollab, pendingTarget, onFeedScroll };
}
