import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { QuestionView, TurnView } from '@shared/api.interface';
import { perFrame } from '@client/src/lib/idle';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { getScroll, setScroll } from '@client/src/lib/conv-store';
import * as F from './scrollFollow';
import * as U from './unread';
import type { RoomTurn } from './room';
import { usePageVisible } from './ConvBits';


/** 跳到分界线时，它离滚动区上沿留多少（像素） */
const UNREAD_TOP = 48;

/**
 * 对话的滚动区（从 Conversation.tsx 搬出来，T1171）：跟随到底和总览收起（scrollFollow.ts）、打开时的定位、「回到最新」、
 * 大厅的未读位置和分界线（unread.ts），以及哪些滚动算你自己滚的（滚轮、触摸、按键、按下滚动条）。
 */
export function useFeedScroll({ topicKey, mode, desktop, hold, loaded, turns, question, running, room, butler, roomTurns, rq, errorNoData, onUserScroll }: {
  topicKey: string;
  mode: 'topic' | 'chat';
  desktop: boolean;
  hold: boolean;
  loaded: boolean;
  turns: TurnView[];
  question: QuestionView | null;
  running: boolean;
  room: { lead?: { key: string; project: string } } | undefined;
  butler: boolean;
  roomTurns: RoomTurn[];
  rq: { data?: unknown; isFetchedAfterMount: boolean };
  /** 取数出错、手上又没有数据（这时画的是“重试”，滚动区不在） */
  errorNoData: boolean;
  onUserScroll?: (down: boolean) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  // 跟随到底和总览收起的状态（scrollFollow.ts）；latest：要不要显示「回到最新」
  const fs = useRef<F.Follow>(F.start(true));
  const [latest, setLatest] = useState<boolean>(false);
  // 问题卡露在可视区里时「回到最新」不画（scrollFollow.ts questionInView）：窄屏话题页按钮会压住问题卡上沿
  const [askSeen, setAskSeen] = useState<boolean>(false);
  const restored = useRef<boolean>(false);
  const userAt = useRef<number>(0);
  // 大厅的未读位置（T992，cv/unread.ts）：只在大厅（不是专项页里的负责人对话）。read 是推到哪儿了，anchor 是分界线认的位置（回到这一页、切回标签页时取 read，之后留着不动）
  const hall: boolean = !!room && !room.lead && butler;
  const [read, setRead] = useState<U.ReadMark | null>(() => (hall ? U.loadMark() : null));
  const [anchor, setAnchor] = useState<U.ReadMark | null>(read);
  const [lineBelow, setLineBelow] = useState<boolean>(false);
  const readRef = useRef<U.ReadMark | null>(read);
  readRef.current = read;
  // 保活池里藏起来（切到别的底栏页）也算“没在看”：已读不往前推，回来时照“离开一阵再回来”画分界线（T1081）
  const paneActive: boolean = usePaneActive();
  const visible: boolean = usePageVisible() && paneActive;

  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !loaded || restored.current || hold) return;
    restored.current = true;
    const s = getScroll(topicKey);
    if (s && !s.bottom) {
      el.scrollTop = s.top;
      fs.current = F.start(false, el.scrollTop);
    } else if (mode === 'topic' && !desktop) {
      // 手机：先看总览和最近几轮
      el.scrollTop = 0;
      fs.current = F.start(el.scrollHeight - el.clientHeight < F.NEAR_BOTTOM, 0);
    } else {
      el.scrollTop = el.scrollHeight;
      fs.current = F.start(true, el.scrollTop);
      landOnUnread(el);
    }
    // 打开时的定位是程序的：它的滚动事件不算你滚的（还在 0 就不会有滚动事件）
    if (el.scrollTop > 0) fs.current = { ...fs.current, ownTop: el.scrollTop, lastTop: el.scrollTop };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, topicKey, hold]);

  // 刚发出的气泡在 PendingList 里，它一长高 ResizeObserver 就会贴底，这里不用再看它
  const lastTurn = turns[turns.length - 1];
  const signal = `${turns.length}:${lastTurn?.body.length ?? 0}:${lastTurn?.total_steps ?? lastTurn?.steps?.length ?? 0}:${question?.token ?? ''}:${question?.state ?? ''}:${running}`;
  // 跟随时贴底：程序自己的滚动记进 ownTop，不当成你往下滚（T603：被当成往下滚会收起总览，滚动区随之滚不动）
  const pull = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el || !restored.current || !fs.current.follow) return;
    const before: number = el.scrollTop;
    el.scrollTop = el.scrollHeight;
    fs.current = F.pulled(fs.current, before, el.scrollTop);
  };
  const metrics = (el: HTMLElement): F.Metrics => ({ top: el.scrollTop, height: el.scrollHeight, client: el.clientHeight });
  const syncLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    setLatest(F.showLatest(fs.current, metrics(el)));
    const panel: HTMLElement | null = el.querySelector<HTMLElement>('#a-question');
    setAskSeen(F.questionInView(panel ? panel.getBoundingClientRect() : null, el.getBoundingClientRect()));
    if (hall) {
      // 分界线（第一条未读）还在可视区下面：浮动按钮写“↓ N 条未读”，点了滚过去
      const ln: Element | null = el.querySelector('[data-unread-line]');
      setLineBelow(!!ln && ln.getBoundingClientRect().top > el.getBoundingClientRect().bottom - 8);
    }
  };
  // 滚动、触摸移动时按帧合并（T1081）：以前每个 scroll、touchmove 事件都 querySelector 加几次 getBoundingClientRect 再 setState
  const syncRef = useRef<() => void>(syncLatest);
  syncRef.current = syncLatest;
  const syncLater = useMemo(() => perFrame(() => syncRef.current()), []);
  useEffect(() => () => syncLater.cancel(), [syncLater]);
  /** 分界线在滚动区里的位置（scrollTop 的坐标）；没有线是 null */
  const linePos = (el: HTMLElement): number | null => {
    const ln: Element | null = el.querySelector('[data-unread-line]');
    return ln ? ln.getBoundingClientRect().top - el.getBoundingClientRect().top + el.scrollTop : null;
  };
  /** 打开大厅时未读攒得比一屏还多：停在分界线上（不贴底、不算读过），不然落在最后一屏，前面的没读就被当成读完了 */
  const landOnUnread = (el: HTMLElement): boolean => {
    if (!hall) return false;
    const at: number | null = linePos(el);
    if (at === null || el.scrollHeight - at <= el.clientHeight) return false;
    el.scrollTop = Math.max(0, at - UNREAD_TOP);
    fs.current = { ...F.start(false, el.scrollTop), ownTop: el.scrollTop };
    return true;
  };
  useLayoutEffect(() => {
    pull();
    syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signal]);

  // -- 大厅的未读位置（cv/unread.ts） ----------------------------------------------------------------------
  const unread: U.Unread = useMemo(() => (hall ? U.unreadOf(roomTurns, read) : { first: -1, n: 0 }), [hall, roomTurns, read]);
  const commitRead = (m: U.ReadMark | null): void => {
    const next: U.ReadMark | null = U.advance(readRef.current, m);
    if (!next || U.sameMark(next, readRef.current)) return;
    readRef.current = next;
    setRead(next);
    U.saveMark(next);
  };
  // 在看着、滚在底部：读到最新（第一次来：直接记到最新，没有分界线）。停在分界线上、你往上翻着看历史时不推，新来的也不打扰
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!hall || !rq.data || !el || !restored.current || !visible) return;
    const last: U.ReadMark | null = U.latestMark(roomTurns);
    if (last && (!readRef.current || !F.showLatest(fs.current, metrics(el)))) commitRead(last);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hall, rq.data, roomTurns, latest, visible]);
  // 离开一阵（切走标签页）再回来：这期间来的第一条未读前画分界线。回来后几秒内数据才取到，所以回来后 15 秒内认
  const wasHidden = useRef<boolean>(false);
  const hiddenMark = useRef<U.ReadMark | null>(null);
  const back = useRef<{ mark: U.ReadMark | null; at: number } | null>(null);
  useEffect(() => {
    if (!hall) return;
    if (!visible) {
      wasHidden.current = true;
      hiddenMark.current = readRef.current;
    } else if (wasHidden.current) {
      wasHidden.current = false;
      back.current = { mark: hiddenMark.current, at: Date.now() };
    }
  }, [hall, visible]);
  useEffect(() => {
    const b = back.current;
    if (!hall || !b || Date.now() - b.at > 15000 || !visible) return;
    if (U.unreadOf(roomTurns, b.mark).n > 0) {
      back.current = null;
      setAnchor(b.mark);
    }
  }, [hall, roomTurns, visible]);
  // 你滚在上面看历史、新来了没读的：分界线挪到它们前面（已读位置没动）
  useEffect(() => {
    if (hall && latest && unread.n > 0) setAnchor((cur: U.ReadMark | null) => (U.sameMark(cur, read) ? cur : read));
  }, [hall, latest, unread.n, read]);
  // 从保活池里露出来（数据解冻）：分界线放回离开时读到的位置（同以前卸载后再进来：分界线从存下的已读位置起）
  const activeWas = useRef<boolean>(paneActive);
  useEffect(() => {
    if (hall && paneActive && !activeWas.current) setAnchor(readRef.current);
    activeWas.current = paneActive;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paneActive]);
  const lineKey: string | null = hall ? (roomTurns[U.lineBefore(roomTurns, anchor)]?.key ?? null) : null;
  const stage: U.Stage = hall ? U.stageOf(latest, unread.n, lineBelow) : latest ? 'latest' : 'none';
  // 打开时（或刚取回新数据时）攒下的未读比一屏多：数据一到、你还没动，就停到分界线上
  const landed = useRef<boolean>(false);
  useLayoutEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!hall || landed.current || !rq.isFetchedAfterMount || !restored.current || !el) return;
    landed.current = true;
    if (userAt.current === 0 && fs.current.follow && landOnUnread(el)) syncLatest();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hall, rq.isFetchedAfterMount, loaded]);
  // 滚动区或内容的高度变了（图片载入、总览收起展开、展开一轮）：跟随时贴底；刚点过里面的东西就不拉，不在底部附近就停止跟随
  const clickAt = useRef<number>(0);
  useEffect(() => {
    const el: HTMLDivElement | null = box.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      if (Date.now() - clickAt.current < 1000) fs.current = F.clickedResize(fs.current, metrics(el));
      else pull();
      syncLatest();
    });
    ro.observe(el);
    const col: Element | null = el.firstElementChild;
    if (col) ro.observe(col);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loaded, errorNoData]);

  // 你的滚动：最近 800ms 里有滚轮、触摸、按键或按下（滚动条），才算你滚的；程序自己的滚动由 ownTop 认出来
  const touchY = useRef<number | null>(null);
  const apply = (st: F.Step): void => {
    fs.current = st.s;
    if (st.overview && onUserScroll) onUserScroll(st.overview === 'compact');
    syncLater();
  };
  const touched = (): void => {
    userAt.current = Date.now();
  };
  const towards = (dir: 'up' | 'down'): void => {
    const el: HTMLDivElement | null = box.current;
    touched();
    if (el) apply(F.intent(fs.current, dir, metrics(el)));
  };
  const onWheel = (e: React.WheelEvent): void => {
    if (e.deltaY < 0) towards('up');
    else if (e.deltaY > 0) towards('down');
    else touched();
  };
  const onTouchStart = (e: React.TouchEvent): void => {
    touched();
    touchY.current = e.touches[0]?.clientY ?? null;
  };
  const onTouchMove = (e: React.TouchEvent): void => {
    const y: number | undefined = e.touches[0]?.clientY;
    if (touchY.current === null || y === undefined) return touched();
    // 手指往下拖是往上看
    if (Math.abs(y - touchY.current) > 4) towards(y > touchY.current ? 'up' : 'down');
    touchY.current = y;
  };
  const onKeyDown = (e: React.KeyboardEvent): void => {
    const t = e.target as HTMLElement;
    if (t.closest('input, textarea, select, [contenteditable="true"]')) return;
    const dir = F.keyDir(e.key, e.shiftKey);
    if (dir) towards(dir);
    else touched();
  };
  const onPointerDown = (): void => {
    touched();
    clickAt.current = Date.now();
  };
  const onScroll = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    apply(F.scrolled(fs.current, metrics(el), Date.now() - userAt.current < 800));
    const bottom: boolean = F.distance(metrics(el)) < F.NEAR_BOTTOM;
    setScroll(topicKey, { top: el.scrollTop, bottom });
  };
  const toUnread = (): void => {
    const el: HTMLDivElement | null = box.current;
    const at: number | null = el ? linePos(el) : null;
    if (!el || at === null) return toLatest();
    // 滚到第一条未读，不标已读（再点“回到最新”才读到最新）
    fs.current = F.unfollow(fs.current);
    const reduce: boolean = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollTo({ top: Math.max(0, at - UNREAD_TOP), behavior: reduce ? 'auto' : 'smooth' });
  };
  const toLatest = (): void => {
    const el: HTMLDivElement | null = box.current;
    if (!el) return;
    fs.current = F.home(fs.current);
    setLatest(false);
    const reduce: boolean = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    el.scrollTo({ top: el.scrollHeight, behavior: reduce ? 'auto' : 'smooth' });
  };
  return { box, fs, askSeen, userAt, hall, anchor, paneActive, syncLatest, unread, lineKey, stage, onScroll, onWheel, onTouchStart, onTouchMove, onKeyDown, onPointerDown, toUnread, toLatest };
}
