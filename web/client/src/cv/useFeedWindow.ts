import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { TurnView } from '@shared/api.interface';
import type { QueryClient } from '@tanstack/react-query';
import type { Location } from 'react-router-dom';
import { loadOlderRoom, loadOlderTurns } from '@client/src/hooks/use-workbench';
import { getFeedWin, setFeedWin } from '@client/src/lib/conv-store';
import * as F from './scrollFollow';
import * as U from './unread';
import { resolveRoomSeqTarget, type RoomTurn } from './room';
import { locateAction, type LocateAction } from './topicSlot';
import type { Group } from './collab';


/** 先画最后这么多组（一组是你说的几句加一条回答），往上翻到顶再一段段挂上更早的（T1081 末屏窗口化：长对话、大厅不再一次全画）；
 *  加载过的都在内存里，挂上不用再取。服务端认 K2/K3 分页时首屏本来就只有 30 轮、40 条，更早的往上翻再取。
 *  T1081 三期：电脑、手机都先画 8 组（以前电脑 40、手机 16；实测手机进大厅、再次去回答就绪各快约 300 毫秒，电脑冷启进大厅快约 400 毫秒）。
 *  ?seq=、协作定位、刻度栏、未读分界线要的那一组不在窗口里时照旧展开到它 */
const FEED_WINDOW = 8;
const FEED_WINDOW_PHONE = 8;
/** 手机打开时第一帧只画最后这么多组（加问题面板、输入框），下一帧再扩到 FEED_WINDOW_PHONE（T1081 二期：看板“去回答”点下去那一帧少画几组 Markdown） */
const FEED_WINDOW_PHONE_FIRST = 4;
/** 电脑第一帧画最后这么多组，下一帧扩到 FEED_WINDOW */
const FEED_WINDOW_FIRST = 8;
const FEED_STEP = 30;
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
 * 对话的末屏窗口（从 Conversation.tsx 搬出来，T1171）：只画最后几组、往上翻再挂上更早的一段（更早的没取过就按 K2/K3 分段取），
 * 以及按 ?seq=、?turn=、刻度栏、?collab= 定位到那一轮（不在窗口里就先把窗口放到它）。
 */
export function useFeedWindow({ topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, older, qc, box, fs, userAt, hold, loaded, paneActive, turns, location, syncLatest, setHl }: {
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
  userAt: React.MutableRefObject<number>;
  hold: boolean;
  loaded: boolean;
  paneActive: boolean;
  turns: TurnView[];
  location: Location;
  syncLatest: () => void;
  setHl: (target: HlTarget | null) => void;
}) {
  // -- 末屏窗口化（T1081）：只画最后 win 组，往上翻到顶再挂上更早的一段（更早的没取过就按 K2/K3 分段取）----------------------
  const saved: number | undefined = getFeedWin(topicKey);
  const [win, setWinState] = useState<number>(() => saved ?? (desktop ? FEED_WINDOW_FIRST : FEED_WINDOW_PHONE_FIRST));
  // 第一帧画得少，画完下一帧扩到电脑 40 组、手机 16 组（记过窗口的话题照记下的画）
  useEffect(() => {
    if (saved !== undefined) return undefined;
    const id: number = window.requestAnimationFrame(() => setWinState((w: number) => Math.max(w, desktop ? FEED_WINDOW : FEED_WINDOW_PHONE)));
    return () => window.cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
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
  const [fetchingOlder, setFetchingOlder] = useState<boolean>(false);
  const earlier = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (start > 0) {
      // 内容马上在上面长出来：记下离底多远，画完放回去；窗口至少要越过现在的起点（未读分界线钉住的起点也算）
      if (el) grow.current = el.scrollHeight - el.scrollTop;
      setWin((w: number) => Math.max(w, groups.length - start) + FEED_STEP);
      return;
    }
    if (!older || fetchingOlder) return;
    setFetchingOlder(true);
    void (room ? loadOlderRoom(qc, roomProject) : loadOlderTurns(qc, topicKey)).then((got: boolean) => {
      // 取到了才记离底多远（数据进缓存后下一次画才长出来），再放大窗口把它们画上
      const e: HTMLDivElement | null = box.current;
      if (got && e) {
        grow.current = e.scrollHeight - e.scrollTop;
        setWin((w: number) => Math.max(w, groups.length) + FEED_STEP);
      }
    }).finally(() => {
      setFetchingOlder(false);
      // 没长出来（取空了、失败了）就别留着，免得以后哪次重排时拽一下
      window.setTimeout(() => {
        grow.current = null;
      }, 1500);
    });
  };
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
    el.scrollTop = el.scrollHeight - grow.current;
    fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    grow.current = null;
  }, [firstShown]);
  // 往上翻到顶附近自动挂上更早的（你自己在滚才算：手机话题页打开时本来就停在顶上看总览，不自动展开）
  const olderRef = useRef<HTMLDivElement>(null);
  // 首屏 8 组撑不满一屏（回答都短、大厅长回答收短以后）：下一帧再多挂一段，直到撑满或没有更早的，上面不留空（T1081 三期）。
  // 只在露着时量：藏在保活池里（content-visibility:hidden）量出来是 0，会一段段把整个对话都挂上
  useEffect(() => {
    if (hold || !loaded || start <= 0 || !paneActive) return undefined;
    const id: number = window.requestAnimationFrame(() => {
      const el: HTMLDivElement | null = box.current;
      if (el && el.clientHeight > 0 && !el.closest('.kp-off') && el.scrollHeight <= el.clientHeight + 4) setWin((w: number) => Math.max(w, groups.length - start) + FEED_WINDOW_FIRST);
    });
    return () => window.cancelAnimationFrame(id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hold, loaded, start, groups.length, paneActive]);
  const earlierRef = useRef<() => void>(earlier);
  earlierRef.current = earlier;
  const paneActiveRef = useRef<boolean>(paneActive);
  paneActiveRef.current = paneActive;
  useEffect(() => {
    if (!paneActive) return undefined;
    const el: HTMLDivElement | null = olderRef.current;
    const root: HTMLDivElement | null = box.current;
    if (!el || !root || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver((es: IntersectionObserverEntry[]) => {
      if (!paneActiveRef.current || root.closest('.kp-off')) return;
      if (es.some((e: IntersectionObserverEntry) => e.isIntersecting) && Date.now() - userAt.current < 1500) earlierRef.current();
    }, { root, rootMargin: '200px 0px 0px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [canEarlier, firstShown, paneActive]);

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
  return { start, shown, canEarlier, earlier, fetchingOlder, olderRef, setJump, focusCollab, pendingTarget };
}
