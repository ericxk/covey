import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { TurnView } from '@shared/api.interface';
import type { QueryClient } from '@tanstack/react-query';
import type { Location } from 'react-router-dom';
import { ROOM_PAGE, ROOM_PAGE_PHONE, TURNS_PAGE, TURNS_PAGE_PHONE } from '@client/src/api/workbench';
import { loadOlderRoom, loadOlderTurns, type OlderLoadStatus } from '@client/src/hooks/use-workbench';
import { getFeedWin, setFeedWin } from '@client/src/lib/conv-store';
import * as F from './scrollFollow';
import * as U from './unread';
import { resolveRoomSeqTarget, type RoomTurn } from './room';
import { AUTO_CHAIN_MAX, AUTO_LOAD_TOP_PX, locateAction, shouldAutoLoadOlder, type LocateAction } from './topicSlot';
import type { Group } from './collab';


/** 末屏窗口化：首帧轻绘少量组，下一帧桌面扩到 24 组（手机保持 8 组轻量），往上滚近顶部自动续载并锚定阅读位置。
 *  ?seq=、协作定位、刻度栏、未读分界线要的那一组不在窗口里时照旧展开到它 */
export const FEED_WINDOW = 24;
export const FEED_WINDOW_PHONE = 8;
/** 手机打开时第一帧只画最后这么多组（加问题面板、输入框），下一帧再扩到 FEED_WINDOW_PHONE */
const FEED_WINDOW_PHONE_FIRST = 4;
/** 电脑第一帧画最后这么多组，下一帧扩到 FEED_WINDOW */
const FEED_WINDOW_FIRST = 8;
const FEED_STEP = 100;
const FEED_STEP_PHONE = 40;
export { AUTO_CHAIN_MAX, AUTO_LOAD_TOP_PX, shouldAutoLoadOlder };
/** 一组的稳定 key（分组每次重算都是新对象，按它找回上一次的同一组） */
export const groupKey = (g: Group): string => (g.agent ? g.agent.key : `o:${g.owner[0]?.key ?? ''}`);

export interface HlTarget {
  seq: number;
  topicKey?: string;
}

