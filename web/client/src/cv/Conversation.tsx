import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowDown, ChevronRight, Paperclip } from 'lucide-react';
import { toast } from 'sonner';
import type { CollabView, OutboxView, QuestionView, SayFile, SnapshotProject, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useQueryClient } from '@tanstack/react-query';
import { loadOlderRoom, loadOlderTurns, newOpId, useRoomTurns, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { afterSend, perFrame } from '@client/src/lib/idle';
import { stableList } from '@client/src/lib/stable';
import { hasOlder, withTurnsConfig } from './feedPage';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { sendQuiet, useSendOutbox, useTrackedOp } from './sendOp';
import {
  addPending, getDraft, getScroll, keepLocalImages, localImagesOf, markSeenSent, patchPending, removePending, setDraft, setScroll, useDraft, usePending,
  type LocalImage, type Pending, type PendingFile,
} from '@client/src/lib/conv-store';
import { ageMs, errorText } from '@client/src/lib/workbench-format';
import type { LaunchBox } from './launch';
import { Composer, useSay, type ComposerHandle, type ComposerRoute, type KeyLike } from './Composer';
import { ConfigBar } from './ConfigBar';
import { Md } from './Md';
import { composerWords, QuestionPanel, useQuestionForm, type QuestionForm } from './Question';
import { ctxLimitOk, fmtDur, fmtWindow, harnessName, hhmm, isRunning, isWaiting, toneOf } from './lib';
import { FailBox, stopWords } from './Timeline';
import { bubbleWords, opLine, opWords } from './opWords';
import { AgentTurn, ChatRound, OwnerBubble } from './chatTurn';
import { progressNote, saidLabel, shownText, stopPressing } from './topicText';
import { Dot, useTick } from './ui';
import { JumpRail } from './JumpRail';
import { oneLine, type Mark } from './jumpMarks';
import { SentImages, withoutImageLine } from './TurnImages';
import { localImage } from './attachments';
import * as F from './scrollFollow';
import * as U from './unread';
import './images.css';
import './unread.css';
import { buildRoom, onlyLead, quoteText, roomQuestion, speaker, type RoomTurn, type Speaker } from './room';
import { AskBand, ProjectEvent, QuestionRow, RelayTurn, RoleAvatar, RouteChip, RouteTop, RouteWho, SelectionQuote, toQuestion } from './RoomBits';
import { dropMention, participants, plainMentions, type MentionAttrs } from './mention';
import { clearMentionEnv, onMentionRequest, setMentionEnv } from './mentionEnv';
import type { Trigger } from './RichText';
import { CollabBlock, CollabReceipt } from './CollabBits';
import { locateAction, pickQuestion, type LocateAction } from './topicSlot';
import {
  boxInput, candidates, fixedTo, groupTurns, knownKey, mentionInfo, nameOf, plan as planSay, receiptOf, roomCollabs, sayPayload, searchCandidates, strayed,
  syncPicks, topicRows, type Candidate, type Group, type MentionInfo, type Plan, type PlanInput, type QuoteRef,
} from './collab';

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
/** hold 时画的组（空） */
const NO_GROUPS: Group[] = [];
/** 每个对话上次画到多大的窗口（回到这个话题时按它画，记下的滚动位置才对得上） */
const winOf = new Map<string, number>();
/** 一组的稳定 key（分组每次重算都是新对象，按它找回上一次的同一组） */
const groupKey = (g: Group): string => (g.agent ? g.agent.key : `o:${g.owner[0]?.key ?? ''}`);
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

/** 标签页现在看得见吗（大厅的已读位置只在看着的时候往前推，T992） */
function usePageVisible(): boolean {
  const [v, setV] = useState<boolean>(() => typeof document === 'undefined' || document.visibilityState !== 'hidden');
  useEffect(() => {
    const on = (): void => setV(document.visibilityState !== 'hidden');
    document.addEventListener('visibilitychange', on);
    return () => document.removeEventListener('visibilitychange', on);
  }, []);
  return v;
}

/** 大厅的未读分界线：画在第一条未读前面，留到你离开这一页（cv/unread.ts） */
const UnreadLine: React.FC = () => (
  <div className="unread-line" data-unread-line="1" role="separator" aria-label="以下是没读过的">
    <span>以下未读</span>
  </div>
);

/** 输入框上沿的运行胶囊（T753，学 Granola、Persona）：话题在跑时写它此刻在干什么（progressNote：在等一条命令跑完 · 已 59 分钟），
 *  没有细节时写阶段或“在做”；可能卡住时换成可能卡住的点。自己每秒刷新，不带着整段对话重画 */
const LivePill: React.FC<{ topic: SnapshotTopic }> = ({ topic }) => {
  // 写的是“已 1 分钟、已 30 秒”这种粗粒度，5 秒一刷就够（T1081 二期：以前每秒带着胶囊重画）
  const now: number = useTick(5000);
  const note = progressNote(topic.progress, now);
  return (
    <div className={`livepill${note.stuck ? ' stuck' : ''}`} role="status">
      <Dot tone={note.stuck ? 'stuck' : 'running'} />
      <span>{note.text || topic.progress?.phase || '在做'}</span>
    </div>
  );
};

/** 输入框下沿的上下文用量（T753）：知道窗口多大时前面一条细进度条，过八成变橙（快满了，下一轮可能先压缩）；不知道时只写用了多少 */
const ContextMeter: React.FC<{ used: number; limit: number }> = ({ used, limit }) => {
  const pct: number = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  return (
    <span className="cp-ctx" title={limit > 0 ? `上下文已用 ${pct}%` : undefined}>
      {limit > 0 ? (
        <span className={`cp-ctxbar${pct >= 80 ? ' full' : ''}`} aria-hidden="true">
          <i style={{ width: `${pct}%` }} />
        </span>
      ) : null}
      {limit > 0 ? `上下文 ${Math.round(used / 1000)}K / ${fmtWindow(limit)}` : `上下文 ${Math.round(used / 1000)}K`}
    </span>
  );
};

/** 跳到分界线时，它离滚动区上沿留多少（像素） */
const UNREAD_TOP = 48;

/** 认回显时容的钟差：Covey 记下你那一行的时刻和本页发出的时刻不是一台机器的钟 */
const ECHO_SKEW_MS = 120_000;

/** 刚发出的一句话（T765 F3）：发送中时半透明；写进网页库（POST 成功）就画成正式的样子，旁边写“✓ 已发出”；
 * Covey 回执后写它的回执原话（“已开下一轮”“已作为补充交给在做的任务 #…”），没办成写原因，没办成的可以关掉（opWords.ts bubbleWords） */
const PendingBubble: React.FC<{ p: Pending; row: OutboxView | undefined; onClose: () => void }> = ({ p, row, onClose }) => {
  const tr = useTrackedOp(p.id);
  const w = bubbleWords(p, row, tr);
  const failed: boolean = w.tone === 'bad';
  const text: string = w.text;
  const imgs: LocalImage[] = localImagesOf(p.files);
  return (
    <div className={`um${imgs.length ? ' has-img' : ''}`} style={{ opacity: w.faded ? 0.8 : 1 }}>
      <div className="um-tx">
        {p.text ? <Md body={p.text} said /> : null}
        {p.files?.some((f: PendingFile) => !f.src) ? (
          <div className="um-files">
            {p.files.filter((f: PendingFile) => !f.src).map((f: PendingFile, i: number) => (
              <span className="um-file" key={`${i}-${f.name}`}>
                <Paperclip /> {f.name}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <span className="tm" role={failed ? 'alert' : undefined} title={w.title || undefined} style={failed ? { color: 'var(--fail)' } : undefined}>
        {text}
        {failed ? (
          <button type="button" aria-label="关闭" onClick={onClose} style={{ marginLeft: 6, background: 'none', border: 0, cursor: 'pointer', color: 'inherit' }}>×</button>
        ) : null}
      </span>
      {imgs.length ? <SentImages images={imgs} /> : null}
    </div>
  );
};

/**
 * 刚发出的那几句（T1081：单独订阅 pending，不带着整段对话重画）：发话时只有这一块跟着变。认回显（你那一行回来了、大厅里落成 ob-<op_id>、
 * 回执办好过了 20 秒）就收掉。对话还空着、也没有刚发的，写“还没有对话。”
 */
const PendingList: React.FC<{ topicKey: string; turns: TurnView[]; outbox: OutboxView[]; loaded: boolean; room: boolean }> = React.memo(function PendingList({ topicKey, turns, outbox, loaded, room }) {
  const pending: Pending[] = usePending(topicKey);
  useEffect(() => {
    if (!pending.length || !loaded) return;
    const gone: string[] = [];
    for (const p of pending) {
      // 带附件的那一轮，Covey 在正文后面拼了附件块：比开头；只有附件没有字的，比“这之后来了你的一轮”
      // 补充进在跑的任务时，你那一行排在在跑那一轮前面、占了它原来的 seq（它挪到下一个）：同 seq 的，写下的时刻在发出之后（容两分钟钟差）也算回来了
      const back: TurnView | undefined = turns.find((t: TurnView) => t.role === 'owner'
        && (t.seq > p.baseSeq || (t.seq === p.baseSeq && (t.started_at ?? 0) * 1000 >= p.at - ECHO_SKEW_MS))
        && (p.files?.length ? t.body.trim().startsWith(p.text.trim()) : t.body.trim() === p.text.trim()));
      const echoed: boolean = !!back;
      // 你那一行回来了：接着画这里的本地图（T933）。Covey 的图没到时不退回“附件：图片 N 张”，到了也不用再取一遍、不闪
      if (back) keepLocalImages(back.key, localImagesOf(p.files));
      const row: OutboxView | undefined = outbox.find((o: OutboxView) => o.op_id === p.id);
      const landed: boolean = room && turns.some((t: TurnView) => t.key === `ob-${p.id}`);
      if (echoed || landed || (row?.state === 'done' && (ageMs(p.at) ?? 0) > 20000)) gone.push(p.id);
    }
    if (gone.length) removePending(topicKey, gone);
  }, [pending, turns, outbox, loaded, topicKey, room]);
  return (
    <>
      {loaded && !turns.length && !pending.length ? <p className="t3" style={{ textAlign: 'center', padding: 24 }}>还没有对话。</p> : null}
      {pending.map((p: Pending) => (
        <PendingBubble key={p.id} p={p} row={outbox.find((o: OutboxView) => o.op_id === p.id)} onClose={() => removePending(topicKey, [p.id])} />
      ))}
    </>
  );
});

/** 问题面板：读底部输入框的字（有题在等时它就是回答），单独订阅草稿，打字时只有它和输入框跟着变 */
const QuestionSlot: React.FC<{ topicKey: string; form: QuestionForm; onWrite: () => void }> = ({ topicKey, form, onWrite }) => {
  const text: string = useDraft(topicKey);
  return <QuestionPanel key={form.question?.token ?? ''} form={form} text={text} onWrite={onWrite} />;
};

/** 聊天样式（管家、负责人）的刻度：你说的每一句；卡片正文是紧跟着的那条回答 */
function chatMarks(groups: Group[]): Mark[] {
  const out: Mark[] = [];
  for (const g of groups) {
    const reply: string = g.agent && g.agent.role !== 'event' ? oneLine(g.agent.body, 160) : '';
    for (const o of g.owner) {
      const said: string = oneLine(withoutImageLine(shownText(o), o.images), 90);
      const by: boolean = !!(o.by && o.by !== 'owner') || !!o.via;
      out.push({
        seq: o.seq,
        title: said || (o.images?.length ? '（图片）' : '（空）'),
        body: reply,
        meta: `${by ? `${saidLabel(o, !!o.answers?.length)} · ` : ''}${hhmm(o.started_at)}`,
        quiet: by,
      });
    }
  }
  return out;
}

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
  /** 输入框下面那行小字；不给就是上下文 */
  extra?: React.ReactNode;
  /** 话题页：输入框下沿的配置栏（换配置，v20） */
  config?: React.ReactNode;
  /** 主人自己往下滚（true）或滚回顶上（false）：话题页拿它收起、展开总览。程序滚动（打开时定位、新内容贴底）不算 */
  onUserScroll?: (down: boolean) => void;
  /** 大厅：输入框可以切到“开新话题” */
  launch?: LaunchBox | null;
  /** 大厅（T624）：管家、负责人和发到私聊的话题结论一条时间线；给 lead 时只看和这位负责人有关的部分，说的话都交给它 */
  room?: { lead?: { key: string; project: string } };
  /** 先只画问题卡和输入框（T1081 三期，话题页“去回答”第 0 帧）：对话和总览先不画，打开时的滚动定位也等它放开再做 */
  hold?: boolean;
}> = ({ topicKey, mode, who = '', placeholder, butler = false, head, lead, extra, config, onUserScroll, launch, room, hold = false }) => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  // 大厅不读管家自己的轮次（走 /api/room）：以前大厅开着时另外每 2 秒取一份管家的 200 轮（T1081）
  const tq = useTurns(topicKey, !room || !!room.lead);
  // 专项页的负责人对话取这个专项自己的那份（T1144）：以前和大厅共用最近 40 条再筛，专项安静一阵，最近 40 条里没有它的就只剩一行
  const roomProject: string | null = room?.lead?.project ?? null;
  const rq = useRoomTurns(!!room, roomProject);
  // 每次重算都给每一轮新建对象（{ ...turn, room_at }），按 key 找回上一次一样的那个（lib/stable.ts），没变的行不重画
  const prevRoom = useRef<RoomTurn[] | null>(null);
  const roomTurns: RoomTurn[] = useMemo(() => {
    if (!room || !rq.data) return [];
    const who: string | null = rq.data.butler_key ?? snap?.butler_key ?? null;
    // v31：协作往返跟在发起它的那句话后面（cv/collab.ts roomCollabs）
    const all: RoomTurn[] = roomCollabs(buildRoom({ turns: rq.data.turns, outbox: rq.data.outbox, snap, butler: who }), rq.data.collabs ?? NO_COLLABS, snap, who);
    const out: RoomTurn[] = room.lead ? onlyLead(all, room.lead.key, room.lead.project, snap, rq.data.butler_key ?? null) : all;
    const st: RoomTurn[] = stableList(prevRoom.current, out, (t: RoomTurn) => t.key, 3);
    prevRoom.current = st;
    return st;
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
  const [hl, setHl] = useState<number | null>(null);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const send = useSendOutbox();
  const say = useSay(topicKey);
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
  const running: boolean = turns.some((t: TurnView) => t.status === 'running') || (!!topic && isRunning(topic));
  // 轮次还没取到（或是上一个话题的占位）时，问题先用快照里这个话题开着的那张（T1081 三期：“去回答”第 0 帧就能画问题卡、点答）
  const snapAsk: QuestionView | null = useMemo(
    () => (mode === 'topic' && !butler ? (snap?.questions.find((q: QuestionView) => q.topic_key === topicKey && q.state === 'open') ?? null) : null),
    [mode, butler, snap?.questions, topicKey],
  );
  // 第 0 帧只画问题卡时先用快照里的题（T1120 F4：冷启从本地恢复的轮次缓存里可能是答过的旧题或空的）
  const question: QuestionView | null = pickQuestion({ hold, turnsReady: !!data && !isPlaceholderData, fromTurns: data?.question, fromSnap: snapAsk });
  const loaded: boolean = !isPlaceholderData;
  // 底部输入框写的字（有题在等时它就是回答）不放在这里（T1081）：草稿在 lib/composerStore.ts，输入框和问题面板各自订阅，
  // 打一个字不再整段对话重画；这里要用时现读（getDraft）
  const input = useRef<ComposerHandle>(null);
  const form = useQuestionForm(topicKey, butler ? null : question, roomAsk ? roomAsk.ops : outbox);

  useEffect(() => {
    if (butler || !topic?.unseen || topic.kind !== 'topic') return;
    if (!markSeenSent(topicKey)) return;
    // 乐观更新：侧栏、看板马上记为看过，Covey 没办成再改回（sendOp.sendQuiet）
    sendQuiet(qc, { op_id: newOpId(), kind: 'seen', topic_key: topicKey, payload: {} });
  }, [butler, topic?.unseen, topic?.kind, topicKey, qc]);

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
  const signal = `${turns.length}:${turns[turns.length - 1]?.body.length ?? 0}:${turns[turns.length - 1]?.steps?.length ?? 0}:${question?.token ?? ''}:${question?.state ?? ''}:${running}`;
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
  }, [loaded, isError && !data]);

  // 分组：你说的几句 + 回答（cv/collab.ts groupTurns）。话题页先放进协作往返和协助方的回执（topicRows；没有协作时原样）
  const rows: TurnView[] = useMemo(() => (room ? turns : topicRows(turns, collabs, topicKey)), [room, turns, collabs, topicKey]);
  // 分组每次重算都是新对象：按 key 找回上一次一样的那组，没变的组（memo 的行组件）不重画
  const prevGroups = useRef<Group[] | null>(null);
  const groups: Group[] = useMemo(() => {
    const st: Group[] = stableList(prevGroups.current, groupTurns(rows), groupKey, 2);
    prevGroups.current = st;
    return st;
  }, [rows]);
  // -- 末屏窗口化（T1081）：只画最后 win 组，往上翻到顶再挂上更早的一段（更早的没取过就按 K2/K3 分段取）----------------------
  const saved: number | undefined = winOf.get(topicKey);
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
    winOf.set(topicKey, n);
    return n;
  });
  // 大厅第一次进来停在未读分界线上：分界线所在的那组要在窗口里
  const lineIdx: number = hall && anchor ? groups.findIndex((g: Group) => g.agent?.key === (roomTurns[U.lineBefore(roomTurns, anchor)]?.key ?? '')) : -1;
  const start: number = Math.max(0, Math.min(groups.length - win, lineIdx >= 0 ? lineIdx - 2 : Infinity));
  const shown: Group[] = useMemo(() => (start ? groups.slice(start) : groups), [groups, start]);
  const older: boolean = room ? hasOlder(rq.data) : hasOlder(tq.data);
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
  // 你翻在上面看历史时新来了几组：窗口跟着变大，起点不动（不然最上面那组被卸掉，眼前的内容往上跳）
  const lenWas = useRef<number>(groups.length);
  useLayoutEffect(() => {
    const d: number = groups.length - lenWas.current;
    lenWas.current = groups.length;
    if (d > 0 && start > 0 && !fs.current.follow) setWin((w: number) => w + d);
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
  useEffect(() => {
    const el: HTMLDivElement | null = olderRef.current;
    const root: HTMLDivElement | null = box.current;
    if (!el || !root || typeof IntersectionObserver === 'undefined') return undefined;
    const io = new IntersectionObserver((es: IntersectionObserverEntry[]) => {
      if (es.some((e: IntersectionObserverEntry) => e.isIntersecting) && Date.now() - userAt.current < 1500) earlierRef.current();
    }, { root, rootMargin: '200px 0px 0px 0px' });
    io.observe(el);
    return () => io.disconnect();
  }, [canEarlier, firstShown]);
  const agentGroups: Group[] = groups.filter((g: Group) => g.agent && g.agent.role !== 'event');
  // 刻度：你说的每一句一条（data-seq 和那个气泡对上），话题页和管家、负责人一样。按取到的全部组算，不只画出来的那一段
  // （T1081 三期首屏只画 8 组，只算画出来的刻度栏就短了一大截或干脆不出来）；点到没画出来的那一轮，下面的跳转会把窗口放到它
  const marks: Mark[] = useMemo(() => (desktop && loaded ? chatMarks(groups) : []), [desktop, loaded, groups]);

  // 刻度导航（JumpRail）点的跳转：和链接里的 ?seq= 走同一条路（展开那一轮、滚过去、闪一下），不改地址；换了地址就以地址为准
  const [jump, setJump] = useState<{ seq: number; id: number; at: string } | null>(null);
  const jumpNow: boolean = !!jump && jump.at === location.key;
  const wantSeq: number | null = (() => {
    if (jump && jumpNow) return jump.seq;
    const params = new URLSearchParams(location.search);
    const turnKey: string | null = params.get('turn');
    if (turnKey) {
      const hit: TurnView | undefined = turns.find((t: TurnView) => t.key === turnKey);
      if (hit) return hit.seq;
    }
    const v: string | null = params.get('seq');
    return v && Number.isFinite(Number(v)) ? Number(v) : null;
  })();
  const doneFor = useRef<string>('');
  useEffect(() => {
    // 第 0 帧只画问题卡（hold）时对话还没画：先不定位，也不记成定位过；hold 在依赖里，放开那一下再来（T1120 F1）
    if (wantSeq === null || hold || !loaded) return;
    const id = `${location.key}:${wantSeq}:${jumpNow ? jump?.id : ''}`;
    if (doneFor.current === id) return;
    const el: Element | null | undefined = box.current?.querySelector(`[data-seq="${wantSeq}"]`);
    // 不在画出来的那一段（末屏窗口化）：在更早的组里就把窗口放到它；还没取到就往前取到它（K2），取到了再来
    const gi: number = el ? -1 : groups.findIndex((g: Group) => g.owner.some((o: TurnView) => o.seq === wantSeq) || g.agent?.seq === wantSeq);
    const act: LocateAction = locateAction({ hold, loaded, found: !!el, groupIndex: gi, start, canFetchOlder: !room && older && !!turns.length && wantSeq < turns[0].seq });
    if (act === 'expand') setWin(groups.length - gi + 2);
    // 取到以后 turns 变了，这个 effect 再跑一次：那时它在更早的组里，按上一行把窗口放到它
    else if (act === 'fetch') void loadOlderTurns(qc, topicKey, wantSeq);
    if (act !== 'scroll' || !el) return;
    doneFor.current = id;
    // 长的一轮居中会把开头滚出去（看着像被上面的概览卡盖住）：比半屏高就从开头露出来
    const feed: Element | null | undefined = box.current;
    const tall: boolean = !!feed && el.getBoundingClientRect().height > feed.clientHeight / 2;
    el.scrollIntoView({ block: tall ? 'start' : 'center' });
    fs.current = F.unfollow(fs.current);
    syncLatest();
    setHl(wantSeq);
    const t: number = window.setTimeout(() => setHl(null), 3000);
    return () => window.clearTimeout(t);
  }, [wantSeq, loaded, turns, location.key, jump, start, hold]);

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
    if (sel) setSel(null);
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

  // 话题页回答的人：头像是话题自己的（T 号块，和侧栏、标题栏、大厅一样；负责人是专项头像，管家是管家头像，T756），
  // 名字是它跑的 Harness。原来按 Harness 画小图标，只认得 Codex，别的（agy、Pi……）都画成 Claude Code 的橙色星号
  const lastAgentSeq: number | null = [...groups].reverse().find((g: Group) => g.agent && g.agent.role !== 'event')?.agent?.seq ?? null;
  const topicWho: string = harnessName(topic?.harness ?? '') || 'Covey';
  const topicFace: { kind: 'butler' | 'lead' | 'topic'; avatar?: string; number?: number | null } = topic?.kind === 'butler'
    ? { kind: 'butler' }
    : topic?.kind === 'lead'
      ? { kind: 'lead', avatar: snap?.projects.find((p: SnapshotProject) => p.key === topic.project_key)?.avatar }
      : { kind: 'topic', number: topic?.number ?? null };
  // 不折叠
  const foldBelow: number = 0;

  // -- 点名、汇总方、引用（大厅和话题页，包 E）：正文里的 @ 胶囊就是参与者（按第一次插入的先后），不从手打的 @ 或 T 号猜；交给谁、谁汇总照 route --------
  // 负责人对话（专项页的对话页签、席位台选中的负责人）交给谁是定的：就是 room.lead 这位，不再去成员栏里找（T1122：做完的专项不在成员栏，
  // 找不到时当成大厅没点人，话交给了管家）
  const fixedLead: string = room?.lead?.key ?? '';
  /** 点到的人（按第一次插入的先后；刷新后从草稿读回时按正文顺序）、主人选的汇总方、引用 */
  const [picks, setPicks] = useState<string[]>(() => participants([], getDraft(topicKey)));
  const [chosen, setChosen] = useState<string | null>(null);
  const [quote, setQuote] = useState<QuoteRef | null>(null);
  /** 光标前正在打的 @（查询词和位置），不在打是 null */
  const [trigger, setTrigger] = useState<Trigger | null>(null);
  const [active, setActive] = useState<number>(0);
  // 有题在等时底部输入框就是回答，点名先放下（话题页）
  const asking = question && question.state === 'open' ? question : null;
  const answering: boolean = !butler && !!asking && asking.questions.length > 0 && !form.locked;
  /** 能点名：大厅（专项页的负责人对话交给谁是定的）、普通话题的话题页（没在答题） */
  const canPick: boolean = room ? !fixedLead : mode === 'topic' && !butler && topic?.kind === 'topic' && !answering;
  const here: string | null = room ? null : topicKey;
  const planInput: PlanInput = boxInput({ room, topicKey, canPick, picks, integrator: chosen }, { quote, snap, butler: butlerKey, collabs });
  const planRef = useRef<PlanInput>(planInput);
  planRef.current = planInput;
  const sayPlan: Plan = planSay(planInput);
  const cands: Candidate[] = useMemo(() => (canPick ? candidates(snap, here ? [here] : []) : []), [canPick, snap, here]);
  const found: Candidate[] | null = canPick && trigger ? searchCandidates(cands, trigger.query) : null;
  /** 胶囊和头像条上一位的样子（认不得的 key 不给，胶囊用自己存的名字） */
  const infoOf = (k: string): MentionInfo => mentionInfo(k, snap, butlerKey);
  // 正文变了：名单跟着胶囊走（后加人不偷偷改汇总方，删光就移出）
  const onText = (v: string): void => {
    if (!canPick) return;
    const cur: PlanInput = planRef.current;
    const next = syncPicks(cur, v);
    if (next.integrator !== cur.integrator || next.picks.length !== cur.picks.length || next.picks.some((k: string, i: number) => k !== cur.picks[i])) {
      planRef.current = { ...cur, picks: next.picks, integrator: next.integrator };
      setPicks(next.picks);
      setChosen(next.integrator);
    }
  };
  const [sel, setSel] = useState<{ x: number; y: number; turn: RoomTurn; text: string } | null>(null);
  // 问题面板“写回答”：引用不变，面板不因它重画
  const focusComposer = React.useCallback((): void => input.current?.focus(), []);
  const focusInput = (): void => {
    window.requestAnimationFrame(() => input.current?.focus());
  };
  const putQuote = (q: QuoteRef): void => {
    setQuote(q);
    setSel(null);
    focusInput();
  };
  // 引用一条：结构化引用带它在自己话题里的 seq；属于一次认得的协作就带上它（话进那次协作）
  const quoteOf = (t: RoomTurn, part?: string): void => {
    const c: string = t.collab && collabMap.has(t.collab.key) ? t.collab.key : '';
    putQuote({
      key: t.key, topic_key: t.topic_key, ...(t.orig_seq ? { seq: t.orig_seq } : {}), ...(c ? { collab: c } : {}),
      who: speaker(t, snap, butlerKey).name, text: quoteText(part ?? t.body),
    });
  };
  // 选中一位：把“@查询词”换成胶囊（插入、名单由 onText 跟着算）
  const attrsOf = (k: string): MentionAttrs => {
    const i: MentionInfo = infoOf(k);
    return { key: k, kind: i.kind, label: i.label, ...(i.avatar ? { avatar: i.avatar } : {}), number: i.number ?? null };
  };
  const pickKey = (key: string): void => {
    input.current?.mention(attrsOf(key), trigger ?? undefined);
    setTrigger(null);
    setActive(0);
    focusInput();
  };
  // 移出一位：删掉正文里它的所有 @（名单、汇总方由 onText 重算，别的字不动）
  const dropKey = (key: string): void => {
    const v: string = dropMention(getDraft(topicKey), key);
    setDraft(topicKey, v);
    onText(v);
  };
  // 话题页“请人一起看”：在输入框末尾打一个 @（和自己打的一样），下面列出能请的
  const invite = (): void => {
    setActive(0);
    const text: string = getDraft(topicKey);
    input.current?.insert(text && !/\s$/u.test(text) ? ' @' : '@');
  };
  // 顶栏「成员」点了一位：胶囊插在输入框光标处
  useEffect(() => (canPick ? onMentionRequest((a: MentionAttrs) => {
    input.current?.mention(a);
    focusInput();
  }) : undefined), [canPick]);
  // 胶囊要的环境：每位的样子、汇总方（带“汇总”角标）、点胶囊的菜单
  const mentionKeys: string[] = picks;
  const infoMap = useMemo(
    () => new Map<string, MentionInfo>(mentionKeys.filter((k: string) => knownKey(k, snap, butlerKey)).map((k: string) => [k, mentionInfo(k, snap, butlerKey)])),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [mentionKeys.join('\u0000'), snap, butlerKey],
  );
  const summarizer: string | null = sayPlan.chip === 'collab' ? sayPlan.owner : null;
  const canSet: boolean = sayPlan.chip === 'collab' || sayPlan.chip === 'router';
  const setIntegrator = (k: string): void => setChosen(k);
  useEffect(() => {
    if (!canPick) return undefined;
    setMentionEnv({ info: infoMap, summarizer, canSet, setIntegrator, remove: dropKey });
    return undefined;
  });
  useEffect(() => () => clearMentionEnv(), []);
  const routeSend = (raw: string, files: SayFile[]): boolean => {
    // 正文里的胶囊记号发出去是纯文字 @T586、@管家：模型读得到谁做什么
    const value: string = plainMentions(raw);
    // 名单读最新的（planRef）：输入框发之前刚把编辑器里的字交出来（RichText flush → onText），这一帧的 picks 可能还是旧的
    const cur: PlanInput = planRef.current;
    const curPlan: Plan = cur === planInput ? sayPlan : planSay(cur);
    if (curPlan.blocked) {
      toast.error(curPlan.blocked);
      return false;
    }
    // 认定了对谁说（负责人对话、话题页），算出来却交给别人：拦下不发，不把话悄悄交给管家（T1122）
    const stray: string = strayed(fixedTo({ room, topicKey }), curPlan, snap, butlerKey);
    if (stray) {
      toast.error(stray);
      return false;
    }
    // 话题页没点人也没引用：和原来一样，就是对这个话题说
    if (!room && !cur.picks.length && !cur.quote) {
      say(value, maxSeq, files);
      return true;
    }
    const payload: Record<string, unknown> = sayPayload(value, files, cur, curPlan);
    const body: string = typeof payload.text === 'string' ? payload.text : '';
    const target: string | null = curPlan.topicKey;
    if (!target || (!body && !files.length)) return false;
    const id: string = newOpId();
    const files0: PendingFile[] = files.map((f: SayFile) => ({ name: f.name, mime: f.mime, ...(f.mime.startsWith('image/') ? localImage(f.id) ?? {} : {}) }));
    const at: number = Date.now();
    const base: number = maxSeq;
    // 先发请求、下一个任务再画气泡和清掉点名（T1081，同停止按钮）：点击里直接改状态，大厅整段重画排在请求前面
    send.mutate(
      { op_id: id, kind: 'say', topic_key: target, payload },
      { onSuccess: () => patchPending(topicKey, id, { phase: 'sent' }), onError: (e: Error) => patchPending(topicKey, id, { phase: 'failed', error: errorText(e) }) },
    );
    afterSend(() => {
      addPending(topicKey, { id, text: body, at, baseSeq: base, phase: 'sending', ...(files0.length ? { files: files0 } : {}) });
      // 多选只管这一句：发出去就清掉，下一句不自动发给同样几位
      setQuote(null);
      setPicks([]);
      setChosen(null);
      setTrigger(null);
    });
    return true;
  };
  const pickerKeys = (e: KeyLike): boolean => {
    if (!found) return false;
    if (e.key === 'Escape') {
      e.preventDefault();
      setTrigger(null);
      return true;
    }
    if (!found.length) return false;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      setActive((i: number) => (i + (e.key === 'ArrowDown' ? 1 : found.length - 1)) % found.length);
      return true;
    }
    if ((e.key === 'Enter' && !e.metaKey && !e.ctrlKey) || e.key === 'Tab') {
      e.preventDefault();
      pickKey(found[Math.min(active, found.length - 1)].key);
      return true;
    }
    return false;
  };
  const route: ComposerRoute | null = room || canPick ? {
    top: (
      <RouteTop
        plan={sayPlan}
        quote={quote}
        found={found}
        active={Math.min(active, Math.max(0, (found?.length ?? 1) - 1))}
        info={infoOf}
        onPick={pickKey}
        onClearQuote={() => setQuote(null)}
        onInvite={!room && canPick ? invite : undefined}
        hasPicks={picks.length > 0}
      />
    ),
    chip: fixedLead ? null : <RouteChip plan={sayPlan} info={infoOf} here={here} chosen={!!chosen} onIntegrator={(k: string | null) => setChosen(k)} />,
    title: sayPlan.title,
    keys: pickerKeys,
    send: routeSend,
    onTrigger: (t: Trigger | null) => {
      setTrigger(t);
      if (t) setActive(0);
    },
    ...(sayPlan.blocked ? { blocked: sayPlan.blocked } : {}),
  } : null;
  // 回执上的“回复这次协作”：引用带上协作，由它的汇总方接
  const replyCollab = (row: RoomTurn, c: CollabView | undefined): void => {
    if (!c) return;
    const asked: string = c.asks.find((a) => a.to === topicKey)?.text ?? '';
    putQuote({ key: row.key, topic_key: topicKey, ...(row.seq ? { seq: row.seq } : {}), collab: c.key, who: '这次协作', text: asked });
  };
  // 链接里的 ?collab=：滚到那次协作的往返（或回执），展开、闪一下
  const focusCollab: string | null = new URLSearchParams(location.search).get('collab');
  const collabFor = useRef<string>('');
  useEffect(() => {
    // 同 ?seq=：hold 那一帧不定位、不记成定位过，hold 在依赖里（T1120 F1）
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
  // 选中回答里的一段：浮出“引用这段”（只认一条回答之内的字）
  const onMouseUp = (): void => {
    if (!room) return;
    window.setTimeout(() => {
      const s = window.getSelection();
      const words: string = s?.toString().trim() ?? '';
      const node: Node | null | undefined = s?.anchorNode;
      const el: Element | null = node ? (node.nodeType === 1 ? (node as Element) : node.parentElement) : null;
      const host: Element | null | undefined = el?.closest('[data-room-key]');
      const focusEl: Node | null | undefined = s?.focusNode;
      if (!words || !host || !s?.rangeCount || (focusEl && !host.contains(focusEl))) {
        setSel(null);
        return;
      }
      const t: RoomTurn | undefined = roomTurns.find((x: RoomTurn) => x.key === host.getAttribute('data-room-key'));
      if (!t) return;
      const r: DOMRect = s.getRangeAt(0).getBoundingClientRect();
      // 按钮约 96px 宽、居中在选区上方：选区贴着屏幕左右边或顶上时收进来，不被视口裁掉一半（手机上常见，T1156）
      const x: number = Math.min(Math.max(r.left + r.width / 2, 56), window.innerWidth - 56);
      setSel({ x, y: Math.max(r.top - 6, 40), turn: t, text: words });
    }, 0);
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
    return !!t && (isRunning(t) || isWaiting(t));
  };

  // 停止（T765 F2）：点了就写“正在停…”并禁用，直到话题不在跑（running 为假，按钮自己没了）、停止失败或等满了没回音。
  // 停止单用一个 mutation（T1130）：和发言共用时，停止的 POST 还没回来又发了一句，react-query 只回调最后一次，停止的 onSuccess
  // 丢了，posted 一直是 false，这个话题的停止钮就一直锁着。
  // 记下点的时候在跑的是哪个任务（job）：“正在停…”只对它算，停下后排着的接着开跑、或 15 秒内新开一轮，停止钮照常能点（Neon 评审 #3、#6）
  const stopSend = useSendOutbox();
  const [stopOp, setStopOp] = useState<{ id: string; posted: boolean; job: string } | null>(null);
  const stopTr = useTrackedOp(stopOp?.id);
  // 没发出去的停止（请求失败可能比下面那个 0 毫秒的定时器还早回来，不记下就会被它复活成永远锁着的“正在停…”）和这一帧里刚点过的
  const stopFailed = useRef<Set<string>>(new Set());
  const stopClicked = useRef<string>('');
  const liveJob: string = useMemo(() => [...turns].reverse().find((t: TurnView) => t.status === 'running')?.job_id ?? '', [turns]);
  // 话题停下了，这次停止就办完了（T1130）
  useEffect(() => {
    if (!running) setStopOp(null);
  }, [running]);
  // 回执办成后最多锁 15 秒：到点重画一次，不靠别的数据刚好变了才放开
  useEffect(() => {
    if (!stopOp || stopTr?.phase !== 'done') return undefined;
    const timer: number = window.setTimeout(() => setStopOp((cur) => (cur?.id === stopOp.id ? null : cur)), Math.max(0, 15000 - (Date.now() - stopTr.at)));
    return () => window.clearTimeout(timer);
  }, [stopOp, stopTr?.phase, stopTr?.at]);
  const stop = (): void => {
    if (stopClicked.current) return; // 同一帧里连点：只发一条
    const id: string = newOpId();
    const job: string = liveJob;
    stopClicked.current = id;
    const settled = (): void => {
      if (stopClicked.current === id) stopClicked.current = '';
    };
    stopSend.mutate(
      // 专项页负责人的对话看的是大厅的轮次：带上 room，回执后连大厅一起取（Covey 不认这个键，照旧停）
      { op_id: id, kind: 'stop', topic_key: topicKey, payload: room?.lead ? { room: true } : {} },
      {
        onSuccess: () => {
          settled();
          setStopOp({ id, posted: true, job });
        },
        onError: (e: Error) => {
          settled();
          stopFailed.current.add(id);
          setStopOp((cur) => (cur?.id === id ? null : cur));
          toast.error(opWords('unsent', errorText(e)));
        },
      },
    );
    // 点击里直接 setState 会在请求发出去之前先整页重画一遍（话题页很大，慢机器上晚发几百毫秒；微任务里 setState 也一样，
    // React 当它是点击里的更新）：放到下一个任务，请求发出以后再写“正在停…”；已经失败了的不写
    window.setTimeout(() => setStopOp((cur) => (stopFailed.current.has(id) || cur?.id === id ? cur : { id, posted: false, job })), 0);
  };
  // 专项页里点开的成员话题也有配置栏（话题页由 TopicPage 给）：和话题页一样能换配置。
  // v36：专项页里只看这位负责人的那部分也有负责人的配置栏（同飞书专项卡上的「换配置」）；忙不忙只看负责人自己（这一路里还有专项话题的轮次）
  const leadBusy: boolean = (!!topic && (isRunning(topic) || toneOf(topic) === 'queued'))
    || roomTurns.some((t: RoomTurn) => t.topic_key === topicKey && t.status === 'running');
  const ownConfig: React.ReactNode = mode === 'topic' && !butler && topic?.kind === 'topic'
    ? <ConfigBar topic={topic} workspace={data?.topic.workspace ?? ''} busy={running || toneOf(topic) === 'queued'} />
    : room?.lead && !butler && topic?.kind === 'lead'
      ? <ConfigBar topic={topic} workspace={tq.data?.topic.workspace ?? ''} busy={leadBusy} />
      : undefined;
  // 大厅里负责人停住的那一轮点「换个模型」（v36 how=switch）：这一页没有它的配置栏，就去它的专项页展开（?switch=1）。
  // 已经在这位负责人的对话里还打不开（设置里还没有模型目录），就照旧说去飞书（专项卡上的「换配置」）
  const nav = useNavigate();
  const leadSwitch = (key: string): (() => void) | undefined => {
    const t: SnapshotTopic | undefined = turnTopic(key);
    if (room?.lead || t?.kind !== 'lead' || !t.project_key) return undefined;
    const to: string = `/projects/${encodeURIComponent(t.project_key)}/chat?switch=1`;
    return () => { void nav(to); };
  };
  const stopPending: boolean = outbox.some((o: OutboxView) => o.kind === 'stop' && o.state === 'new');
  // Covey 推来“已请求停止、还没停下”（v58，记录是 cancel_requested；刷新、别的窗口、飞书卡上点的停止也一样）
  const askedStop: boolean = running && (!!topic?.progress?.stopping || turns.some((t: TurnView) => t.status === 'running' && !!t.stopping));
  // 回执到了话题却还显示在跑（Covey 的新状态晚一步推来）也算正在停，最多再等 15 秒
  const stopping: boolean = stopPending || askedStop || (!!stopOp && (!stopOp.job || stopOp.job === liveJob)
    && (!stopOp.posted || stopTr?.phase === 'waiting' || (stopTr?.phase === 'done' && running && Date.now() - stopTr.at < 15000)));

  if (isError && !data) {
    return (
      <div className="conv" style={{ placeItems: 'center', display: 'grid', textAlign: 'center' }}>
        <div>
          <p style={{ color: 'var(--fail)' }}>{errorText(error)}</p>
          <button type="button" className="btn" onClick={() => refetch()}>重试</button>
        </div>
      </div>
    );
  }
  const recentOps: OutboxView[] = outbox
    .filter((o: OutboxView) => o.kind !== 'say' && o.kind !== 'seen')
    .filter((o: OutboxView) => (o.state === 'done' ? (ageMs(o.created_at) ?? 0) < 60000 : o.state === 'failed' ? (ageMs(o.created_at) ?? 0) < 30 * 60000 : true))
    .slice(0, 3);
  const waiting: boolean = !!asking || (!!topic && isWaiting(topic));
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
      (panel?.querySelector<HTMLElement>('[data-missing="1"]') ?? panel)?.scrollIntoView({ block: 'center', behavior: 'smooth' });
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

  return (
    <div className="conv">
      {head}
      {room?.lead && asking ? <AskBand q={asking} /> : null}
      <div className="feedwrap">
      <div
        // 对话都从顶上排（T1070：以前电脑上贴底排，消息少时顶上空一大块）；对话还没到时占位撑满（T1002：以前占位贴底，对话一到整块从底下跳到顶上）
        className={`feed${loaded ? '' : ' wait'}`}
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
          {(hold ? NO_GROUPS : shown).map((g: Group, si: number) => {
            const gi: number = si + start;
            const rt = g.agent as RoomTurn | null;
            // 大厅：第一条未读前的分界线
            const line: React.ReactNode = lineKey && g.agent?.key === lineKey ? <UnreadLine /> : null;
            if (rt?.synth === 'collab') {
              return <CollabBlock key={rt.key} c={collabMap.get(rt.ref ?? '')} seq={rt.seq} snap={snap} butler={butlerKey} focus={focusCollab === rt.ref} onQuote={putQuote} />;
            }
            if (rt?.synth === 'receipt') {
              const c: CollabView | undefined = collabMap.get(rt.ref ?? '');
              return (
                <CollabReceipt key={rt.key} r={receiptOf(rt, c, topicKey, snap, butlerKey)} rows={rt.rows ?? []} c={c} snap={snap} butler={butlerKey} onReply={() => replyCollab(rt, c)} />
              );
            }
            if (room && rt?.synth === 'project') return <ProjectEvent key={rt.key} t={rt} />;
            if (room && rt?.synth === 'question') {
              // 负责人自己的题就在这页底下（T952）：去答滚过去
              const here: boolean = !!asking && rt.topic_key === room.lead?.key;
              return (
                <React.Fragment key={rt.key}>
                  {line}
                  <QuestionRow t={rt} topic={topicMap.get(rt.topic_key)} butler={rt.topic_key === butlerKey} onAnswer={here ? toQuestion : undefined} />
                </React.Fragment>
              );
            }
            if (g.agent && g.agent.role === 'event') {
              return (
                <div className="mem" key={g.agent.key} data-seq={g.agent.seq} style={{ justifyContent: 'center', margin: '8px 0' }}>
                  <span>{g.agent.body}</span>
                  <span className="t3">{hhmm(g.agent.started_at ?? g.agent.ended_at)}</span>
                </div>
              );
            }
            const folded: boolean = !!g.agent && g.n <= foldBelow && !expanded.has(g.n) && hl !== g.agent.seq;
            if (folded && g.agent) {
              const first: string = g.agent.body.replace(/[#>*`|_-]+/gu, ' ').replace(/\s+/gu, ' ').trim().slice(0, 60);
              return (
                <button
                  type="button"
                  key={g.agent.key}
                  className="old"
                  data-seq={g.agent.seq}
                  style={{ display: 'block', width: '100%', textAlign: 'left', cursor: 'pointer' }}
                  aria-expanded="false"
                  onClick={() => setExpanded((cur: Set<number>) => new Set([...cur, g.n]))}
                >
                  <span className="tl1">
                    <ChevronRight style={{ width: 14 }} />
                    <b style={{ color: 'var(--t1)' }}>第 {g.n} 轮</b>
                    <span style={{ flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--t2)' }}>{first}</span>
                    <span>{g.agent.seconds ? fmtDur(g.agent.seconds, false) : ''}</span>
                    <span>{hhmm(g.agent.started_at)}</span>
                  </span>
                </button>
              );
            }
            return (
              <React.Fragment key={g.agent?.key ?? `o${gi}`}>
                {mode === 'topic' ? (
                  <ChatRound
                    owner={g.owner}
                    agent={g.agent}
                    hl={hl}
                    who={topicWho}
                    avatar={faceEl(topicFace)}
                    fail={g.agent && g.agent.status === 'failed' ? (() => {
                      const ag: TurnView = g.agent;
                      const actionable: boolean = ag.seq === lastAgentSeq && !running && !asking;
                      const pressing: boolean = !topic || stopPressing(topic);
                      const canSwitch: boolean = topic?.kind === 'topic';
                      return keep(`tf|${oid(ag)}|${topicKey}|${actionable ? 1 : 0}|${pressing ? 1 : 0}|${canSwitch ? 1 : 0}`, () => (
                        <FailBox failure={ag.failure} turn={ag} topicKey={topicKey} actionable={actionable} pressing={pressing} canSwitch={canSwitch} />
                      ));
                    })() : undefined}
                    hideBody={!!g.agent && stopWords(g.agent)}
                    topicKey={topicKey}
                  />
                ) : room && rt && g.agent && speaker(rt, snap, butlerKey).kind === 'topic' ? (
                  <>
                    {line}
                    <RelayTurn t={rt} topic={topicMap.get(rt.topic_key)} hl={hl === rt.seq} onQuote={quoteFn(rt)} />
                  </>
                ) : room ? (
                  <>
                    {g.owner.map((o: TurnView) => (
                      <OwnerBubble key={o.key} o={o} answers={g.agent?.answers} hl={hl === o.seq} route={routeEl(o as RoomTurn)} />
                    ))}
                    {line}
                    {g.agent && rt ? (() => {
                      const ag: TurnView = g.agent;
                      const sp: Speaker = speaker(rt, snap, butlerKey);
                      const failed: boolean = ag.status === 'failed' && !!ag.failure;
                      const actionable: boolean = failed && roomLast.get(rt.topic_key) === rt.key && !busyTopic(rt.topic_key);
                      const sw: string = failed && !room?.lead && turnTopic(rt.topic_key)?.kind === 'lead' ? (turnTopic(rt.topic_key)?.project_key ?? '') : '';
                      return (
                        <AgentTurn
                          turn={ag}
                          hl={hl === ag.seq}
                          who={sp.name}
                          avatar={faceEl(sp)}
                          onQuote={quoteFn(rt)}
                          roomKey={rt.key}
                          brief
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
                  <ChatRound owner={g.owner} agent={g.agent} hl={hl} who={who} />
                )}
              </React.Fragment>
            );
          })}
          <PendingList topicKey={topicKey} turns={turns} outbox={outbox} loaded={loaded} room={!!room} />
          {recentOps.map((o: OutboxView) => (
            <div className="mem" key={o.op_id} role={o.state === 'failed' ? 'alert' : undefined} style={{ justifyContent: 'center', color: o.state === 'failed' ? 'var(--fail)' : undefined }}>
              <span>{opLine(o)}</span>
            </div>
          ))}
          {mode !== 'topic' && !asking && !running && !butler && !turns[turns.length - 1]?.failure && ((!!topic && toneOf(topic) === 'stopped') || turns[turns.length - 1]?.status === 'failed') ? (
            <p className="t3" role="note" style={{ fontSize: 12, textAlign: 'center', margin: '10px 0' }}>这一轮没有做完。在下面写一句话，会开始下一轮。</p>
          ) : null}
          {question ? (
            <div id="a-question">
              <QuestionSlot topicKey={topicKey} form={form} onWrite={focusComposer} />
            </div>
          ) : null}
        </div>
      </div>
      {marks.length > 1 ? (
        <JumpRail marks={marks} feed={box} onJump={(seq: number) => setJump((j) => ({ seq, id: (j?.id ?? 0) + 1, at: location.key }))} />
      ) : null}
      {sel ? <SelectionQuote at={{ x: sel.x, y: sel.y }} onClick={() => quoteOf(sel.turn, sel.text)} /> : null}
      {askSeen ? null : stage === 'unread' ? (
        <button type="button" className="btn sm to-latest to-unread" onClick={toUnread} data-testid="to-unread">
          <ArrowDown /> {U.unreadWords(unread.n)}
        </button>
      ) : stage === 'latest' ? (
        <button type="button" className="btn sm to-latest" onClick={toLatest} data-testid="to-latest">
          <ArrowDown /> 回到最新
        </button>
      ) : null}
      </div>
      {running && topic && !butler ? <LivePill topic={topic} /> : null}
      {/* 话题在等你、题还没画出来时，话题里的一句话就是那道题的回答；负责人不是（和飞书一样，不引用问题卡的话是它新的一轮，题照旧等着；T952） */}
      <Composer
        key={topicKey}
        topicKey={topicKey}
        maxSeq={maxSeq}
        onValue={onText}
        inputRef={input}
        placeholder={waiting && !butler && topic?.kind !== 'lead' ? '写你的回答' : placeholder}
        wordsFor={answering ? (t: string) => composerWords(form, t) : undefined}
        onSubmit={answering ? answerFromComposer : undefined}
        canSubmitFor={answering ? (t: string) => form.complete(t) : undefined}
        launch={launch}
        route={route}
        config={config ?? ownConfig}
        sendLabel={answering ? '提交回答' : '发送'}
        onStop={running && !butler ? stop : undefined}
        stopping={stopping}
        extra={extra !== undefined ? extra : topic?.context && !topic.session ? <ContextMeter used={topic.context.used} limit={ctxLimitOk(topic.context) ? topic.context.limit : 0} /> : undefined}
      />
    </div>
  );
};


