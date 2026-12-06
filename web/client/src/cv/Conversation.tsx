import React, { Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ArrowDown, ChevronRight } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, OutboxView, QueuedJobView, QuestionView, SnapshotProject, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useQueryClient } from '@tanstack/react-query';
import { newOpId, useRoomTurns, useSnapshot, useTurns, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { stableList } from '@client/src/lib/stable';
import { hasOlder, withTurnsConfig } from '../data/feedPage';
import { seenToken } from '../data/topicSeen';
import { sendQuiet } from './sendOp';
import { markSeenSent, getDraft, setDraft } from '@client/src/lib/conv-store';
import { ageMs, dateDividerLabel, dayKey, fmtDur, loadErrorText, shortWhen } from './format';
import { byMember, starterWords, topicAllows } from './groups';
import { Dot, useTick } from './ui';
import type { LaunchBox } from './launch';
import { Composer, type ComposerHandle } from './Composer';
import { queueEnterHint } from './composerText';
import { ConfigBar } from './ConfigBar';
import { composerWords, useQuestionForm } from './Question';
import { ctxLimitOk, harnessTitle, queuedWords, steerQueues } from './lib';
import {
  isFailedTurn,
  isLeadTopic,
  isOpenQuestion,
  isOutboxDone,
  isOutboxFailed,
  isRunningTurn,
  openQuestionKeys,
  resolveTopicRunning,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { FailBox, stopWords } from './Timeline';
import { opLine } from './opWords';
import { AgentTurn, ChatRound, OwnerBubble } from './chatTurn';
import { askBand } from './topicText';
import { JumpRail } from './JumpRail';
import { type Mark } from './jumpMarks';
import * as U from './unread';
import './images.css';
import './unread.css';
import './conversation-c.css';
import './m/conversation.css';
import { replyRefs, type ReplyRef } from './replyRef';
import { buildRoom, isHandoverReceipt, onlyButler, onlyLead, roomQuestion, speaker, type RoomTurn, type Speaker } from './room';
import { ProjectEvent, QuestionRow, RelayTurn, RoleAvatar, RouteWho, SelectionQuote, toQuestion } from './RoomBits';
import { CollabBlock, CollabReceipt } from './CollabBits';
import { pickQuestion } from './topicSlot';
import { groupTurns, knownKey, mentionInfo, receiptOf, roomCollabs, topicRows, type Group, type MentionInfo } from './collab';
import { UnreadLine, LivePill, ContextMeter, PendingList, QuestionSlot, chatMarks, usePageVisible } from './ConvBits';
import { QueuedBubbles } from './QueuedBubbles';
import { canDo } from './webOps';

import { useFeedScroll } from './useFeedScroll';
import { shouldShowAskJump, shouldShowLivePill } from './scrollFollow';
import { groupKey, isHlMatch, useFeedWindow, type HlTarget } from './useFeedWindow';
import { useConvRoute } from './useConvRoute';
import { runningTargetJobId, useConvStop } from './useConvStop';
import { scrollBehavior } from './scrollMotion';
import { WakeLine } from './WakeLine';
import { HandoverLine } from './HandoverLine';
import { TurnActionsCtx } from './AnswerFoot';
import type { ShareRound } from './shareFormat';

const ShareModalLazy = React.lazy(() => import('./ShareModal').then((m) => ({ default: m.ShareModal })));
const ForwardLeadModalLazy = React.lazy(() => import('./ForwardLeadModal').then((m) => ({ default: m.ForwardLeadModal })));
/** hold 时画的组（空） */
const NO_GROUPS: Group[] = [];
/** 对象的短编号（元素缓存的签名里认“是不是同一个对象”） */
const oids = new WeakMap<object, number>();
let oidNext = 1;
function oid(o: object | null | undefined): number {
  if (!o) return 0;
  let n: number | undefined = oids.get(o);
  if (!n) {
    n = oidNext;
    oidNext += 1;
    oids.set(o, n);
  }
  return n;
}

/** 没有协作时用同一个空数组（免得每次重算对话的分组） */
const NO_COLLABS: CollabView[] = [];
/** 没有排队消息时用同一个空数组 */
const NO_QUEUED: QueuedJobView[] = [];

/** 一个对话：话题、负责人、管家共用，都是聊天样式（T623：话题页不再有“第 N 轮”的行）。mode=topic 时回答的人是话题的 Harness，没做完的一轮带原因和按钮。 */
export const Conversation: React.FC<{
  topicKey: string;
  mode: 'topic' | 'chat';
  who?: string;
  placeholder: string;
  butler?: boolean;
  head?: React.ReactNode;
  /** 滚动区最上面的内容（手机话题页的总览） */
  lead?: React.ReactNode;
  /** 滚动区最下面的内容（手机与窄屏话题记忆，异步加载完成时不推动上方消息） */
  tail?: React.ReactNode;
  /** 输入框下面那行小字；不给就是上下文 */
  extra?: React.ReactNode;
  /** 话题页：输入框下沿的配置栏（换配置，v20） */
  config?: React.ReactNode;
  /** 用户自己往下滚（true）或滚回顶上（false）：话题页拿它收起、展开总览。程序滚动（打开时定位、新内容贴底）不算 */
  onUserScroll?: (down: boolean) => void;
  /** 大厅：输入框可以切到“开新话题” */
  launch?: LaunchBox | null;
  /** 管家页与负责人对话：管家、负责人和发到私聊的话题结论一条时间线；给 lead 时只看和这位负责人有关的部分；scope='butler' 时只看管家与独立话题 */
  room?: { lead?: { key: string; project: string }; scope?: 'all' | 'butler'; onShowAll?: () => void };
  /** 先只画问题卡和输入框（T1081 三期，话题页“去回答”第 0 帧）：对话和总览先不画，打开时的滚动定位也等它放开再做 */
  hold?: boolean;
  /** v61：网页上只能看的话题（群里的话题，ops 里没有 say）：不画输入框，画这一块；问题卡照样画，选项点不动 */
  readonly?: React.ReactNode;
  /** 手机页头 ⋯ 菜单触发「请人一起看」：每次递增在输入框末尾补 @ 拉起成员候选 */
  inviteSignal?: number;
}> = ({ topicKey, mode, who = '', placeholder, butler = false, head, lead, tail, extra, config, onUserScroll, launch, room, hold = false, readonly, inviteSignal = 0 }) => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  // 大厅不读管家自己的轮次（走 /api/room）：以前大厅开着时另外每 2 秒取一份管家的 200 轮（T1081）
  const tq = useTurns(topicKey, !room || !!room.lead);
  // 专项页的负责人对话取这个专项自己的那份（T1144）：以前和大厅共用最近 40 条再筛，专项安静一阵，最近 40 条里没有它的就只剩一行
  const roomProject: string | null = room?.lead?.project ?? null;
  const rq = useRoomTurns(!!room, roomProject, room ? (room.lead?.key ?? topicKey) : null);
  // 每次重算都给每一轮新建对象（{ ...turn, room_at }），按 key 找回上一次一样的那个（lib/stable.ts），没变的行不重画
  const prevRoom = useRef<RoomTurn[] | null>(null);
  const { roomTurns, hiddenByScope } = useMemo(() => {
    if (!room || !rq.data) return { roomTurns: [] as RoomTurn[], hiddenByScope: 0 };
    const who: string | null = rq.data.butler_key ?? snap?.butler_key ?? null;
    // v31：协作往返跟在发起它的那句话后面（cv/collab.ts roomCollabs）
    const all: RoomTurn[] = roomCollabs(buildRoom({ turns: rq.data.turns, outbox: rq.data.outbox, snap, butler: who, wakes: !!room.lead }), rq.data.collabs ?? NO_COLLABS, snap, who);
    const out: RoomTurn[] = room.lead
      ? onlyLead(all, room.lead.key, room.lead.project, snap, rq.data.butler_key ?? null)
      : room.scope === 'butler'
        ? onlyButler(all, who, snap)
        : all;
    const st: RoomTurn[] = stableList(prevRoom.current, out, (t: RoomTurn) => t.key, 3);
    prevRoom.current = st;
    return {
      roomTurns: st,
      hiddenByScope: !room.lead && room.scope === 'butler' ? Math.max(0, all.length - out.length) : 0,
    };
  }, [room, rq.data, snap]);
  // v31：这个对话认得的协作（大厅的、话题当汇总方或协助方的）
  const collabs: CollabView[] = (room ? rq.data?.collabs : tq.data?.collabs) ?? NO_COLLABS;
  const collabMap = useMemo(() => new Map<string, CollabView>(collabs.map((c: CollabView) => [c.key, c])), [collabs]);
  const butlerKey: string | null = rq.data?.butler_key ?? snap?.butler_key ?? null;
  // 专项页的负责人对话：负责人自己在等你的题照话题页画（T952，以前一律没有，只有从看板点进负责人才看得到）；大厅没有
  const roomAsk = room ? roomQuestion(!!room.lead, tq.data, rq.data?.outbox ?? []) : null;
  const data = room ? (rq.data ? { ...(tq.data ?? {}), turns: roomTurns as TurnView[], question: roomAsk?.question ?? null, outbox: rq.data.outbox } : undefined) : tq.data;
  const isPlaceholderData: boolean = room ? !rq.data : tq.isPlaceholderData;
  const isError: boolean = room ? rq.isError : tq.isError;
  const error: Error | null = room ? rq.error : tq.error;
  const refetch = room ? rq.refetch : tq.refetch;
  const location = useLocation();
  const [hl, setHl] = useState<HlTarget | null>(null);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [shareKey, setShareKey] = useState<string | null>(null);
  const [forwardKey, setForwardKey] = useState<string | null>(null);
  const [queueEditing, setQueueEditing] = useState<boolean>(false);
  useEffect(() => {
    setQueueEditing(false);
  }, [topicKey]);
  const turnActions = useMemo(() => ({
    onShare: (k: string) => setShareKey(k),
    onForward: (k: string) => setForwardKey(k),
  }), []);
  const qc = useQueryClient();
  const elCache = useRef<Map<string, React.ReactElement>>(new Map());
  const quoteFns = useRef<WeakMap<RoomTurn, () => void>>(new WeakMap());
  const actRef = useRef<{ quoteOf: (t: RoomTurn) => void }>({ quoteOf: () => undefined });

  // 精简快照里归档话题没有 config：退回轮次接口回的（feedPage.ts withTurnsConfig）
  const snapTopic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === topicKey);
  const fullTopic = tq.data?.topic;
  const topic: SnapshotTopic | undefined = useMemo(
    () => withTurnsConfig(snapTopic, fullTopic) ?? (fullTopic as SnapshotTopic | undefined),
    [snapTopic, fullTopic],
  );
  // 话题按 key 查（大厅每一行都要查它的话题：以前每行在 959 个话题里 find 一遍）
  const topicMap: Map<string, SnapshotTopic> = useMemo(() => new Map<string, SnapshotTopic>((snap?.topics ?? []).map((t: SnapshotTopic) => [t.key, t])), [snap?.topics]);
  const turns: TurnView[] = useMemo(() => (isPlaceholderData ? [] : (data?.turns ?? [])), [data, isPlaceholderData]);
  const outbox: OutboxView[] = data?.outbox ?? [];
  const maxSeq: number = turns.length ? turns[turns.length - 1].seq : 0;
  const hasRunningTurn: boolean = turns.some(isRunningTurn);
  // 话题页与专项负责人对话在轮次数据就绪后，running 一律以 turns 单源为准，避免滞后快照把刚结束的话题闪回“在做”
  const ownTurnsReady: boolean = !room
    ? (!!tq.data && !tq.isPlaceholderData)
    : room.lead
      ? (!!tq.data && !tq.isPlaceholderData)
      : false;
  const ownTurns: TurnView[] = !room
    ? turns
    : room.lead && ownTurnsReady
      ? (tq.data?.turns ?? [])
      : turns;
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  const topicView = topic ? selectTopicView(topic, { qKeys }) : null;
  const running: boolean = !room || room.lead
    ? resolveTopicRunning({ turnsReady: ownTurnsReady, turns: ownTurns, topicKey: room?.lead ? topicKey : undefined, snapTopic: topic, qKeys })
    : (hasRunningTurn || Boolean(topicView && (topicView.doing || topicView.stuck)));
  // 轮次还没取到（或是上一个话题的占位）时，问题先用快照里这个话题开着的那张（T1081 三期：“去回答”第 0 帧就能画问题卡、点答）
  const snapAsk: QuestionView | null = useMemo(
    () => (mode === 'topic' && !butler ? (snap?.questions.find((q: QuestionView) => q.topic_key === topicKey && isOpenQuestion(q)) ?? null) : null),
    [mode, butler, snap?.questions, topicKey],
  );
  // 第 0 帧只画问题卡时先用快照里的题（T1120 F4：冷启从本地恢复的轮次缓存里可能是答过的旧题或空的）
  const question: QuestionView | null = pickQuestion({ hold, turnsReady: !!data && !isPlaceholderData, fromTurns: data?.question, fromSnap: snapAsk });
  const loaded: boolean = !isPlaceholderData;
  const dataReady: boolean = !isPlaceholderData && (room ? rq.data !== undefined : tq.data !== undefined);
  const hasExplicitTarget: boolean = useMemo(() => {
    const params = new URLSearchParams(location.search);
    return params.has('seq') || params.has('turn') || params.has('collab');
  }, [location.search]);
  // 底部输入框写的字（有题在等时它就是回答）不放在这里（T1081）：草稿在 lib/composerStore.ts，输入框和问题面板各自订阅，
  // 打一个字不再整段对话重画；这里要用时现读（getDraft）
  const input = useRef<ComposerHandle>(null);
  const form = useQuestionForm(topicKey, butler ? null : question, roomAsk ? roomAsk.ops : outbox);
  const queuedJobs: QueuedJobView[] = tq.data && !tq.isPlaceholderData
    ? (tq.data.topic.queued_jobs ?? NO_QUEUED)
    : (topic?.queued_jobs ?? NO_QUEUED);
  const queuedTotal: number | undefined = tq.data && !tq.isPlaceholderData
    ? tq.data.topic.queued_total
    : topic?.queued_total;
  const showQueuedBubbles: boolean = !butler && (!room || !!room.lead);

  const { box, askSeen, liveCardSeen, userAt, hall, anchor, paneActive, fs, syncLatest, unread, lineKey, stage, onScroll: scrolled, onWheel, onTouchStart, onTouchMove, onKeyDown, onPointerDown, toUnread, toLatest } = useFeedScroll({
    topicKey, mode, desktop, hold, loaded, dataReady, hasExplicitTarget, turns, question, running, queuedCount: showQueuedBubbles ? queuedJobs.length : 0, room, butler, roomTurns, rq, errorNoData: isError && !data, onUserScroll,
  });
  const pageVisible: boolean = usePageVisible();
  const seenSig: string = topic ? seenToken(topic) : '';
  const topicUnread: boolean = Boolean(topicView?.unreadResult);
  useEffect(() => {
    if (butler || !paneActive || !pageVisible || !topicUnread || !topic || topic.kind !== 'topic' || !topicAllows(topic, 'seen')) return;
    if (!markSeenSent(topicKey, seenSig)) return;
    // 乐观更新：侧栏、看板马上记为看过，Covey 没办成再改回（sendOp.sendQuiet）
    sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: topicKey, payload: {} });
  }, [butler, paneActive, pageVisible, topicUnread, topic, seenSig, topicKey, qc]);

  // 分组：你说的几句 + 回答（cv/collab.ts groupTurns）。话题页先放进协作往返和协助方的回执（topicRows；没有协作时原样）
  const rows: TurnView[] = useMemo(() => (room ? turns : topicRows(turns, collabs, topicKey)), [room, turns, collabs, topicKey]);
  // 分组每次重算都是新对象：按 key 找回上一次一样的那组，没变的组（memo 的行组件）不重画
  const prevGroups = useRef<Group[] | null>(null);
  const groups: Group[] = useMemo(() => {
    const st: Group[] = stableList(prevGroups.current, groupTurns(rows), groupKey, 2);
    prevGroups.current = st;
    return st;
  }, [rows]);
  const replyMap: Map<string, ReplyRef> = useMemo(
    () => replyRefs(groups, room ? (t: TurnView) => t.topic_key ?? '' : () => topicKey),
    [groups, room, topicKey],
  );
  const older: boolean = room ? hasOlder(rq.data) : hasOlder(tq.data);
  const { start, shown, canEarlier, earlier, fetchingOlder, olderRef, setJump, focusCollab } = useFeedWindow({
    topicKey, desktop, groups, hall, anchor, roomTurns, room, roomProject, older, qc, box, fs, userAt, hold, loaded, paneActive, turns, location, syncLatest, setHl,
  });
  // 刻度：你说的每一句一条（data-seq 和那个气泡对上），话题页和管家、负责人一样。按取到的全部组算，不只画出来的那一段
  // （T1081 三期首屏只画 8 组，只算画出来的刻度栏就短了一大截或干脆不出来）；点到没画出来的那一轮，下面的跳转会把窗口放到它
  const marks: Mark[] = useMemo(() => (desktop && loaded ? chatMarks(groups) : []), [desktop, loaded, groups]);

  // 话题页回答的人：头像是话题自己的（T 号块，和侧栏、标题栏、大厅一样；负责人是专项头像，管家是管家头像，T756），
  // 名字是它跑的 Harness。原来按 Harness 画小图标，只认得 Codex，别的（agy、Pi……）都画成 Claude Code 的橙色星号
  const lastAgentSeq: number | null = [...groups].reverse().find((g: Group) => g.agent && g.agent.role !== 'event')?.agent?.seq ?? null;
  const topicWho: string = harnessTitle(topic) || 'Covey';
  const topicFace: { kind: 'butler' | 'lead' | 'topic'; avatar?: string; number?: number | null } = topic?.kind === 'butler'
    ? { kind: 'butler' }
    : isLeadTopic(topic)
      ? { kind: 'lead', avatar: snap?.projects.find((p: SnapshotProject) => p.key === topic?.project_key)?.avatar }
      : { kind: 'topic', number: topic?.number ?? null };
  // 不折叠
  const foldBelow: number = 0;

  // 有题在等时底部输入框就是回答，点名先放下（话题页）
  const asking = question && isOpenQuestion(question) ? question : null;
  const answering: boolean = !readonly && !butler && !!asking && asking.questions.length > 0 && !form.locked;
  const waiting: boolean = !!asking || Boolean(topicView?.waiting);
  // 当前话题正在运行的那一轮任务号：用于停止与补充发件校验，避免延迟送达误停或并入下一轮
  const liveJobId: string = useMemo(() => {
    if (room?.lead && tq.data && !tq.isPlaceholderData) {
      const own: string = runningTargetJobId(tq.data.turns, topicKey);
      if (own) return own;
    }
    return runningTargetJobId(turns, topicKey);
  }, [room?.lead, tq.data, tq.isPlaceholderData, turns, topicKey]);
  const steerTargetJobId: string = !butler && !answering && !(waiting && !isLeadTopic(topic)) && !steerQueues(topic, running)
    ? liveJobId
    : '';
  const { route, onText, putQuote, quoteOf, sel, setSel, focusComposer, replyCollab, onMouseUp, canQueue: routeCanQueue } = useConvRoute({
    room, topicKey, mode, butler, topic, answering, snap, butlerKey, collabs, collabMap, maxSeq, input, roomTurns, targetJobId: steerTargetJobId,
  });
  // 一滚动就收起“引用这段”（滚动本身怎么认在 useFeedScroll）
  const onScroll = (): void => {
    if (!box.current) return;
    if (sel) setSel(null);
    scrolled();
  };
  const turnTopic = (key: string): SnapshotTopic | undefined => snap?.topics.find((x: SnapshotTopic) => x.key === key);
  // 大厅、负责人对话：每个说话人自己最新的一轮回答（停住了才给按钮），和它现在是不是在做、等你
  const roomLast: Map<string, string> = useMemo(() => {
    const m = new Map<string, string>();
    if (room) for (const t of roomTurns) if (t.role !== 'owner' && t.role !== 'event' && !t.synth && t.topic_key) m.set(t.topic_key, t.key);
    return m;
  }, [room, roomTurns]);
  const busyTopic = (key: string): boolean => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (!t) return false;
    const tv = selectTopicView(t, { qKeys });
    return tv.doing || tv.stuck || tv.waiting;
  };

  // 能停的：在跑的一轮（大厅里管家在跑的也算，F-B2），和还在排队的（F-B7，T1253）；停止钮、锁和“正在停…”都是同一套
  const queuedNow: boolean = Boolean(topicView?.queued);
  const stoppable: boolean = running || queuedNow;
  const now: number = useTick(60000);
  const { stop, stopping, stopLabel, stopTitle } = useConvStop({ topicKey, room, turns, running: stoppable, outbox, topic, targetJobId: liveJobId });
  // 专项页里点开的成员话题也有配置栏（话题页由 TopicPage 给）：和话题页一样能换配置，并透传停止入口给运行中提示条
  const leadBusy: boolean = room?.lead
    ? (running || queuedNow)
    : (Boolean(topicView && (topicView.doing || topicView.stuck))
      || roomTurns.some((t: RoomTurn) => t.topic_key === topicKey && isRunningTurn(t)));
  const ownConfig: React.ReactNode = mode === 'topic' && !butler && topic?.kind === 'topic'
    ? <ConfigBar topic={topic} workspace={data?.topic.workspace ?? ''} busy={running || queuedNow} onStop={stoppable ? stop : undefined} stopping={stopping} stopLabel={stopLabel} />
    : room?.lead && !butler && isLeadTopic(topic)
      ? <ConfigBar topic={topic} workspace={tq.data?.topic.workspace ?? ''} busy={leadBusy} />
      : undefined;
  // 大厅里负责人停住的那一轮点「换个模型」（v36 how=switch）：这一页没有它的配置栏，就去它的专项页展开（?switch=1）。
  // 已经在这位负责人的对话里还打不开（设置里还没有模型目录），就照旧说去飞书（专项卡上的「换配置」）
  const nav = useNavigate();
  const leadSwitch = (key: string): (() => void) | undefined => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (room?.lead || !isLeadTopic(t) || !t?.project_key) return undefined;
    const to: string = `/projects/${encodeURIComponent(t.project_key)}/chat?switch=1`;
    return () => { void nav(to); };
  };

  const shareData = useMemo(() => {
    if (!shareKey && !forwardKey) return null;
    const allRounds: ShareRound[] = [];
    for (const g of groups) {
      const rt = g.agent as RoomTurn | null;
      if (rt?.synth || g.agent?.role === 'event') continue;
      if (!g.owner.length && !g.agent) continue;
      const roundWho: string = mode === 'topic'
        ? topicWho
        : room && rt
          ? speaker(rt, snap, butlerKey).name
          : (who || 'Covey');
      const key: string = g.agent?.key ?? g.owner[0]?.key ?? '';
      const seq: number = g.agent?.seq ?? g.owner[0]?.seq ?? 0;
      if (key) allRounds.push({ key, seq, who: roundWho, owner: g.owner, agent: g.agent });
    }
    const findRound = (k: string | null): ShareRound | null =>
      k ? (allRounds.find((r) => r.key === k || r.agent?.key === k || r.owner.some((o) => o.key === k)) ?? null) : null;
    const leadProj = room?.lead ? snap?.projects.find((p: SnapshotProject) => p.key === room.lead?.project) : undefined;
    const title: string = mode === 'topic'
      ? (topic?.title || (topic?.number ? `T${topic.number}` : ''))
      : leadProj
        ? leadProj.title
        : '管家大厅';
    const subtitle: string = mode === 'topic'
      ? [topic?.number ? `T${topic.number}` : '', topicWho].filter(Boolean).join(' · ')
      : leadProj
        ? '专项负责人对话'
        : 'Covey 大厅';
    return {
      allRounds,
      title,
      subtitle,
      shareRound: findRound(shareKey),
      forwardRound: findRound(forwardKey),
    };
  }, [shareKey, forwardKey, groups, mode, topicWho, room, snap, butlerKey, who, topic]);

  // 专项负责人待答问题（U5）：监测底部展开态 #a-question 是否已在滚动区可视范围内；
  // 首帧默认视为可视（页面自动贴底），仅当向上翻看历史离开问题卡后浮现顶部紧凑单行跳转条，避免双卡叠加遮挡与首屏跳动
  const askEl = useRef<HTMLDivElement>(null);
  const askMounted: boolean = !!question && (hold || (!!data && !isPlaceholderData));
  const [leadAskVisible, setLeadAskVisible] = useState<boolean>(true);
  const leadAskKey: string = room?.lead && asking ? `${topicKey}:${asking.token}` : '';
  useEffect(() => {
    setLeadAskVisible(true);
  }, [leadAskKey]);
  useEffect(() => {
    if (!room?.lead || !askMounted || hold || !paneActive) {
      setLeadAskVisible(true);
      return undefined;
    }
    const root: HTMLDivElement | null = box.current;
    const target: HTMLDivElement | null = askEl.current;
    if (!root || !target || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver(
      (entries: IntersectionObserverEntry[]) => {
        const entry: IntersectionObserverEntry | undefined = entries[entries.length - 1];
        if (!entry || root.clientHeight <= 0 || root.closest('.kp-off')) return;
        setLeadAskVisible(entry.isIntersecting);
      },
      { root, threshold: 0 },
    );
    io.observe(target);
    return () => io.disconnect();
  }, [room?.lead, askMounted, hold, paneActive, leadAskKey]);

  const prevInviteRef = useRef<number>(inviteSignal);
  useEffect(() => {
    if (inviteSignal <= prevInviteRef.current) return;
    prevInviteRef.current = inviteSignal;
    const curText: string = getDraft(topicKey);
    input.current?.insert(curText && !/\s$/u.test(curText) ? ' @' : '@');
  }, [inviteSignal, topicKey]);

  if (isError && !data) {
    return (
      <div className="conv" style={{ placeItems: 'center', display: 'grid', textAlign: 'center' }}>
        <div>
          <p style={{ color: 'var(--t2)', margin: '0 0 4px' }}>这个话题的对话没读到：{loadErrorText(error)}。</p>
          <p style={{ color: 'var(--t3)', margin: '0 0 10px' }}>话题本身照常在 Covey 里，点“重试”再读一次。</p>
          <button type="button" className="btn" onClick={() => refetch()}>重试</button>
        </div>
      </div>
    );
  }
  const recentOps: OutboxView[] = outbox
    .filter((o: OutboxView) => o.kind !== 'say' && o.kind !== 'seen' && o.kind !== 'steps_fetch' && o.kind !== 'share_doc' && o.kind !== 'queue_edit')
    .filter((o: OutboxView) => (isOutboxDone(o) ? (ageMs(o.created_at) ?? 0) < 60000 : isOutboxFailed(o) ? (ageMs(o.created_at) ?? 0) < 30 * 60000 : true))
    .slice(0, 3);
  // v62：在做、它的 Harness 收不了补充（actions 里没有 steer）时，说的话排到下一轮：占位和下面那行提示都明说（不静默当补充）
  const queued: { placeholder: string; hint: string } | null = !waiting && steerQueues(topic, running) ? queuedWords(topicWho, desktop) : null;
  // v72：普通话题与专项负责人支持 ⌘/Ctrl+Enter 排到下一轮（后端 >= v72 或当前已有排队消息时启用，兼容旧服务）
  const canQueueSend: boolean = ((webContract ?? 0) >= 72 || queuedJobs.length > 0) && !readonly && !answering && !(waiting && !isLeadTopic(topic))
    && !butler && (!room || !!room.lead) && topic?.kind !== 'butler' && routeCanQueue;
  const canQueueDelivery: boolean = canQueueSend && (running || queuedNow || queuedJobs.length > 0);
  // 运行中不支持插话的 Harness（如 Antigravity）：普通回车/发送同样排入队列，直接走 delivery='queue' 落进底部排队气泡
  const autoQueue: boolean = !readonly && !answering && !(waiting && !isLeadTopic(topic))
    && !butler && (!room || !!room.lead) && topic?.kind !== 'butler' && routeCanQueue && steerQueues(topic, running);
  const canQueueAction: boolean = canQueueSend && running && !waiting && !steerQueues(topic, running);
  const queueBubbleOn: boolean = showQueuedBubbles && (running || queuedNow || queuedJobs.length > 0);
  const canEditQueue: boolean = !readonly && topicAllows(topic, 'say') && canDo(webOps, 'queue_edit');
  const copyQueuedToComposer = (text: string): void => {
    if (input.current) input.current.setValue(text);
    else setDraft(topicKey, text);
    window.requestAnimationFrame(() => input.current?.focus());
  };
  // 有题在等、还没交时 answering 为真（上面算的）：底部输入框就是回答（和飞书一样，话题里的一句话就是这道题的回答；几道题时随回答一起发出）。
  // 占位字、提示和能不能交都跟着输入框里的字变：交给输入框自己按它的字算（wordsFor、canSubmitFor），这里不订阅草稿
  const answerFromComposer = (value: string): boolean => {
    if (form.complete(value)) {
      form.submit(value);
      return true;
    }
    // 几道题没答完：字留着，滚到面板、标出没答的题
    form.nudge();
    window.requestAnimationFrame(() => {
      const panel: HTMLElement | null = document.getElementById('a-question');
      (panel?.querySelector<HTMLElement>('[data-missing="1"]') ?? panel)?.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
    });
    if (form.missing) toast.message(`还差 ${form.missing} 题没答：答完，或写一句补充说明再提交`);
    return false;
  };

  // -- 行组件是 memo（chatTurn.tsx、RoomBits.tsx）：头像、失败块、交给谁、引用按钮按内容缓存成同一个对象，没变的行不重画 ----------
  const els = elCache.current;
  const keep = (sig: string, make: () => React.ReactElement): React.ReactElement => {
    let e: React.ReactElement | undefined = els.get(sig);
    if (!e) {
      if (els.size > 4000) els.clear();
      e = make();
      els.set(sig, e);
    }
    return e;
  };
  const faceEl = (f: { kind: 'butler' | 'lead' | 'topic'; avatar?: string; number?: number | null }): React.ReactElement =>
    keep(`av|${f.kind}|${f.avatar ?? ''}|${f.number ?? ''}`, () => <RoleAvatar who={{ kind: f.kind, avatar: f.avatar, number: f.number }} />);
  const quoteFn = (rt: RoomTurn): (() => void) => {
    let f: (() => void) | undefined = quoteFns.current.get(rt);
    if (!f) {
      f = () => actRef.current.quoteOf(rt);
      quoteFns.current.set(rt, f);
    }
    return f;
  };
  actRef.current = { quoteOf };
  const routeEl = (o: RoomTurn): React.ReactNode => {
    if (!o.route) return undefined;
    const v = o.routeView;
    const keys: string[] = v ? [...(v.integrator ? [v.integrator] : []), ...(v.helpers ?? []), ...v.to] : [];
    const sig: string = keys.map((k: string) => {
      const i: MentionInfo = mentionInfo(k, snap, butlerKey);
      return `${k}:${knownKey(k, snap, butlerKey) ? 1 : 0}:${i.kind}:${i.label}:${i.avatar ?? ''}:${i.number ?? ''}`;
    }).join(',');
    return keep(`rt|${oid(o)}|${butlerKey ?? ''}|${sig}`, () => <RouteWho t={o} snap={snap} butler={butlerKey} />);
  };

  const showAskJump: boolean = shouldShowAskJump({
    isLeadRoom: !!room?.lead,
    hasAsking: !!asking,
    hold,
    mounted: askMounted,
    questionVisible: typeof IntersectionObserver === 'undefined' ? askSeen : leadAskVisible,
  });

  const sceneCls: string = room ? ' conv-room' : mode === 'topic' ? ' conv-topic' : '';

  return (
    <TurnActionsCtx.Provider value={turnActions}>
    <div className={`conv${sceneCls}`}>
      {head}
      {room?.scope === 'butler' && hiddenByScope > 0 ? (
        <div className="rm-scope-bar" role="status" data-testid="butler-scope-banner">
          <span>当前仅显示管家与独立话题，已收起 {hiddenByScope} 条专项负责人动态</span>
          {room.onShowAll ? (
            <button type="button" className="rm-scope-all" onClick={room.onShowAll}>查看全部</button>
          ) : null}
        </div>
      ) : null}
      <div className="feedwrap">
      <div
        // 对话都从顶上排；对话还没到时占位撑满；排队编辑器打开时留出底部安全留白
        className={`feed${loaded ? '' : ' wait'}${queueEditing ? ' qedit' : ''}`}
        ref={box}
        onScroll={onScroll}
        onWheel={onWheel}
        onTouchStart={onTouchStart}
        onTouchMove={onTouchMove}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onMouseUp={room ? onMouseUp : undefined}
        data-testid="turns"
      >
        <div className="col">
          {/* 手机话题页打开时停在顶上看总览，总览第一帧就在它最终的位置；电脑上打开时停在最新，总览先出来的话长对话一到就被滚走，所以等对话到了和它一起出来 */}
          {!hold && (loaded || (mode === 'topic' && !desktop)) ? lead : null}
          {/* 占位放在总览后面：总览第一帧就在它最终的位置 */}
          {!loaded && !turns.length ? <p className="t3 feed-wait">载入对话…</p> : null}
          {foldBelow > 0 ? <div className="daysep">更早的 {Math.max(0, foldBelow)} 轮</div> : null}
          {loaded && canEarlier && !hold ? (
            // 更早的一段：往上翻到这里自动挂上（你在滚时），也能点
            <div ref={olderRef} className="feed-older">
              <button type="button" className="daysep feed-older-btn" onClick={earlier} disabled={fetchingOlder}>
                {fetchingOlder ? '载入更早的对话…' : start > 0 ? `更早的 ${start} 段对话` : '载入更早的对话'}
              </button>
            </div>
          ) : null}
          {(hold ? NO_GROUPS : shown).map((g: Group, si: number, list: Group[]) => {
            const gi: number = si + start;
            const rt = g.agent as RoomTurn | null;
            const groupAt = (x: Group): number | null => x.owner[0]?.started_at ?? x.agent?.started_at ?? x.agent?.ended_at ?? null;
            const ts: number | null = groupAt(g);
            const curDay: string = ts ? dayKey(ts) : '';
            const prevTs: number | null = si > 0 ? groupAt(list[si - 1]) : null;
            const prevDay: string = prevTs ? dayKey(prevTs) : '';
            const showDateSep: boolean = !!curDay && ((si > 0 && curDay !== prevDay) || (si === 0 && curDay !== dayKey(now)));
            const daySep: React.ReactNode = showDateSep && ts ? (
              <div className="daysep" role="separator" data-testid="conv-daysep">{dateDividerLabel(ts, now)}</div>
            ) : null;
            // 大厅：第一条未读前的分界线
            const line: React.ReactNode = lineKey && g.agent?.key === lineKey ? <UnreadLine /> : null;
            if (rt?.synth === 'collab') {
              return <React.Fragment key={rt.key}>{daySep}<CollabBlock c={collabMap.get(rt.ref ?? '')} seq={rt.seq} snap={snap} butler={butlerKey} focus={focusCollab === rt.ref} onQuote={putQuote} /></React.Fragment>;
            }
            if (rt?.synth === 'receipt') {
              const c: CollabView | undefined = collabMap.get(rt.ref ?? '');
              return (
                <React.Fragment key={rt.key}>
                  {daySep}
                  <CollabReceipt r={receiptOf(rt, c, topicKey, snap, butlerKey)} rows={rt.rows ?? []} c={c} snap={snap} butler={butlerKey} onReply={() => replyCollab(rt, c)} />
                </React.Fragment>
              );
            }
            if (room && rt?.synth === 'project') return <React.Fragment key={rt.key}>{daySep}<ProjectEvent t={rt} /></React.Fragment>;
            if (room && rt?.synth === 'question') {
              // 负责人自己的题就在这页底下（T952）：去答滚过去
              const here: boolean = !!asking && rt.topic_key === room.lead?.key;
              return (
                <React.Fragment key={rt.key}>
                  {daySep}
                  {line}
                  <QuestionRow t={rt} topic={topicMap.get(rt.topic_key)} butler={rt.topic_key === butlerKey} onAnswer={here ? toQuestion : undefined} />
                </React.Fragment>
              );
            }
            if (g.agent && g.agent.role === 'event' && g.agent.wake) {
              return <React.Fragment key={g.agent.key}>{daySep}<WakeLine t={g.agent} now={now} hl={isHlMatch(hl, g.agent)} /></React.Fragment>;
            }
            if (g.agent && isHandoverReceipt(g.agent)) {
              return <React.Fragment key={g.agent.key}>{daySep}<HandoverLine t={g.agent} now={now} hl={isHlMatch(hl, g.agent)} /></React.Fragment>;
            }
            if (g.agent && g.agent.role === 'event') {
              return (
                <React.Fragment key={g.agent.key}>
                  {daySep}
                  <div className="mem" data-seq={g.agent.seq} data-topic-key={g.agent.topic_key || undefined} style={{ justifyContent: 'center', margin: '8px 0' }}>
                    <span>{g.agent.body}</span>
                    <span className="t3">{shortWhen(g.agent.started_at ?? g.agent.ended_at, now)}</span>
                  </div>
                </React.Fragment>
              );
            }
            const folded: boolean = !!g.agent && g.n <= foldBelow && !expanded.has(g.n) && !isHlMatch(hl, g.agent);
            if (folded && g.agent) {
              const first: string = g.agent.body.replace(/[#>*`|_-]+/gu, ' ').replace(/\s+/gu, ' ').trim().slice(0, 60);
              return (
                <React.Fragment key={g.agent.key}>
                  {daySep}
                  <button
                    type="button"
                    className="old"
                    data-seq={g.agent.seq}
                    data-topic-key={g.agent.topic_key || undefined}
                    style={{ display: 'block', width: '100%', textAlign: 'left', cursor: 'pointer' }}
                    aria-expanded="false"
                    onClick={() => setExpanded((cur: Set<number>) => new Set([...cur, g.n]))}
                  >
                    <span className="tl1">
                      <ChevronRight style={{ width: 14 }} />
                      <b style={{ color: 'var(--t1)' }}>第 {g.n} 轮</b>
                      <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--t2)' }}>{first}</span>
                      <span>{g.agent.seconds ? fmtDur(g.agent.seconds, false) : ''}</span>
                      <span>{shortWhen(g.agent.started_at, now)}</span>
                    </span>
                  </button>
                </React.Fragment>
              );
            }
            return (
              <React.Fragment key={g.agent?.key ?? `o${gi}`}>
                {daySep}
                {mode === 'topic' ? (
                  <ChatRound
                    owner={g.owner}
                    agent={g.agent}
                    hl={hl?.seq ?? null}
                    who={topicWho}
                    avatar={faceEl(topicFace)}
                    fail={g.agent && isFailedTurn(g.agent.status) ? (() => {
                      const ag: TurnView = g.agent;
                      const actionable: boolean = ag.seq === lastAgentSeq && !running && !asking && topicAllows(topic, 'recover');
                      const pressing: boolean = !topic || selectStopPressing(topic);
                      const canSwitch: boolean = topic?.kind === 'topic' && topicAllows(topic, 'switch');
                      return keep(`tf|${oid(ag)}|${topicKey}|${actionable ? 1 : 0}|${pressing ? 1 : 0}|${canSwitch ? 1 : 0}`, () => (
                        <FailBox failure={ag.failure} turn={ag} topicKey={topicKey} actionable={actionable} pressing={pressing} canSwitch={canSwitch} />
                      ));
                    })() : undefined}
                    hideBody={!!g.agent && stopWords(g.agent)}
                    topicKey={topicKey}
                    liveTopic={g.agent && isRunningTurn(g.agent) ? topic : undefined}
                    replyRef={g.agent ? replyMap.get(g.agent.key) : undefined}
                  />
                ) : room && rt && g.agent && speaker(rt, snap, butlerKey).kind === 'topic' ? (
                  <>
                    {line}
                    <RelayTurn t={rt} topic={topicMap.get(rt.topic_key)} hl={isHlMatch(hl, rt)} onQuote={quoteFn(rt)} />
                  </>
                ) : room ? (
                  <>
                    {g.owner.map((o: TurnView) => (
                      <OwnerBubble key={o.key} o={o} answers={g.agent?.answers} hl={isHlMatch(hl, o)} route={routeEl(o as RoomTurn)} />
                    ))}
                    {line}
                    {g.agent && rt ? (() => {
                      const ag: TurnView = g.agent;
                      const sp: Speaker = speaker(rt, snap, butlerKey);
                      const failed: boolean = isFailedTurn(ag.status) && !!ag.failure;
                      const actionable: boolean = failed && roomLast.get(rt.topic_key) === rt.key && !busyTopic(rt.topic_key);
                      const sw: string = failed && !room?.lead && isLeadTopic(turnTopic(rt.topic_key)) ? (turnTopic(rt.topic_key)?.project_key ?? '') : '';
                      return (
                        <AgentTurn
                          turn={ag}
                          hl={isHlMatch(hl, rt)}
                          who={sp.name}
                          avatar={faceEl(sp)}
                          onQuote={quoteFn(rt)}
                          roomKey={rt.key}
                          brief
                          replyRef={replyMap.get(ag.key)}
                          liveTopic={isRunningTurn(ag) ? turnTopic(rt.topic_key) : undefined}
                          // 停住的那一轮，正文是停下时的原话（已在技术详情里），不当回答画（同话题页）
                          hideBody={stopWords(ag)}
                          fail={failed ? keep(`rf|${oid(ag)}|${rt.topic_key}|${actionable ? 1 : 0}|${sw}`, () => (
                            // v33：管家、负责人停住的那一轮也能「检查并继续」（recover 认管家和负责人）；只给它自己最新的一轮、没在跑时
                            <FailBox
                              failure={ag.failure}
                              turn={{ key: ag.key, job_id: ag.job_id }}
                              topicKey={rt.topic_key}
                              actionable={actionable}
                              pressing={false}
                              canSwitch={false}
                              onSwitch={leadSwitch(rt.topic_key)}
                            />
                          )) : undefined}
                        />
                      );
                    })() : null}
                  </>
                ) : (
                  <ChatRound owner={g.owner} agent={g.agent} hl={hl?.seq ?? null} who={who} />
                )}
              </React.Fragment>
            );
          })}
          <PendingList topicKey={topicKey} turns={turns} outbox={outbox} loaded={loaded} room={!!room} queueBubbleOn={queueBubbleOn} queuedJobs={queuedJobs} />
          {showQueuedBubbles && dataReady ? (
            <QueuedBubbles
              topicKey={topicKey}
              jobs={queuedJobs}
              total={queuedTotal}
              outbox={outbox}
              queueBubbleOn={queueBubbleOn}
              roomLead={!!room?.lead}
              turns={turns}
              canWithdraw={!readonly && topicAllows(topic, 'stop')}
              canEdit={canEditQueue}
              onCopyToComposer={readonly ? undefined : copyQueuedToComposer}
              onEditingChange={setQueueEditing}
            />
          ) : null}
          {recentOps.map((o: OutboxView) => (
            <div className="mem" key={o.op_id} role={isOutboxFailed(o) ? 'alert' : undefined} style={{ justifyContent: 'center', color: isOutboxFailed(o) ? 'var(--fail)' : undefined }}>
              <span>{opLine(o)}</span>
            </div>
          ))}
          {mode !== 'topic' && !asking && !running && !butler && !turns[turns.length - 1]?.failure && (Boolean(topicView?.stopped) || isFailedTurn(turns[turns.length - 1]?.status)) ? (
            <p className="t3" role="note" style={{ fontSize: 12, textAlign: 'center', margin: '10px 0' }}>这一轮没有做完。在下面写一句话，会开始下一轮。</p>
          ) : null}
          {/* 问题卡和对话一起出来（T1253）：第 0 帧（hold，只画页头和输入框）它先挂在 DOM 里但不显示，轮次没真取到也不画；
              以前第 0 帧它画在顶上，下一帧对话补进来就被推下去一大截（话题页首屏位移电脑 0.19、手机 0.37） */}
          {question && (hold || (!!data && !isPlaceholderData)) ? (
            <div id="a-question" ref={askEl} className={readonly ? 'q-ro' : undefined} aria-disabled={readonly ? true : undefined} style={hold ? { visibility: 'hidden' } : undefined}>
              <QuestionSlot topicKey={topicKey} form={form} onWrite={focusComposer} readonly={!!readonly} />
            </div>
          ) : null}
          {!hold && dataReady ? tail : null}
        </div>
      </div>
      {showAskJump && asking ? (
        <div className="ask-jump-wrap" role="region" aria-label="待答问题快捷跳转">
          <button type="button" className="ask-jump" onClick={toQuestion} data-testid="lead-ask-jump">
            <Dot tone="waiting" />
            <span className="ask-jump-l">等你</span>
            <span className="ask-jump-q">{askBand(asking).head}</span>
            <span className="ask-jump-go">去回答 ›</span>
          </button>
        </div>
      ) : null}
      {marks.length > 1 ? (
        <JumpRail marks={marks} feed={box} onJump={(seq: number, tk?: string) => setJump((j) => ({ seq, topicKey: tk, id: (j?.id ?? 0) + 1, at: location.key }))} />
      ) : null}
      {sel ? <SelectionQuote at={{ x: sel.x, y: sel.y }} onClick={() => quoteOf(sel.turn, sel.text)} /> : null}
      {askSeen || queueEditing ? null : stage === 'unread' ? (
        <button type="button" className="btn sm to-latest to-unread" onClick={toUnread} data-testid="to-unread">
          <span className="to-latest-in short"><ArrowDown /> {U.unreadWords(unread.n)}</span>
        </button>
      ) : stage === 'latest' ? (
        <button type="button" className="btn sm to-latest" onClick={toLatest} data-testid="to-latest">
          <span className="to-latest-in short"><ArrowDown /> {showQueuedBubbles && queuedJobs.length > 0 ? `回到最新 · ${queuedTotal && queuedTotal > queuedJobs.length ? queuedTotal : queuedJobs.length} 条排队` : '回到最新'}</span>
        </button>
      ) : null}
      </div>
      {/* 运行中的状态已收进对话底部一体化过程卡；仅当尚未出现运行轮次，或用户上翻历史把运行过程卡滚出可视区后，才在输入底座上方显示实体底色运行提示条 */}
      {!queueEditing && running && topic && !butler && shouldShowLivePill({ hasRunningTurn, stage, liveCardVisible: liveCardSeen }) ? <LivePill topic={topic} /> : null}
      {topic && byMember(topic) && !readonly ? (
        <div className="g-member-note" role="note" data-testid="group-member-note">
          <span>该群话题由 {starterWords(topic).replace(/发起$/u, '')} 发起，网页发出的回复与操作会同步到群聊</span>
        </div>
      ) : null}
      {/* 话题在等你、题还没画出来时，话题里的一句话就是那道题的回答；负责人不是（和飞书一样，不引用问题卡的话是它新的一轮，题照旧等着；T952） */}
      {readonly ?? <Composer
        key={topicKey}
        topicKey={topicKey}
        maxSeq={maxSeq}
        onValue={onText}
        inputRef={input}
        placeholder={waiting && !butler && !isLeadTopic(topic) ? '写你的回答' : queued ? queued.placeholder : placeholder}
        hint={queued?.hint ?? (canQueueAction && desktop ? queueEnterHint() : undefined)}
        wordsFor={answering ? (t: string) => composerWords(form, t) : undefined}
        onSubmit={answering ? answerFromComposer : undefined}
        canSubmitFor={answering ? (t: string) => form.complete(t) : undefined}
        launch={launch}
        route={route}
        config={hold ? null : (config ?? ownConfig)}
        sendLabel={answering ? '提交回答' : '发送'}
        onStop={stoppable ? stop : undefined}
        stopping={stopping}
        stopLabel={stopLabel}
        stopTitle={stopTitle}
        queueSend={canQueueSend}
        queueDelivery={canQueueDelivery}
        queueAction={canQueueAction}
        autoQueue={autoQueue}
        targetJobId={steerTargetJobId}
        extra={extra !== undefined ? extra : topic?.context && !topic.session ? <ContextMeter used={topic.context.used} limit={ctxLimitOk(topic.context) ? topic.context.limit : 0} /> : undefined}
      />}
      {shareKey && shareData?.shareRound ? (
        <Suspense fallback={null}>
          <ShareModalLazy
            topicKey={topicKey}
            topicTitle={shareData.title}
            subtitle={shareData.subtitle}
            allRounds={shareData.allRounds}
            initialRoundKey={shareData.shareRound.key}
            onClose={() => setShareKey(null)}
          />
        </Suspense>
      ) : null}
      {forwardKey && shareData?.forwardRound ? (
        <Suspense fallback={null}>
          <ForwardLeadModalLazy
            sourceTitle={shareData.title}
            round={shareData.forwardRound}
            onClose={() => setForwardKey(null)}
          />
        </Suspense>
      ) : null}
    </div>
    </TurnActionsCtx.Provider>
  );
};