/** 高亮判定：大厅/负责人页混排多说话人时同时校验 topic_key，单话题页按 seq 匹配 */
export function isHlMatch(hl: HlTarget | null, turn: { seq: number; topic_key?: string }): boolean {
  if (!hl || hl.seq !== turn.seq) return false;
  return !hl.topicKey || turn.topic_key === hl.topicKey;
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
 * 对话的末屏窗口：首帧轻绘下一帧扩窗、滚近顶部约 280px 自动续载更早对话并稳稳锚定阅读位置，
 * 以及按 ?seq=、?turn=、刻度栏、?collab= 定位到那一轮（不在窗口里就先把窗口放到它）。
 */
export function useFeedWindow({ topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, older, qc, box, fs, restored, hold, loaded, paneActive, turns, location, syncLatest, setHl }: {
  topicKey: string;
  desktop: boolean;
  groups: Group[];
  hall: boolean;
  anchor: U.ReadMark | null;
  roomTurns: RoomTurn[];
  room: { lead?: { key: string; project: string } } | undefined;
  roomProject: string | null;
  /** 服务端说还有更早的（K2/K3 的 has_more） */
  older: boolean;
  qc: QueryClient;
  box: React.RefObject<HTMLDivElement>;
  fs: React.MutableRefObject<F.Follow>;
  restored: React.MutableRefObject<boolean>;
  hold: boolean;
  loaded: boolean;
  paneActive: boolean;
  turns: TurnView[];
  location: Location;
  syncLatest: () => void;
  setHl: (target: HlTarget | null) => void;
}) {
  // -- 末屏窗口化：首帧轻绘，下一帧扩窗到电脑 24 组 / 手机 8 组，往上滚近顶部自动续载并锚定阅读位置 ----------------------
  const saved: number | undefined = getFeedWin(topicKey);
  const [win, setWinState] = useState<number>(() => saved ?? (desktop ? FEED_WINDOW_FIRST : FEED_WINDOW_PHONE_FIRST));
  const setWin = (f: number | ((w: number) => number)): void => setWinState((w: number) => {
    const n: number = typeof f === 'function' ? f(w) : f;
    setFeedWin(topicKey, n);
    return n;
  });
  // 大厅第一次进来停在未读分界线上：分界线所在的那组要在窗口里
  const lineIdx: number = hall && anchor ? groups.findIndex((g: Group) => g.agent?.key === (roomTurns[U.lineBefore(roomTurns, anchor)]?.key ?? '')) : -1;
  const start: number = Math.max(0, Math.min(groups.length - win, lineIdx >= 0 ? lineIdx - 2 : Infinity));
  const shown: Group[] = useMemo(() => (start ? groups.slice(start) : groups), [groups, start]);
  const canEarlier: boolean = start > 0 || older;
  /** 往上挂一段时记下离底部多远，挂上以后放回去（内容只在上面长，眼前的不动） */
  const grow = useRef<number | null>(null);
  const startRef = useRef<number>(start);
  startRef.current = start;
  const groupsLenRef = useRef<number>(groups.length);
  groupsLenRef.current = groups.length;
  const canEarlierRef = useRef<boolean>(canEarlier);
  canEarlierRef.current = canEarlier;
  const [fetchingOlder, setFetchingOlder] = useState<boolean>(false);
  const [olderError, setOlderError] = useState<boolean>(false);
  const [autoCapped, setAutoCapped] = useState<boolean>(false);
  const fetchingOlderRef = useRef<boolean>(false);
  const olderErrorRef = useRef<boolean>(false);
  const autoChainRef = useRef<number>(0);

  useEffect(() => {
    setOlderError(false);
    olderErrorRef.current = false;
    setAutoCapped(false);
    autoChainRef.current = 0;
  }, [topicKey]);

  // 第一帧轻绘，画完下一帧桌面扩到 24 组、手机扩到 8 组（记过窗口的话题照记下的画）；已有内容在屏时先记离底距离防跳滚
  useEffect(() => {
    if (saved !== undefined) return undefined;
    const id: number = window.requestAnimationFrame(() => {
      const el: HTMLDivElement | null = box.current;
      const target: number = desktop ? FEED_WINDOW : FEED_WINDOW_PHONE;
      if (el && startRef.current > 0 && el.scrollHeight > 0 && !el.closest('.kp-off')) {
        grow.current = el.scrollHeight - el.scrollTop;
      }
      setWinState((w: number) => Math.max(w, target));
    });
    return () => window.cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const earlier = (manual = false): void => {
    const el: HTMLDivElement | null = box.current;
    const step: number = desktop ? FEED_STEP : FEED_STEP_PHONE;
    if (manual) {
      olderErrorRef.current = false;
      setOlderError(false);
      autoChainRef.current = 0;
      setAutoCapped(false);
    }
    if (start > 0) {
      // 内容马上在上面长出来：记下离底多远，画完放回去；窗口至少要越过现在的起点（未读分界线钉住的起点也算）
      if (el) grow.current = el.scrollHeight - el.scrollTop;
      if (!manual) autoChainRef.current += 1;
      setWin((w: number) => Math.max(w, groupsLenRef.current - start) + step);
      return;
    }
    if (!older || fetchingOlderRef.current) return;
    fetchingOlderRef.current = true;
    setFetchingOlder(true);
    olderErrorRef.current = false;
    setOlderError(false);
    if (!manual) autoChainRef.current += 1;
    // 在异步请求发出去之前先记离底距离，用户等待期间若继续滚由 scroll 监听实时刷新，确保回填当帧即稳稳锚定
    if (el) grow.current = el.scrollHeight - el.scrollTop;
    const req: Promise<OlderLoadStatus> = room
      ? loadOlderRoom(qc, roomProject, undefined, { limit: desktop ? ROOM_PAGE : ROOM_PAGE_PHONE })
      : loadOlderTurns(qc, topicKey, undefined, { limit: desktop ? TURNS_PAGE : TURNS_PAGE_PHONE });
    void req.then((status: OlderLoadStatus) => {
      if (status === 'error') {
        olderErrorRef.current = true;
        setOlderError(true);
        grow.current = null;
        return;
      }
      if (status === 'loaded') {
        const e: HTMLDivElement | null = box.current;
        if (e) grow.current = e.scrollHeight - e.scrollTop;
        setWin((w: number) => Math.max(w, groupsLenRef.current - startRef.current) + step);
      }
    }).finally(() => {
      fetchingOlderRef.current = false;
      setFetchingOlder(false);
      // 没长出来（取空了、失败了）就别留着，免得以后哪次重排时拽一下
      window.setTimeout(() => {
        if (!fetchingOlderRef.current) grow.current = null;
      }, 600);
    });
  };
  const retryOlder = (): void => earlier(true);
  // 你翻在上面看历史时新来了几组：窗口跟着变大，起点不动（不然最上面那组被卸掉，眼前的内容往上跳；首屏异步数据到达 prev===0 不算新消息）
  const lenWas = useRef<number>(groups.length);
  useLayoutEffect(() => {
    const prev: number = lenWas.current;
    const d: number = groups.length - prev;
    lenWas.current = groups.length;
    if (prev > 0 && d > 0 && start > 0 && !fs.current.follow) setWin((w: number) => w + d);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [groups.length]);
  const firstShown: string = shown[0] ? groupKey(shown[0]) : '';
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || grow.current === null) return;
    el.scrollTop = Math.max(0, el.scrollHeight - grow.current);
    fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    grow.current = null;
  }, [firstShown]);

  // 刻度导航（JumpRail）点的跳转：和链接里的 ?seq= 走同一条路（展开那一轮、滚过去、闪一下），不改地址；换了地址就以地址为准
  const [jump, setJump] = useState<{ seq: number; topicKey?: string; id: number; at: string } | null>(null);
  const jumpNow: boolean = !!jump && jump.at === location.key;
  const wantTarget: { seq: number; topicKey?: string; raw: boolean } | null = (() => {
    if (jump && jumpNow) return { seq: jump.seq, topicKey: jump.topicKey || (room ? topicKey : undefined), raw: false };
    const params = new URLSearchParams(location.search);
    const turnKey: string | null = params.get('turn');
    if (turnKey) {
      const hit: TurnView | undefined = turns.find((t: TurnView) => t.key === turnKey);
      if (hit) return { seq: hit.seq, topicKey: room ? (hit.topic_key || topicKey) : undefined, raw: false };
    }
    const v: string | null = params.get('seq');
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
  const [doneSeqId, setDoneSeqId] = useState<string>('');
  const pendingTarget: HlTarget | null = wantSeq !== null && !hold && loaded && targetSeq !== null && doneSeqId !== seqId
    ? { seq: targetSeq, topicKey: wantTopicKey ?? undefined }
    : null;
  const doneFor = useRef<string>('');
  const roomFetchedFor = useRef<string>('');
  const hlTimer = useRef<number | null>(null);
  const hasPendingJumpRef = useRef<boolean>(false);
  hasPendingJumpRef.current = wantSeq !== null && doneFor.current !== seqId;

  const earlierRef = useRef<(manual?: boolean) => void>(earlier);
  earlierRef.current = earlier;
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  const checkAutoLoadRef = useRef<() => void>(() => undefined);
  checkAutoLoadRef.current = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !paneActiveRef.current || el.closest('.kp-off')) return;
    if (grow.current !== null) return;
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
      hasPendingJump: hasPendingJumpRef.current,
    });
    if (canRun) {
      earlierRef.current(false);
    } else if (
      paneActiveRef.current && !hold && loaded && restored.current && canEarlierRef.current
      && !fetchingOlderRef.current && !olderErrorRef.current && !hasPendingJumpRef.current
      && el.clientHeight > 0 && el.scrollTop <= AUTO_LOAD_TOP_PX && autoChainRef.current >= AUTO_CHAIN_MAX
    ) {
      setAutoCapped(true);
    }
  };

  // 监听滚动距离顶部约 280px 内自动续载，去掉容易卡死的 1.5 秒 userAt 硬门控；异步加载期间实时刷新离底距离防跳滚
  useEffect(() => {
    if (!paneActive) return undefined;
    const root: HTMLDivElement | null = box.current;
    if (!root) return undefined;
    const onScroll = (): void => {
      if (!paneActiveRef.current || root.closest('.kp-off')) return;
      if (fetchingOlderRef.current) {
        grow.current = root.scrollHeight - root.scrollTop;
        return;
      }
      if (root.scrollTop > AUTO_LOAD_TOP_PX) {
        if (autoChainRef.current > 0) {
          autoChainRef.current = 0;
          setAutoCapped(false);
        }
        return;
      }
      checkAutoLoadRef.current();
    };
    root.addEventListener('scroll', onScroll, { passive: true });
    return () => root.removeEventListener('scroll', onScroll);
  }, [box, paneActive, topicKey]);

  // 内容撑不满一屏或一页回填后仍处于顶部触发区时，下一帧自动补续（受 AUTO_CHAIN_MAX 护栏保护）
  useEffect(() => {
    if (hold || !loaded || !canEarlier || fetchingOlder || olderError || !paneActive) return undefined;
    const id: number = window.requestAnimationFrame(() => checkAutoLoadRef.current());
    return () => window.cancelAnimationFrame(id);
  }, [hold, loaded, canEarlier, fetchingOlder, olderError, firstShown, groups.length, paneActive]);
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
    const canFetchTopic: boolean = !room && older && !!turns.length && wantSeq < turns[0].seq;
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: canFetchTopic || canFetchRoom });
    if (act === 'expand') setWin(groups.length - gi + 2);
    // 取到以后 turns/roomTurns 变了，这个 effect 再跑一次：那时它在更早的组里，按上一行把窗口放到它
    else if (act === 'fetch') {
      if (room) {
        roomFetchedFor.current = id;
        void loadOlderRoom(qc, roomProject, { topicKey: fetchTopicKey, seq: resolved?.fetchSeq ?? wantSeq });
      } else {
        void loadOlderTurns(qc, topicKey, wantSeq);
      }
    }
    if (act !== 'scroll' || !el || targetSeq === null) return;
    doneFor.current = id;
    setDoneSeqId(id);
    // 长的一轮居中会把开头滚出去（看着像被上面的概览卡盖住）：比半屏高就从开头露出来
    const feed: Element | null | undefined = box.current;
    const tall: boolean = !!feed && el.getBoundingClientRect().height > feed.clientHeight / 2;
    el.scrollIntoView({ block: tall ? 'start' : 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    setHl({ seq: targetSeq, topicKey: wantTopicKey ?? undefined });
    if (hlTimer.current !== null) window.clearTimeout(hlTimer.current);
    hlTimer.current = window.setTimeout(() => {
      hlTimer.current = null;
      setHl(null);
    }, 3000);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantSeq, targetSeq, loaded, turns, roomTurns, location.key, jump, start, hold, seqId]);

  // 链接里的 ?collab=：滚到那次协作的往返（或回执），先展开所在动态组与协作块，再在同一提交后滚过去
  const focusCollab: string | null = new URLSearchParams(location.search).get('collab');
  const collabFor = useRef<string>('');
  useLayoutEffect(() => {
    // 同 ?seq=：hold 那一帧不定位、不记成定位过，hold 在依赖里
    if (!focusCollab || hold || !loaded) return;
    const id = `${location.key}:${focusCollab}`;
    if (collabFor.current === id) return;
    const el: Element | null | undefined = box.current?.querySelector(`[data-collab="${CSS.escape(focusCollab)}"]`);
    const gi: number = el ? -1 : groups.findIndex((g: Group) => (g.agent as RoomTurn | null)?.ref === focusCollab);
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: false });
    if (act === 'expand') setWin(groups.length - gi + 2);
    if (act !== 'scroll' || !el) return;
    collabFor.current = id;
    el.scrollIntoView({ block: 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusCollab, loaded, groups, location.key, start, hold]);
  return { start, shown, canEarlier, retryOlder, fetchingOlder, olderError, autoCapped, setJump, focusCollab, pendingTarget };
}
