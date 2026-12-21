import React, { startTransition, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { AppWindow, ArrowUpLeft, BookOpen, ChevronLeft, ChevronRight, CornerUpLeft, ExternalLink, FolderInput, FolderOutput, Globe, Link2, ListOrdered, MessageSquarePlus, MoreHorizontal, NotebookPen, PanelRight, Pencil, Pin, Search, Share2, Sparkles, Trash2, UserCheck, UserPlus, X } from 'lucide-react';
import { toast } from 'sonner';
import type { BrowserControl, PendingBranchNote, SnapshotProject, SnapshotResponse, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useBrowserTopicSession } from '@client/src/hooks/use-browser';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { openQuestionsByTopicOf, projectMapOf, topicMapOf, turnsKey, useCatalogRow, useSettings, useSnapshotLive, useSnapshotSelect, useTurns, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { Conversation, useReadonlyStop } from './Conversation';
import { Head } from './Shell';
import { MobileOfflineSlot } from './OfflineBar';
import { formatTopicRulesSub } from './mobileLobby';
import { clearInvalidLastWorkPath, makeWorkTab } from './workTabs';
import { closePaneTab, focusedPaneOf, openBrowserTabBeside, paneTargetPath, parsePaneTarget, replaceTargetInGroup, setWorkTabTitle } from './splitLayout';
import { Pill } from './ui';
import { Sheet } from './m/Sheet';
import { engineText, harnessTitle, toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  isRunningTurn,
  resolveTopicHeadTone,
  resolveTopicRunning,
  selectProjectStatus,
  selectStopPressing,
  selectTopicView,
} from './topicSelectors';
import { MobileProgress, MobileTopicMemory, ProgressRail, TopicOverview } from './TopicOverview';
import { isRepoMode, repoLabel } from './launchRepos';
import { TopicBadge } from './RoleAvatar';
import { SessionChip } from './SessionChip';
import { withTurnsConfig } from '../data/feedPage';
import { firstParagraph, groupRounds, lastAgent, liveEtaDisplay, topicDisplayTitle, type Round } from './topicText';
import { plainStepText, shortenAbsPaths } from './processStream';
import { enterHold, shouldTreatTopicMissing, topicKeyOf } from './topicSlot';
import { headAction, type HeadAction } from './railTabs';
import { copyActionLink, topicActionFlags, topicCustodyFlags, topicHref, useActionCaps, type ActionCaps, type TopicCustodyFlags } from './actions';
import { PinButton, pinnedNow, usePinTopic } from './PinBits';
import { ENDED_PROJECT_MOVE_ERROR, moveTopicToProject, RenameInput, TitleEdit } from './TitleEdit';
import { byMember, groupLine, isLeftGroup, isOutsideTopic, outsideTopicTitle, readonlyWords, starterWords, topicAllows } from './groups';
import { usePaneActive } from '@client/src/lib/keepAlive';
import {
  scrollPaneToQuestion,
  scrollPaneToRecover,
  setTopicPaneActions,
  usePaneContext,
  usePaneId,
  usePaneInSplit,
  usePaneLocation,
  usePaneNavigate,
  usePaneRootRef,
} from './PaneContext';
import { ArchiveFetch, clearTopicFetchSession, fetchFromChat, fetchWanted } from './ArchiveFetch';
import { formatUnsyncedTabTitle, parseTopicHint, readTopicHint, rememberTopicHint, type TopicHint } from './archiveFetchState';
import { branchOriginLabel, buildBranchNewPath, canBranchFromTopic, saveBranchDraft } from './branchContext';
import { MemoryList, useV43TopicEntries } from './MemoryList';
import { OwnerSendTopicBanner } from './OwnerSendCard';
import { TopicDeliveryCapsule } from './TopicDeliveryCapsule';
import { TopicAutoWakeBar, TopicWakeHeadChip } from './TopicAutoWakeBar';
import { WorkerFailoverBar } from './WorkerFailoverBar';
import { briefOf } from './memoryCenter';
import { useTopicOverlayOps } from './sendOp';
import { CUSTODY_WORDS, CustodyPhoneStrip, useTakeOver } from './TopicCustody';
import { TopicHeadMore } from './TopicHeadMore';
import { TopicChip, TopicText } from './TopicChip';
import { canDo } from './webOps';

const BringBackTopicModalLazy = React.lazy(() =>
  import('./ForwardLeadModal').then((m) => ({ default: m.BringBackTopicModal })),
);
const DiscardBranchModalLazy = React.lazy(() =>
  import('./ForwardLeadModal').then((m) => ({ default: m.DiscardBranchModal })),
);
const HandBackModalLazy = React.lazy(() =>
  import('./CustodyHandBack').then((m) => ({ default: m.HandBackModal })),
);

/** 原话题输入框上方的待注入支线背景提示带（附入下一轮背景的并回结论或舍弃参考） */
const PendingBranchBanner: React.FC<{ notes: readonly PendingBranchNote[] | undefined }> = ({ notes }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  if (!notes || !notes.length) return null;
  return (
    <div className="br-pending" role="status" data-testid="pending-branch-banner">
      <div className="br-pending-head">
        <span className="br-pending-title">
          <Sparkles size={13} aria-hidden="true" />
          <span>已附入 {notes.length} 条支线背景，下一轮发送时自动带上</span>
        </span>
        <button
          type="button"
          className="br-pending-toggle"
          onClick={() => setExpanded((v) => !v)}
          data-testid="pending-branch-toggle"
        >
          {expanded ? '收起' : '查看内容'}
        </button>
      </div>
      {expanded ? (
        <div className="br-pending-list" data-testid="pending-branch-list">
          {notes.map((item: PendingBranchNote) => {
            const kindWord: string = item.kind === 'discard_reason' ? '已舍弃参考' : '并回结论';
            return (
              <div key={item.id} className="br-pending-row">
                <div className="br-pending-meta">
                  {item.source_number ? (
                    <TopicChip number={item.source_number} topicKey={item.source_key || undefined} />
                  ) : (
                    '支线'
                  )}
                  {item.source_title ? <> · <TopicText text={item.source_title} /></> : null}（{kindWord}）
                </div>
                <div className="br-pending-tx"><TopicText text={item.text} /></div>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};
import {
  ScopeAutonomyIcon,
  TopicAutonomyChip,
  TopicAutonomyInlinePanel,
  useTopicAutonomySummary,
} from './AutonomyScopeControl';
import { NoteSheet } from './NoteSheet';
import { PanelSheet } from './PanelSheet';
import {
  hasUnreadPanel,
  parsePanelDeepLink,
  resolveTopicPanels,
  withoutTurnSearch,
  withPanelSearch,
  type PanelKeyRef,
} from './panelModel';
import {
  clearPanelTurnFiltersForTopic,
  setActivePanelForTopic,
  setMobilePanelOpen,
  setPanelTurnFilter,
  toggleMobilePanelOpen,
  useMobilePanelOpen,
  usePanelSeenMap,
} from './panelStore';
import './panel.css';
import type { NoteExcerptRequest } from './noteExcerptCtx';
import { buildFeishuExcerptMarkdown, isNotesSupported, isProjectNoteEnded } from './noteModel';
import {
  appendExcerptToNote,
  dispatchNoteComposerInsert,
  setGlobalNoteRailOpen,
  setMobileNoteOpen,
  toggleGlobalNoteRail,
  toggleGlobalRightRail,
  toggleMobileNoteOpen,
  useGlobalNoteRailState,
  useMobileNoteOpen,
  useNoteComposerAppendSignal,
  useNoteEntry,
  useNoteScopeForTopic,
  useStashedExcerpts,
} from './noteStore';

const EMPTY_PROJECTS: readonly SnapshotProject[] = [];
const EMPTY_KEY_SET: ReadonlySet<string> = new Set<string>();

interface TopicSnapSlice {
  snapReady: boolean;
  hasSnapTopic: boolean;
  topic: SnapshotTopic | undefined;
  project: SnapshotProject | undefined;
  hasOpenAsk: boolean;
}

const EMPTY_TOPIC_SLICE: TopicSnapSlice = {
  snapReady: false,
  hasSnapTopic: false,
  topic: undefined,
  project: undefined,
  hasOpenAsk: false,
};

function sameTopicSnapSlice(a: TopicSnapSlice, b: TopicSnapSlice): boolean {
  return a.snapReady === b.snapReady
    && a.hasSnapTopic === b.hasSnapTopic
    && a.topic === b.topic
    && a.project === b.project
    && a.hasOpenAsk === b.hasOpenAsk;
}

/** 手机页头「更多」里的更换专项入口：只在底部面板打开时挂载并读取专项列表，关着时零订阅 */
const MobileTopicMoveEntry: React.FC<{
  t: SnapshotTopic;
  proj: SnapshotProject | undefined;
  caps: ActionCaps;
  onOpen: () => void;
}> = ({ t, proj, caps, onOpen }) => {
  const projects: readonly SnapshotProject[] = useSnapshotSelect(
    (snap: SnapshotResponse) => snap.projects,
    EMPTY_PROJECTS,
    Object.is,
  );
  const tFlags = topicActionFlags(t, caps, projects);
  if (!tFlags.move || (!tFlags.moveOut && tFlags.moveTargets.length === 0)) return null;
  return (
    <button
      type="button"
      className="tm-item"
      data-testid="topic-more-move-open"
      onClick={onOpen}
    >
      <FolderInput aria-hidden="true" />
      <span className="tm-item-tx">
        <span>更换所属专项</span>
        <span className="tm-item-sub">{proj ? `当前：${proj.title}` : '当前：独立话题'}</span>
      </span>
      <ChevronRight className="tm-item-chev" aria-hidden="true" />
    </button>
  );
};

/** 手机页头「更换所属专项」二级面板：展开时才订阅专项列表，>= 8 个目标专项自动激活搜索框 */
const MobileTopicMovePanel: React.FC<{
  t: SnapshotTopic;
  proj: SnapshotProject | undefined;
  caps: ActionCaps;
  moveQuery: string;
  onMoveQuery: (next: string) => void;
  onBack: () => void;
  onClose: () => void;
}> = ({ t, proj, caps, moveQuery, onMoveQuery, onBack, onClose }) => {
  const qc = useQueryClient();
  const projects: readonly SnapshotProject[] = useSnapshotSelect(
    (snap: SnapshotResponse) => snap.projects,
    EMPTY_PROJECTS,
    Object.is,
  );
  const tFlags = topicActionFlags(t, caps, projects);
  const moveQueryTrim: string = moveQuery.trim().toLowerCase();
  const filteredMoveTargets: SnapshotProject[] = moveQueryTrim
    ? tFlags.moveTargets.filter((p: SnapshotProject) => p.title.toLowerCase().includes(moveQueryTrim))
    : tFlags.moveTargets;
  const moveBlockedReason: string = proj && !selectProjectStatus(proj).canCreateTopic
    ? ENDED_PROJECT_MOVE_ERROR
    : '当前话题暂不支持调整归属';
  return (
    <div className="aut-sheet-sub m-move-sub" data-testid="topic-more-move-panel">
      <button type="button" className="aut-sheet-back" onClick={onBack}>
        <ChevronLeft aria-hidden="true" />
        <span>返回更多操作</span>
      </button>
      {!tFlags.move ? (
        <p className="m-move-empty" data-testid="topic-more-move-blocked">{moveBlockedReason}</p>
      ) : (
        <>
          {tFlags.moveTargets.length >= 8 ? (
            <div className="m-proj-search m-move-search">
              <Search aria-hidden="true" />
              <input
                type="search"
                value={moveQuery}
                onChange={(e: React.ChangeEvent<HTMLInputElement>) => onMoveQuery(e.target.value)}
                placeholder="搜目标专项"
                aria-label="搜索目标专项"
                data-testid="topic-more-move-search"
              />
              {moveQuery ? (
                <button
                  type="button"
                  className="m-proj-search-x"
                  aria-label="清空搜索"
                  onClick={() => onMoveQuery('')}
                >
                  <X aria-hidden="true" />
                </button>
              ) : null}
            </div>
          ) : null}
          <div className="tm-list">
            {tFlags.moveOut ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-move-out"
                onClick={() => {
                  moveTopicToProject(qc, t, null, undefined, proj);
                  onClose();
                }}
              >
                <FolderOutput aria-hidden="true" />
                <span className="tm-item-tx"><span>移出专项</span></span>
              </button>
            ) : null}
            {filteredMoveTargets.map((targetProj: SnapshotProject) => (
              <button
                key={targetProj.key}
                type="button"
                className="tm-item"
                data-testid="topic-more-move-in"
                onClick={() => {
                  moveTopicToProject(qc, t, targetProj.key, targetProj.title, proj);
                  onClose();
                }}
              >
                <FolderInput aria-hidden="true" />
                <span className="tm-item-tx"><span>归入「{targetProj.title}」</span></span>
              </button>
            ))}
            {moveQueryTrim && filteredMoveTargets.length === 0 ? (
              <p className="m-move-empty">没有找到匹配的专项</p>
            ) : !tFlags.moveOut && tFlags.moveTargets.length === 0 ? (
              <p className="m-move-empty">当前没有可归入的活跃专项</p>
            ) : null}
          </div>
        </>
      )}
    </div>
  );
};

/** 网页上只能看的话题（退群或外部直答话题）：说明原因；若 ops 允许停止且正在执行，就地提供停止按钮 */
const ReadOnlyBar: React.FC<{ t: SnapshotTopic }> = ({ t }) => {
  const stopCtx = useReadonlyStop();
  return (
    <div className="g-ro" role="note" data-testid="topic-readonly-bar" data-outside={t.outside ? '1' : undefined}>
      <span>{readonlyWords(t)}</span>
      {stopCtx?.stoppable ? (
        <button
          type="button"
          className="btn sm danger"
          data-testid="readonly-stop-btn"
          disabled={stopCtx.stopping}
          title={stopCtx.stopTitle}
          onClick={stopCtx.onStop}
        >
          {stopCtx.stopping ? stopCtx.stopLabel : '停止'}
        </button>
      ) : null}
      {t.chat?.open_url ? (
        <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">
          {isLeftGroup(t) ? '打开原群查看' : '在飞书打开'}
        </a>
      ) : null}
    </div>
  );
};

/** 页头：桌面保留元信息、专项入口、抽屉钮与主按钮；手机瘦身为 3 槽（← ｜ T 号 + 单行标题 ｜ ⋯ 面板） */
const TopicHead = React.memo(function TopicHead({
  t, proj, qKeys, workspace, turns, turnsReady, running, failed, lastStatus, drawerCount, progressOpen, onOpenDrawer, noteSupported, noteOpen, noteUnsentCount, noteFeishuLinked, onToggleNote, panelCount, panelOpen, panelUnread, onTogglePanel, onInvite, onBranchMerge, branchMergeLabel = '提炼并回', onBranchDiscard, browserControl, onOpenBrowser, custody, onHandBack, onTakeOver,
}: {
  t: SnapshotTopic | undefined;
  proj: SnapshotProject | undefined;
  qKeys: ReadonlySet<string>;
  workspace: string;
  turns: TurnView[];
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  lastStatus?: string;
  drawerCount: string;
  progressOpen: boolean;
  onOpenDrawer: () => void;
  noteSupported: boolean;
  noteOpen: boolean;
  noteUnsentCount: number;
  noteFeishuLinked: boolean;
  onToggleNote: () => void;
  panelCount: number;
  panelOpen: boolean;
  panelUnread: boolean;
  onTogglePanel: () => void;
  onInvite: () => void;
  onBranchMerge?: () => void;
  branchMergeLabel?: string;
  onBranchDiscard?: () => void;
  browserControl?: BrowserControl | null;
  onOpenBrowser?: () => void;
  custody: TopicCustodyFlags;
  onHandBack: () => void;
  onTakeOver: () => void;
}) {
  const desktop: boolean = useIsDesktop();
  const wide: boolean = useIsWide();
  const nav = usePaneNavigate();
  const { paneId, openBranchInSplit } = usePaneContext();
  const paneRoot = usePaneRootRef();
  const caps = useActionCaps();
  const pinTopic = usePinTopic();
  const snapLive: boolean = useSnapshotLive();
  const { data: settings } = useSettings();
  const launch = settings?.data?.launch;
  const [moreOpen, setMoreOpen] = useState<boolean>(false);
  const [renaming, setRenaming] = useState<boolean>(false);
  const [roundsOpen, setRoundsOpen] = useState<boolean>(false);
  const [autonomyInMore, setAutonomyInMore] = useState<boolean>(false);
  const [moveInMore, setMoveInMore] = useState<boolean>(false);
  const [moveQuery, setMoveQuery] = useState<string>('');
  const topicKey: string = t?.key ?? '';
  const overlayOps = useTopicOverlayOps(topicKey);
  // 手机端进入话题即拉取话题规矩（接口带缓存），保证页头「⋯」角标与桌面口径一致计入规矩数
  const v43 = useV43TopicEntries(topicKey, !desktop);
  const ruleCount: number = useMemo(() => (Array.isArray(v43) ? briefOf(v43).total : 0), [v43]);
  const rounds: Round[] = useMemo(() => (moreOpen && !desktop ? groupRounds(turns, t?.round ?? 0).filter((r: Round) => !r.event) : []), [moreOpen, desktop, turns, t?.round]);
  // 仅手机端展开标题栏时显示同专项话题数：窄标量订阅，桌面端恒为 0 不受任何轮询影响
  const projKeyForCount: string = !desktop && proj ? proj.key : '';
  const projTopicTotal: number = useSnapshotSelect(
    (snap: SnapshotResponse): number => {
      if (!projKeyForCount) return 0;
      let recent = 0;
      for (const x of snap.topics) {
        if (x.kind === 'topic' && x.project_key === projKeyForCount) recent += 1;
      }
      const curProj: SnapshotProject | undefined = projectMapOf(snap.projects).get(projKeyForCount);
      return recent + (curProj?.older_topic_count ?? 0);
    },
    0,
    Object.is,
    [projKeyForCount],
  );
  const topicAutonomy = useTopicAutonomySummary(t, proj);
  useEffect(() => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
    setAutonomyInMore(false);
    setMoveInMore(false);
    setMoveQuery('');
  }, [topicKey]);
  if (!t) return <Head title="话题" back="/" />;
  // 共用操作判定（cv/actions.ts）：桌面与手机页头 ⋯ 保持同一套可见性与动作集合（移动目标列表仅在移动子面板打开时懒订阅）
  const tFlags = topicActionFlags(t, caps, EMPTY_PROJECTS);
  const pin = tFlags.pin ? <PinButton t={t} className="btn sm a-hpin" label={desktop} /> : null;
  const isPinnedNow: boolean = pinnedNow(t, overlayOps);
  // 停住的跟看板走，且轮次就绪后与 turns 单源对齐，不再被滞后快照拖回“在做”
  const tn: ToneKey = resolveTopicHeadTone({
    topic: t,
    baseTone: selectTopicView(t, { qKeys, live: snapLive }).tone,
    turnsReady,
    running,
    failed,
    pressing: selectStopPressing(t),
    lastStatus,
    snapLive,
    qKeys,
  });
  const word: string = toneWord(tn);
  // 电脑上“第 N 轮”单独包一层：话题主区窄的时候样式表把它藏掉，只留状态词
  const stateText: React.ReactNode = t.round ? <>{word}<span className="a-hround"> · 第 {t.round} 轮</span></> : word;
  const headEta = liveEtaDisplay(t.progress, { live: snapLive, running: tn === 'running' });
  const started: string = t.started_at ? `${shortTime(t.started_at).split(' ')[0]} 起` : '';
  const place: string = repoLabel(t.repos) || (launch && !isRepoMode(launch) ? workspace : '');
  const meta: string = [groupLine(t), engineText(t), place, started].filter(Boolean).join(' · ');
  const act: HeadAction | null = headAction(tn);
  const shown: HeadAction | null = act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  const canBranchTopic: boolean = canBranchFromTopic(t, Boolean(launch?.supports_branch));
  const openBranchTopic = (): void => {
    const srcHint = {
      key: t.key,
      number: t.number ?? null,
      title: t.title || '',
      ...(t.repos?.length ? { repos: t.repos } : {}),
    };
    saveBranchDraft({ from_topic: t.key, source: srcHint });
    const path: string = buildBranchNewPath({ topicKey: t.key, projectKey: t.project_key });
    const locState = { branchSource: srcHint };
    if (desktop && wide && openBranchInSplit) {
      const target = parsePaneTarget(path);
      if (target && openBranchInSplit(target, { preferRight: true, sourcePaneId: paneId, state: locState })) {
        return;
      }
    }
    void nav(path, { state: locState });
  };
  const origin = t.branched_from;
  const originLabel: string = origin ? branchOriginLabel(origin) : '';
  const go = (): void => {
    if (act?.target === 'question') scrollPaneToQuestion(paneRoot.current);
    else scrollPaneToRecover(paneRoot.current);
  };
  const badgeEl: React.ReactNode = (
    <>
      <Pill tone={tn} text={desktop ? stateText : word} />
      {origin ? (
        <Link
          to={`/topics/${encodeURIComponent(origin.key)}`}
          state={{ topicHint: { number: origin.number, title: origin.title } }}
          onClick={() => rememberTopicHint(origin.key, { number: origin.number, title: origin.title })}
          className="tag a-hfrom"
          data-testid="topic-branched-from"
          title={origin.title
            ? `来自 ${originLabel} · ${origin.title}（点击回到原话题）`
            : `来自 ${originLabel}（点击回到原话题）`}
        >
          <ArrowUpLeft aria-hidden="true" />
          <span>来自 {originLabel}{t.branch?.state === 'merged' ? ' · 已并回' : t.branch?.state === 'discarded' ? ' · 已舍弃' : ''}</span>
        </Link>
      ) : null}
      {desktop && headEta.label ? (
        <span className="a-heta short" title={headEta.tip} data-testid="topic-head-eta">
          {headEta.label}
        </span>
      ) : null}
      <TopicWakeHeadChip topic={t} />
      {/* 群话题与外部直答话题标签：主区窄时比标题先让，全文在「⋯」顶上那一行 */}
      {byMember(t) ? <span className="tag a-htag" data-testid="topic-member-tag" title={starterWords(t)}>{starterWords(t)}</span> : null}
      {isLeftGroup(t) ? <span className="tag a-htag" data-testid="topic-left-tag" title="机器人已不在该群，这个话题只能看和整理">已退群</span> : null}
      {isOutsideTopic(t) ? (
        <span
          className="tag a-htag"
          data-testid="topic-outside-tag"
          title={
            outsideTopicTitle(t)
              ? topicAllows(t, 'say')
                ? `来自「${outsideTopicTitle(t)}」的外部直答话题，可在网页继续对话`
                : `来自「${outsideTopicTitle(t)}」的外部直答话题`
              : topicAllows(t, 'say')
                ? '外部直答话题，可在网页继续对话'
                : '外部直答话题'
          }
        >
          {outsideTopicTitle(t) ? `外部 · ${outsideTopicTitle(t)}` : '外部直答'}
        </span>
      ) : null}
    </>
  );
  const mobileTitle: string = topicDisplayTitle(t, turns) || '未命名话题';
  const artifactNames = new Set<string>();
  for (const turn of turns) {
    for (const a of turn.artifacts ?? []) {
      if (a?.name) artifactNames.add(a.name);
    }
  }
  const artifactCount: number = artifactNames.size;
  const prog = t.progress;
  const planTotal: number = prog?.plan_total ?? t.running?.plan_total ?? 0;
  const planDone: number = prog?.plan_total ? (prog.plan_done ?? 0) : (t.running?.plan_done ?? 0);
  const mobileStepLabel: string = tn === 'running' && planTotal > 0
    ? headEta.label ? `${word} ${planDone}/${planTotal}` : `${word} · 第 ${planDone}/${planTotal} 步`
    : tn === 'running' && t.running?.step_label
      ? headEta.label ? word : `${word} · ${shortenAbsPaths(plainStepText(t.running.step_label))}`
      : t.round
        ? `${word} · 第 ${t.round} 轮`
        : word;
  const mobileSub: React.ReactNode = desktop ? undefined : (
    <>
      <span className={`m-conv-sub-txt tone-${tn}`} data-testid="mobile-topic-status">{mobileStepLabel}</span>
      {headEta.label ? (
        <>
          <span className="m-conv-sub-sep">·</span>
          <span className="m-conv-sub-eta" title={headEta.tip} data-testid="mobile-topic-eta">
            {headEta.label}
          </span>
        </>
      ) : null}
      {topicAutonomy.eligible && topicAutonomy.view && topicAutonomy.view.ownMode !== 'inherit' ? (
        <>
          <span className="m-conv-sub-sep">·</span>
          <span className={`aut-m-sub-tag tone-${topicAutonomy.view.tone}`} data-testid="mobile-topic-autonomy-tag">
            {topicAutonomy.chipLabel}
          </span>
        </>
      ) : null}
      <TopicWakeHeadChip topic={t} compact />
    </>
  );
  const mobileExpand = desktop
    ? undefined
    : (close: () => void): React.ReactNode => (
        <>
          <div className="m-conv-exp-title">
            {t.number ? <TopicBadge number={t.number} /> : null}
            <span>{mobileTitle}</span>
          </div>
          <div className="m-conv-exp-meta">
            {badgeEl}
            {meta ? <span className="m-conv-exp-sub">{meta}</span> : null}
          </div>
          {origin ? (
            <div className="m-conv-proj-row">
              <Link
                to={`/topics/${encodeURIComponent(origin.key)}`}
                state={{ topicHint: { number: origin.number, title: origin.title } }}
                className="m-conv-proj-link"
                data-testid="mobile-expand-branched-from"
                onClick={() => {
                  rememberTopicHint(origin.key, { number: origin.number, title: origin.title });
                  close();
                }}
              >
                <span className="m-conv-proj-link-tx">
                  来自 {originLabel}{origin.title ? ` · ${origin.title}` : ''}
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </Link>
            </div>
          ) : null}
          {proj ? (
            <div className="m-conv-proj-row">
              <Link
                to={`/projects/${encodeURIComponent(proj.key)}`}
                className="m-conv-proj-link"
                data-testid="mobile-proj-jump"
                onClick={close}
              >
                <span className="m-conv-proj-link-tx">专项负责人</span>
                <ChevronRight size={16} aria-hidden="true" />
              </Link>
              <Link
                to={`/projects/${encodeURIComponent(proj.key)}/topics`}
                className="m-conv-proj-link"
                data-testid="mobile-proj-topics-jump"
                onClick={close}
              >
                <span className="m-conv-proj-link-tx">同专项话题（{projTopicTotal}）</span>
                <ChevronRight size={16} aria-hidden="true" />
              </Link>
            </div>
          ) : null}
        </>
      );
  const moreBadgeCount: number = ruleCount + (noteSupported ? noteUnsentCount : 0);
  const moreBadgeLabel: string = [
    ruleCount > 0 ? `${ruleCount} 条规矩` : '',
    noteSupported && noteUnsentCount > 0 ? `${noteUnsentCount} 条待发笔记` : '',
  ]
    .filter(Boolean)
    .join('，');
  const closeMore = (): void => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
    setAutonomyInMore(false);
    setMoveInMore(false);
    setMoveQuery('');
  };
  const mobileBackFallback: string = t.project_key ? `/projects/${encodeURIComponent(t.project_key)}` : '/';
  return (
    <>
      <Head
        title={desktop ? <TitleEdit t={t} /> : mobileTitle}
        mSub={mobileSub}
        mExpand={mobileExpand}
        mExpandLabel={proj ? '展开完整标题与所属专项' : '展开完整标题'}
        back={desktop ? undefined : mobileBackFallback}
        tags={t.number ? <TopicBadge number={t.number} /> : undefined}
        badge={desktop ? badgeEl : undefined}
        right={
          desktop ? (
            // 次要操作带 data-fold：话题主区变窄时 desktop-v3.css 按宽度把它们一颗颗藏起来，收进「⋯」（TopicHeadMore）
            <span className="a-hmeta">
              <span className="a-hmeta-tx" title={meta || undefined}>{meta}</span>
              {t.project_key ? (
                <Link className="btn sm" data-fold="proj" to={`/projects/${encodeURIComponent(t.project_key)}`}>
                  <Share2 /> 在专项里看
                </Link>
              ) : null}
              {t.chat?.open_url ? <a className="btn sm" data-fold="chat" href={t.chat.open_url} target="_blank" rel="noreferrer">在飞书打开</a> : null}
              {pin ? <span className="a-hfold" data-fold="pin">{pin}</span> : null}
              {topicAutonomy.eligible ? (
                <span className="a-hfold" data-fold="autonomy">
                  <TopicAutonomyChip topic={t} project={proj} />
                </span>
              ) : null}
              {custody.handBack ? (
                <span className="a-hfold a-hcust" data-fold="custody">
                  <span className="a-hcust-st">{CUSTODY_WORDS.owner}</span>
                  <button
                    type="button"
                    className="btn sm"
                    disabled={Boolean(custody.handBackBlocked)}
                    title={custody.handBackBlocked || `${CUSTODY_WORDS.owner}；${CUSTODY_WORDS.handBackSub}`}
                    onClick={onHandBack}
                    data-testid="topic-custody-handback"
                  >
                    <CornerUpLeft size={13} aria-hidden="true" />
                    <span>{CUSTODY_WORDS.handBack}</span>
                  </button>
                </span>
              ) : null}
              {t.session && (!isOutsideTopic(t) || topicAllows(t, 'say')) ? (
                <span className="a-hfold" data-fold="sess">
                  <SessionChip topic={t} />
                </span>
              ) : null}
              {onBranchMerge ? (
                <button
                  type="button"
                  className="btn sm"
                  data-fold="branch_merge"
                  onClick={onBranchMerge}
                  data-testid="topic-branch-merge-btn"
                  title={branchMergeLabel === '带回原话题' ? `把结论带回 ${originLabel}` : `提炼支线结论并回 ${originLabel}`}
                >
                  <Sparkles size={13} aria-hidden="true" />
                  <span>{branchMergeLabel}</span>
                </button>
              ) : null}
              {onBranchDiscard ? (
                <button
                  type="button"
                  className="btn sm"
                  data-fold="branch_discard"
                  onClick={onBranchDiscard}
                  data-testid="topic-branch-discard-btn"
                  title="舍弃并归档收起这条支线"
                >
                  <Trash2 size={13} aria-hidden="true" />
                  <span>舍弃</span>
                </button>
              ) : null}
              <button
                type="button"
                className={`btn sm tdr-btn${progressOpen ? ' is-on' : ''}`}
                data-fold="drawer"
                aria-pressed={progressOpen}
                onClick={onOpenDrawer}
                data-testid="topic-drawer-open"
              >
                <PanelRight aria-hidden="true" />
                <span>进度与产物</span>
                {drawerCount ? <span className="tdr-n">{drawerCount}</span> : null}
              </button>
              <TopicHeadMore
                t={t}
                project={proj}
                title={mobileTitle}
                meta={meta}
                drawerCount={drawerCount}
                canPin={tFlags.pin}
                canCopyLink={tFlags.copyLink}
                onOpenDrawer={onOpenDrawer}
                onInvite={t.kind === 'topic' && !isOutsideTopic(t) && topicAllows(t, 'say') ? onInvite : undefined}
                onBranchTopic={canBranchTopic ? openBranchTopic : undefined}
                onBranchMerge={onBranchMerge}
                branchMergeLabel={branchMergeLabel}
                onBranchDiscard={onBranchDiscard}
                custody={custody}
                onHandBack={onHandBack}
                onTakeOver={onTakeOver}
              />
              {noteSupported ? (
                <button
                  type="button"
                  className={`btn sm nr-open-btn${noteOpen ? ' is-on' : ''}`}
                  onClick={onToggleNote}
                  aria-pressed={noteOpen}
                  aria-label={noteUnsentCount > 0 ? `精读笔记（${noteUnsentCount} 条待发）` : '精读笔记'}
                  data-testid="topic-note-open"
                  title={noteFeishuLinked ? '旁栏精读笔记（已关联飞书文档）' : '打开旁栏精读笔记'}
                >
                  <NotebookPen strokeWidth={1.6} aria-hidden="true" />
                  <span className="nr-open-tx">笔记</span>
                  {noteUnsentCount > 0 ? <span className="nr-open-n short">{noteUnsentCount}</span> : null}
                  {noteFeishuLinked ? <span className="nr-open-dot" aria-label="已关联飞书文档" /> : null}
                </button>
              ) : null}
              {panelCount > 0 ? (
                <button
                  type="button"
                  className={`btn sm pa-open-btn${panelOpen ? ' is-on' : ''}`}
                  onClick={onTogglePanel}
                  aria-pressed={panelOpen}
                  aria-label={panelUnread ? '插件面板（有新事件）' : '插件面板'}
                  data-testid="topic-panel-open"
                  title={panelCount > 1 ? `打开插件面板（共 ${panelCount} 个）` : '打开插件面板'}
                >
                  <AppWindow strokeWidth={1.6} aria-hidden="true" />
                  <span>面板</span>
                  {panelCount > 1 ? <span className="nr-open-n short">{panelCount}</span> : null}
                  {panelUnread ? <span className="pa-tab-dot" aria-hidden="true" /> : null}
                </button>
              ) : null}
              {browserControl && onOpenBrowser ? (
                <button
                  type="button"
                  className="btn sm"
                  onClick={onOpenBrowser}
                  data-testid="topic-browser-open"
                  title="打开或聚焦该话题的网页签"
                >
                  <Globe size={13} aria-hidden="true" />
                  <span>{browserControl === 'need_human' ? '接手网页' : '网页签'}</span>
                </button>
              ) : null}
              {shown ? <button type="button" className="btn pri sm a-hact" onClick={go}>{shown.label}</button> : null}
            </span>
          ) : (
            <>
              {browserControl === 'need_human' && onOpenBrowser ? (
                <button
                  type="button"
                  className="m-hdr-art-btn is-urgent"
                  data-testid="mobile-browser-btn"
                  aria-label="接手网页签"
                  onClick={onOpenBrowser}
                >
                  <Globe aria-hidden="true" />
                  <span>接手</span>
                </button>
              ) : null}
              {panelCount > 0 ? (
                <button
                  type="button"
                  className={`pa-mhdr-btn${panelOpen ? ' is-on' : ''}`}
                  data-testid="mobile-panel-btn"
                  aria-label={panelUnread ? '插件面板（有新事件）' : '插件面板'}
                  aria-pressed={panelOpen}
                  onClick={onTogglePanel}
                >
                  <AppWindow aria-hidden="true" />
                  <span>面板</span>
                  {panelUnread ? <span className="pa-tab-dot" aria-hidden="true" /> : null}
                </button>
              ) : null}
              <button
                type="button"
                className="mtop-more"
                aria-label="话题更多操作"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
                data-testid="topic-more-btn"
              >
                <MoreHorizontal aria-hidden="true" />
                {moreBadgeCount > 0 ? <span className="mtop-more-dot" aria-label={moreBadgeLabel}>{moreBadgeCount}</span> : null}
              </button>
            </>
          )
        }
      />
      {!desktop ? <MobileOfflineSlot /> : null}
      {!desktop ? <CustodyPhoneStrip flags={custody} onHandBack={onHandBack} /> : null}
      {!desktop && origin ? (
        <div className="br-strip" data-testid="mobile-topic-branched-from">
          <div className="br-strip-left">
            <Link
              to={`/topics/${encodeURIComponent(origin.key)}`}
              state={{ topicHint: { number: origin.number, title: origin.title } }}
              onClick={() => rememberTopicHint(origin.key, { number: origin.number, title: origin.title })}
              className="br-strip-link"
            >
              <ArrowUpLeft size={14} aria-hidden="true" />
              <span>来自 {originLabel}{origin.title ? ` · ${origin.title}` : ''}</span>
            </Link>
            {t.branch?.state === 'merged' ? <span className="br-strip-state">已并回</span> : null}
          </div>
          {onBranchMerge || onBranchDiscard ? (
            <div className="br-strip-acts">
              {onBranchMerge ? (
                <button
                  type="button"
                  className="btn sm"
                  onClick={onBranchMerge}
                  data-testid="mobile-branch-merge-btn"
                >
                  <Sparkles size={13} aria-hidden="true" />
                  <span>{branchMergeLabel}</span>
                </button>
              ) : null}
              {onBranchDiscard ? (
                <button
                  type="button"
                  className="btn sm"
                  onClick={onBranchDiscard}
                  data-testid="mobile-branch-discard-btn"
                >
                  <Trash2 size={13} aria-hidden="true" />
                  <span>舍弃</span>
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      {!desktop ? (
        <Sheet
          open={moreOpen}
          onClose={closeMore}
          title={
            autonomyInMore
              ? '话题托管设置'
              : moveInMore
                ? '更换所属专项'
                : t.number
                  ? `T${t.number} ${mobileTitle}`
                  : mobileTitle
          }
        >
          {autonomyInMore && topicAutonomy.eligible ? (
            <div className="aut-sheet-sub" data-testid="topic-more-autonomy-panel">
              <button
                type="button"
                className="aut-sheet-back"
                onClick={() => setAutonomyInMore(false)}
              >
                <ChevronLeft aria-hidden="true" />
                <span>返回更多操作</span>
              </button>
              <TopicAutonomyInlinePanel topic={t} project={proj} onDone={closeMore} onNavigateSettings={closeMore} />
            </div>
          ) : moveInMore ? (
            <MobileTopicMovePanel
              t={t}
              proj={proj}
              caps={caps}
              moveQuery={moveQuery}
              onMoveQuery={setMoveQuery}
              onBack={() => {
                setMoveInMore(false);
                setMoveQuery('');
              }}
              onClose={closeMore}
            />
          ) : (
          <>
          <div className="tm-meta">
            <div className="tm-meta-row">{badgeEl}</div>
            {meta ? <div className="tm-meta-sub">{meta}</div> : null}
            {t.session && (!isOutsideTopic(t) || topicAllows(t, 'say')) ? (
              <div className="tm-sess">
                <span className="tm-sess-lbl">会话上下文</span>
                <SessionChip topic={t} />
              </div>
            ) : null}
          </div>
          {renaming ? (
            <div className="tm-rename-box">
              <RenameInput t={t} onDone={() => setRenaming(false)} hint />
            </div>
          ) : null}
          <div className="tm-list">
            {custody.handBack || custody.takeOver ? (
              <button
                type="button"
                className="tm-item"
                data-testid={custody.handBack ? 'topic-more-custody-handback' : 'topic-more-custody-takeover'}
                disabled={Boolean(custody.handBackBlocked)}
                onClick={() => {
                  closeMore();
                  if (custody.handBack) onHandBack();
                  else onTakeOver();
                }}
              >
                {custody.handBack ? <CornerUpLeft aria-hidden="true" /> : <UserCheck aria-hidden="true" />}
                <span className="tm-item-tx">
                  <span>{custody.handBack ? CUSTODY_WORDS.handBack : CUSTODY_WORDS.takeOver}</span>
                  <span className="tm-item-sub">
                    {custody.handBack
                      ? custody.handBackBlocked || CUSTODY_WORDS.handBackLine
                      : CUSTODY_WORDS.takeOverLine}
                  </span>
                </span>
              </button>
            ) : null}
            {shown ? (
              <button
                type="button"
                className="tm-item pri"
                onClick={() => {
                  closeMore();
                  window.requestAnimationFrame(go);
                }}
              >
                <span className="tm-item-tx"><span>{shown.label}</span></span>
              </button>
            ) : null}
            <button
              type="button"
              className="tm-item"
              data-testid="topic-drawer-open"
              onClick={() => {
                closeMore();
                onOpenDrawer();
              }}
            >
              <PanelRight aria-hidden="true" />
              <span className="tm-item-tx">
                <span>进度与产物</span>
                <span className="tm-item-sub">查看步骤、交付物与改动记录</span>
              </span>
              {drawerCount ? (
                <span className="tm-item-val short">{drawerCount}</span>
              ) : artifactCount ? (
                <span className="tm-item-val short">{artifactCount}</span>
              ) : null}
            </button>
            {topicAutonomy.eligible && topicAutonomy.view ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-autonomy"
                onClick={() => setAutonomyInMore(true)}
              >
                <ScopeAutonomyIcon tone={topicAutonomy.view.tone} />
                <span className="tm-item-tx">
                  <span>托管设置</span>
                  <span className="tm-item-sub">{topicAutonomy.view.sourceLabel}</span>
                </span>
                <span className="tm-item-val short">{topicAutonomy.chipLabel}</span>
              </button>
            ) : null}
            {noteSupported ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-note"
                onClick={() => {
                  closeMore();
                  onToggleNote();
                }}
              >
                <NotebookPen aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>精读笔记</span>
                  <span className="tm-item-sub">记录摘录、要点并同步到飞书文档</span>
                </span>
                {noteUnsentCount > 0 ? <span className="tm-item-val short">{noteUnsentCount} 条</span> : null}
              </button>
            ) : null}
            {panelCount > 0 ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-panel"
                onClick={() => {
                  closeMore();
                  onTogglePanel();
                }}
              >
                <AppWindow aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>插件面板</span>
                  <span className="tm-item-sub">查看工具事件并确认发回对话</span>
                </span>
                {panelCount > 1 ? <span className="tm-item-val short">{panelCount} 个</span> : null}
              </button>
            ) : null}
            {browserControl && onOpenBrowser ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-browser"
                onClick={() => {
                  closeMore();
                  onOpenBrowser();
                }}
              >
                <Globe aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>{browserControl === 'need_human' ? '接手网页' : '网页签'}</span>
                  <span className="tm-item-sub">查看话题正在打开的网页画面并按需接管</span>
                </span>
              </button>
            ) : null}
            {tFlags.pin ? (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  pinTopic(t, !isPinnedNow);
                  closeMore();
                }}
              >
                <Pin aria-hidden="true" />
                <span className="tm-item-tx"><span>{isPinnedNow ? '取消置顶' : '置顶话题'}</span></span>
              </button>
            ) : null}
            {tFlags.rename ? (
              <button type="button" className="tm-item" onClick={() => setRenaming(true)}>
                <Pencil aria-hidden="true" />
                <span className="tm-item-tx"><span>改名</span></span>
              </button>
            ) : null}
            {moreOpen ? (
              <MobileTopicMoveEntry t={t} proj={proj} caps={caps} onOpen={() => setMoveInMore(true)} />
            ) : null}
            {tFlags.copyLink ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-copy-link"
                onClick={() => {
                  copyActionLink(topicHref(t.key));
                  closeMore();
                }}
              >
                <Link2 aria-hidden="true" />
                <span className="tm-item-tx"><span>复制链接</span></span>
              </button>
            ) : null}
            {onBranchMerge ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-branch-merge-menu"
                onClick={() => {
                  closeMore();
                  onBranchMerge();
                }}
              >
                <Sparkles aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>{branchMergeLabel === '带回原话题' ? `带回 ${originLabel}` : `提炼并回 ${originLabel}`}</span>
                  <span className="tm-item-sub">
                    {branchMergeLabel === '带回原话题'
                      ? '把这条支线的结论或摘要发回原话题继续推进'
                      : '把这条支线压成可编辑结论草稿，附入原话题下一轮或立即继续'}
                  </span>
                </span>
              </button>
            ) : null}
            {onBranchDiscard ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-branch-discard-menu"
                onClick={() => {
                  closeMore();
                  onBranchDiscard();
                }}
              >
                <Trash2 aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>舍弃这条支线</span>
                  <span className="tm-item-sub">归档收起不占侧栏，可选给原话题记一句不采纳原因</span>
                </span>
              </button>
            ) : null}
            {canBranchTopic ? (
              <button
                type="button"
                className="tm-item"
                data-testid="topic-more-branch"
                onClick={() => {
                  closeMore();
                  openBranchTopic();
                }}
              >
                <MessageSquarePlus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>带上下文另开话题</span>
                  <span className="tm-item-sub">带上本话题背景另起一条对话，不影响当前进度</span>
                </span>
              </button>
            ) : null}
            {t.kind === 'topic' && !isOutsideTopic(t) && topicAllows(t, 'say') ? (
              <button
                type="button"
                className="tm-item"
                onClick={() => {
                  closeMore();
                  onInvite();
                }}
              >
                <UserPlus aria-hidden="true" />
                <span className="tm-item-tx">
                  <span>请人一起看</span>
                  <span className="tm-item-sub">在输入框里 @ 其他成员或话题协作</span>
                </span>
              </button>
            ) : null}
            {rounds.length > 1 ? (
              <button type="button" className="tm-item" aria-expanded={roundsOpen} onClick={() => setRoundsOpen(!roundsOpen)}>
                <ListOrdered aria-hidden="true" />
                <span className="tm-item-tx"><span>跳转轮次</span></span>
                <span className="tm-item-val short">{rounds.length} 轮</span>
              </button>
            ) : null}
            <Link className="tm-item" to="/settings/memory?scope=topics" onClick={closeMore}>
              <BookOpen aria-hidden="true" />
              <span className="tm-item-tx">
                <span>这个话题的规矩</span>
                <span className="tm-item-sub" data-testid="topic-more-rules-sub">{formatTopicRulesSub(v43, ruleCount)}</span>
              </span>
              {ruleCount > 0 ? <span className="tm-item-val short">{ruleCount}</span> : null}
            </Link>
            {t.project_key ? (
              <Link className="tm-item" to={`/projects/${encodeURIComponent(t.project_key)}`} onClick={closeMore}>
                <Share2 aria-hidden="true" />
                <span className="tm-item-tx"><span>在专项里看</span></span>
              </Link>
            ) : null}
            {t.chat?.open_url ? (
              <a className="tm-item" href={t.chat.open_url} target="_blank" rel="noreferrer" onClick={closeMore}>
                <ExternalLink aria-hidden="true" />
                <span className="tm-item-tx"><span>在飞书打开</span></span>
              </a>
            ) : null}
          </div>
          {roundsOpen && rounds.length > 1 ? (
            <div className="tm-sec">
              <div className="tm-sec-h">跳到指定轮次</div>
              <div className="tm-rounds">
                {[...rounds].reverse().slice(0, 20).map((r: Round) => {
                  const targetSeq: number | undefined = r.owner[0]?.seq ?? r.agent?.seq;
                  const snippet: string = firstParagraph(r.owner[0]?.body || r.agent?.body || '', 36) || '这一轮';
                  if (!targetSeq) return null;
                  return (
                    <button
                      type="button"
                      key={r.n}
                      className="tm-round"
                      onClick={() => {
                        closeMore();
                        void nav(`?seq=${targetSeq}`, { replace: true });
                      }}
                    >
                      <b>第 {r.n} 轮</b>
                      <span>{snippet}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ) : null}
          {ruleCount > 0 && Array.isArray(v43) ? (
            <div className="tm-sec" onClick={closeMore}>
              <MemoryList entries={v43} scope="topics" />
            </div>
          ) : null}
          </>
          )}
        </Sheet>
      ) : null}
    </>
  );
});

const TopicPage: React.FC = () => {
  const loc = usePaneLocation();
  const paneId: string = usePaneId();
  const inSplit: boolean = usePaneInSplit();
  const paneActive: boolean = usePaneActive();
  const paneRoot = usePaneRootRef();
  const nav = usePaneNavigate();
  const routerNav = useNavigate();
  const qc = useQueryClient();
  const topicBoxRef = useRef<HTMLDivElement | null>(null);
  const key: string = topicKeyOf(loc.pathname);
  // 768–1023 的电脑外壳没有右栏：进度和总览照手机放在对话最上面（T1253）
  const wide: boolean = useIsWide();
  const desktop: boolean = useIsDesktop();
  // 仅订阅当前话题、所属专项与本话题是否有待答题切片，无关话题后台轮询零重渲染
  const snapSlice: TopicSnapSlice = useSnapshotSelect(
    (snap: SnapshotResponse): TopicSnapSlice => {
      const hit: SnapshotTopic | undefined = key ? topicMapOf(snap.topics).get(key) : undefined;
      const proj: SnapshotProject | undefined = hit?.project_key
        ? projectMapOf(snap.projects).get(hit.project_key)
        : undefined;
      const openAsks = key ? openQuestionsByTopicOf(snap.questions).get(key) : undefined;
      return {
        snapReady: true,
        hasSnapTopic: Boolean(hit),
        topic: hit,
        project: proj,
        hasOpenAsk: Boolean(openAsks && openAsks.length > 0),
      };
    },
    EMPTY_TOPIC_SLICE,
    sameTopicSnapSlice,
    [key],
  );
  const snapLive: boolean = useSnapshotLive();
  const catalogRow = useCatalogRow(key);
  const hasSnapTopic: boolean = snapSlice.hasSnapTopic;
  const knownOlderTopic: boolean = Boolean(snapSlice.snapReady && snapLive && !hasSnapTopic && catalogRow);
  const { data, isPlaceholderData, isLoading: turnsLoading, isError: turnsError } = useTurns(key, hasSnapTopic || (!fetchWanted(loc.search) && !knownOlderTopic));
  // “去回答”第 0 帧（T1081 三期）：进一个有题在等的话题时，先只画页头、问题卡（快照里的题，能直接点答）和输入框；
  // 对话、总览、配置栏、右栏下一帧（rAF + 低优先级）再补。只在进这个话题的那一下决定，停在页里时来了新题不再“先收起来”
  // 地址带 ?seq=、?turn=、?collab=（要定位到某一轮）时不先收起对话（T1120 F1：收起的那一帧定位找不到目标，放开后落到页底）
  const asking: boolean = snapSlice.hasOpenAsk;
  const holdNow: boolean = enterHold(asking, loc.search);
  // 桌面端进度与产物合入唯一右侧辅助栏（GlobalNoteRail）；手机端用 Base UI Sheet 展示
  const hasRailParam: boolean = new URLSearchParams(loc.search).has('rail');
  const [drawerOpen, setDrawerOpen] = useState<boolean>(!desktop && hasRailParam);
  const [seenKey, setSeenKey] = useState<string>(key);
  const [holdKey, setHoldKey] = useState<string>(holdNow ? key : '');
  const composerAppendSignal = useNoteComposerAppendSignal(key);
  if (seenKey !== key) {
    setSeenKey(key);
    setHoldKey(holdNow ? key : '');
    // 同一个页面实例换了话题（手机不保活话题页，换话题时页面不重挂）：上一个话题开着的抽屉不带过来
    setDrawerOpen(!desktop && hasRailParam);
  }
  const hold: boolean = !!key && holdKey === key;
  useEffect(() => {
    if (!hold) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setHoldKey('')));
    return () => window.cancelAnimationFrame(id);
  }, [hold]);
  const [inviteSignal, setInviteSignal] = useState<number>(0);
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const globalNote = useGlobalNoteRailState();
  const mobileNoteOpen: boolean = useMobileNoteOpen('topic', key);
  const mobilePanelOpen: boolean = useMobilePanelOpen(key);
  const panelSeenMap = usePanelSeenMap();
  const isThisTopicInRail: boolean = Boolean(
    globalNote.open
    && (
      globalNote.activeTarget?.topicKey === key
      || (globalNote.activeTarget?.scope === 'topic' && globalNote.activeTarget.key === key)
    ),
  );
  const noteOpen: boolean = noteSupported && (
    desktop ? isThisTopicInRail && globalNote.railTab === 'notes' : mobileNoteOpen
  );
  const progressOpen: boolean = desktop
    ? isThisTopicInRail && globalNote.railTab === 'progress'
    : drawerOpen;
  const panelOpen: boolean = desktop
    ? isThisTopicInRail && globalNote.railTab === 'panel'
    : mobilePanelOpen;
  useEffect(() => {
    if (!hasRailParam || !key) return;
    if (desktop) {
      setGlobalNoteRailOpen(true, { scope: 'topic', key, topicKey: key }, 'progress');
    } else {
      setMobilePanelOpen(key, false);
      setMobileNoteOpen('topic', key, false);
      setDrawerOpen(true);
    }
  }, [hasRailParam, key, desktop]);
  // 手机保活页失活时同步复位局部抽屉状态
  useEffect(() => {
    if (!paneActive) setDrawerOpen(false);
  }, [paneActive]);
  useEffect(() => {
    if (!paneActive && key) setMobilePanelOpen(key, false);
  }, [paneActive, key]);
  useEffect(() => () => {
    if (key) setMobilePanelOpen(key, false);
  }, [key]);
  const qKeys: ReadonlySet<string> = useMemo(
    () => (snapSlice.hasOpenAsk && key ? new Set<string>([key]) : EMPTY_KEY_SET),
    [snapSlice.hasOpenAsk, key],
  );
  // 精简快照里更早话题没有 config：退回轮次接口回的完整 topic.config（换配置栏照旧有东西画）
  const t: SnapshotTopic | undefined = useMemo(
    () => withTurnsConfig(snapSlice.topic, data?.topic),
    [snapSlice.topic, data?.topic],
  );
  const topicProject: SnapshotProject | undefined = snapSlice.project;
  const topicPanels = useMemo(() => resolveTopicPanels(t), [t]);
  const deepLinkPanel = useMemo(() => parsePanelDeepLink(loc.search), [loc.search]);
  const turnFilter: string = deepLinkPanel?.turnKey ?? '';
  const hasPanel: boolean = topicPanels.length > 0;
  const panelUnread: boolean = useMemo(
    () => hasUnreadPanel(topicPanels, key, panelSeenMap),
    [topicPanels, key, panelSeenMap],
  );
  const deepLinkConsumedRef = useRef<string>('');
  const deepLinkTurnConsumedRef = useRef<string>('');
  const deepLinkKey: string = deepLinkPanel ? `${deepLinkPanel.pluginId}:${deepLinkPanel.panelId}` : '';
  const deepLinkTurn: string = deepLinkPanel?.turnKey ?? '';
  // 在 useLayoutEffect 内同步把深链 ?turn= 接管进 panelStore，早于子组件 useFeedWindow 剥掉一次性 ?turn= 后的下一次渲染
  useLayoutEffect(() => {
    if (!deepLinkPanel || !key) {
      deepLinkTurnConsumedRef.current = '';
      return;
    }
    if (!deepLinkTurn) return;
    const turnSig = `${key}|${deepLinkKey}|${deepLinkTurn}`;
    if (deepLinkTurnConsumedRef.current === turnSig) return;
    deepLinkTurnConsumedRef.current = turnSig;
    setPanelTurnFilter(key, deepLinkPanel.pluginId, deepLinkPanel.panelId, deepLinkTurn);
  }, [deepLinkPanel, deepLinkKey, deepLinkTurn, key]);
  useEffect(() => {
    if (!deepLinkPanel || !key) {
      deepLinkConsumedRef.current = '';
      return;
    }
    // 签名不绑 desktop 断点，防止用户关闭面板后缩窗跨过 768px 误重开
    const sig = `${key}|${deepLinkKey}`;
    if (deepLinkConsumedRef.current === sig) return;
    deepLinkConsumedRef.current = sig;
    setActivePanelForTopic(key, deepLinkPanel);
    if (desktop) {
      setGlobalNoteRailOpen(true, { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key }, 'panel');
    } else {
      setDrawerOpen(false);
      setMobileNoteOpen('topic', key, false);
      setMobilePanelOpen(key, true);
    }
  }, [deepLinkPanel, deepLinkKey, key, desktop, topicProject?.key]);
  const noteScope = useNoteScopeForTopic(key, Boolean(topicProject));
  const activeNoteKey: string = noteScope === 'project' && topicProject ? topicProject.key : key;
  const activeNoteEntry = useNoteEntry(noteScope, activeNoteKey);
  const stashedExcerpts = useStashedExcerpts(noteScope, activeNoteKey);
  const noteUnsentCount: number = stashedExcerpts.length;
  const noteFeishuLinked: boolean = Boolean(
    (activeNoteEntry.loaded ? activeNoteEntry.meta?.feishu : undefined)
    ?? (noteScope === 'project' ? topicProject?.note_meta?.feishu : t?.note_meta?.feishu),
  );
  const noteAllowed: boolean = noteSupported && topicAllows(t, 'note_op');
  const noteReadOnly: boolean = isLeftGroup(t) || Boolean(t && !topicAllows(t, 'note_op'));
  const topicReadOnly: boolean = Boolean(t && !topicAllows(t, 'say'));
  const missingTopic: boolean = shouldTreatTopicMissing({
    pathname: loc.pathname,
    hasTopic: Boolean(t),
    snapReady: snapSlice.snapReady,
    snapLive,
    fetchWanted: fetchWanted(loc.search),
    turnsLoading,
    turnsError,
    hasTurnsTopic: Boolean(data?.topic),
  });
  useEffect(() => {
    if (missingTopic && !catalogRow) clearInvalidLastWorkPath(loc.pathname);
  }, [missingTopic, catalogRow, loc.pathname]);
  const topicHint: TopicHint | null = useMemo(
    () => parseTopicHint(loc.state)
      ?? (key ? readTopicHint(key) : null)
      ?? (catalogRow ? { number: catalogRow.number, title: catalogRow.title } : null),
    [loc.state, key, catalogRow],
  );
  // 带入话题编号与标题（或命中索引）但快照尚未含该话题时，先给页签填友好标题避免闪现十六进制 key
  useEffect(() => {
    if (!hasSnapTopic && key && topicHint) {
      setWorkTabTitle({ type: 'topic', key }, formatUnsyncedTabTitle(topicHint, fetchFromChat(loc.search) ? 'chat' : 'direct'));
    }
  }, [hasSnapTopic, key, topicHint, loc.search]);
  // 更早话题载入进入快照后，同步清理载入会话记录，并在轮次曾停在 404 时立即触发重拉载入对话
  useEffect(() => {
    if (!hasSnapTopic || !key) return;
    clearTopicFetchSession(key);
    if (turnsError) {
      void qc.invalidateQueries({ queryKey: turnsKey(key) });
    }
  }, [hasSnapTopic, turnsError, key, qc]);
  const turnsReady: boolean = !!data && !isPlaceholderData;
  const turns: TurnView[] = turnsReady ? (data?.turns ?? []) : [];
  const noteDisplayTitle: string = (t ? topicDisplayTitle(t, turns) : '') || '话题';
  const last: TurnView | undefined = lastAgent(turns);
  const hasRunningTurn: boolean = turns.some(isRunningTurn);
  const running: boolean = turnsReady
    ? hasRunningTurn
    : resolveTopicRunning({ turnsReady: false, turns, snapTopic: t, qKeys });
  const failed: boolean = !running && isFailedTurn(last?.status);
  const workspace: string = data?.topic?.workspace ?? '';
  const hn: string = harnessTitle(t) || '它';
  const placeholder: string = running
    ? isOutsideTopic(t)
      ? desktop ? '写后续说明（与当前轮去向不同将排在后面单独跑）' : '写后续说明…'
      : desktop ? `补充说明，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}将在本轮看到` : '补充说明…'
    : desktop ? `发消息给 ${hn}，开启新一轮` : '发消息…';
  const drawerCount: string = t?.progress?.plan_total
    ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total}`
    : '';
  const openDrawer = useCallback((): void => {
    if (desktop) {
      toggleGlobalRightRail(
        { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key },
        'progress',
      );
    } else {
      setMobilePanelOpen(key, false);
      setMobileNoteOpen('topic', key, false);
      setDrawerOpen(true);
    }
  }, [desktop, key, topicProject?.key]);
  const onToggleNote = useCallback((): void => {
    if (desktop) {
      toggleGlobalNoteRail({
        scope: 'topic',
        key,
        topicKey: key,
        projectKey: topicProject?.key,
      });
    } else {
      setDrawerOpen(false);
      setMobilePanelOpen(key, false);
      toggleMobileNoteOpen('topic', key);
    }
  }, [desktop, key, topicProject?.key]);
  const onTogglePanel = useCallback((): void => {
    if (desktop) {
      const closing: boolean = panelOpen;
      toggleGlobalRightRail(
        { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key },
        'panel',
      );
      if (closing) {
        clearPanelTurnFiltersForTopic(key);
        if (parsePanelDeepLink(loc.search)) {
          void nav(`${loc.pathname}${withPanelSearch(loc.search, null, { clearTurn: true })}${loc.hash}`, { replace: true });
        }
      }
    } else {
      setDrawerOpen(false);
      setMobileNoteOpen('topic', key, false);
      const nextOpen: boolean = toggleMobilePanelOpen(key);
      if (!nextOpen) {
        clearPanelTurnFiltersForTopic(key);
        if (parsePanelDeepLink(loc.search)) {
          void nav(`${loc.pathname}${withPanelSearch(loc.search, null, { clearTurn: true })}${loc.hash}`, { replace: true });
        }
      }
    }
  }, [desktop, panelOpen, key, topicProject?.key, loc.pathname, loc.search, loc.hash, nav]);
  const onCloseMobilePanel = useCallback((): void => {
    setMobilePanelOpen(key, false);
    clearPanelTurnFiltersForTopic(key);
    if (parsePanelDeepLink(loc.search)) {
      void nav(`${loc.pathname}${withPanelSearch(loc.search, null, { clearTurn: true })}${loc.hash}`, { replace: true });
    }
  }, [key, loc.pathname, loc.search, loc.hash, nav]);
  const onSelectMobilePanel = useCallback((nextPanel: PanelKeyRef): void => {
    if (!key) return;
    clearPanelTurnFiltersForTopic(key);
    void nav(`${loc.pathname}${withPanelSearch(loc.search, nextPanel, { clearTurn: true })}${loc.hash}`, { replace: true });
  }, [key, loc.pathname, loc.search, loc.hash, nav]);
  const onClearMobileTurnFilter = useCallback((): void => {
    clearPanelTurnFiltersForTopic(key);
    if (new URLSearchParams(loc.search).has('turn')) {
      void nav(`${loc.pathname}${withoutTurnSearch(loc.search)}${loc.hash}`, { replace: true });
    }
  }, [key, loc.pathname, loc.search, loc.hash, nav]);
  const onCloseMobileNote = useCallback((): void => {
    setMobileNoteOpen('topic', key, false);
  }, [key]);
  const onInsertComposer = useCallback((markdown: string): void => {
    if (!markdown.trim() || !key) return;
    dispatchNoteComposerInsert(key, markdown);
  }, [key]);
  const onNoteExcerpt = useCallback((req: NoteExcerptRequest): void => {
    const excerptMd: string = buildFeishuExcerptMarkdown({
      heading: req.heading,
      text: req.text,
      kind: req.kind,
    });
    if (!excerptMd) return;
    const targetScope = noteScope;
    const targetKey = targetScope === 'project' && topicProject ? topicProject.key : key;
    if (targetScope === 'topic' && noteReadOnly) {
      toast.error(isLeftGroup(t) ? '机器人已不在该群，无法修改当前话题笔记' : '当前话题在网页上暂不支持修改笔记');
      return;
    }
    if (targetScope === 'project' && isProjectNoteEnded(topicProject)) {
      toast.error('本专项已结束，无法修改专项总记');
      return;
    }
    void appendExcerptToNote(
      targetScope,
      targetKey,
      {
        excerpt: excerptMd,
        sourceTopicKey: req.topicKey || key,
        sourceSeq: req.origSeq ?? req.seq,
        heading: req.heading,
        openRailTarget: desktop
          ? { scope: 'topic', key, topicKey: key, projectKey: topicProject?.key }
          : undefined,
        openMobile: !desktop,
      },
      qc,
    ).then((res) => {
      if (res.mode === 'feishu') {
        toast.success(targetScope === 'project' ? '已追加到专项总记飞书文档' : '已追加到话题飞书笔记');
      } else if (res.mode === 'stashed') {
        toast.message('已暂存摘录，请在右侧创建或关联飞书文档后自动带入');
      } else if (res.timeout) {
        toast.message(res.message);
      } else {
        toast.error(res.message);
      }
    });
  }, [key, noteScope, topicProject, noteReadOnly, t, desktop, qc]);
  const triggerInvite = useCallback((): void => setInviteSignal((n: number) => n + 1), []);
  const browserAllowed: boolean = topicAllows(t, 'browser_op');
  const browserSession = useBrowserTopicSession(key);
  const openTopicBrowser = useCallback((): void => {
    if (!key) return;
    if (!desktop) {
      void nav(`/browser/${encodeURIComponent(key)}`);
      return;
    }
    const next = openBrowserTabBeside(
      makeWorkTab('browser', key, {
        title: browserSession?.title || undefined,
        browser: {
          url: browserSession?.url ?? '',
          controlMode: browserSession?.control === 'agent' ? 'cua' : 'human',
          boundTopicKey: key,
          ...(browserSession ? { control: browserSession.control } : {}),
        },
      }),
    );
    void nav(paneTargetPath(focusedPaneOf(next).target));
  }, [key, desktop, browserSession, nav]);
  const splitHeadAction: HeadAction | null = useMemo(() => {
    if (!t) return null;
    const tn: ToneKey = resolveTopicHeadTone({
      topic: t,
      baseTone: selectTopicView(t, { qKeys, live: snapLive }).tone,
      turnsReady,
      running,
      failed,
      pressing: selectStopPressing(t),
      lastStatus: last?.status,
      snapLive,
      qKeys,
    });
    const act: HeadAction | null = headAction(tn);
    return act && topicAllows(t, act.target === 'question' ? 'answer' : 'recover') ? act : null;
  }, [t, qKeys, snapLive, turnsReady, running, failed, last?.status]);
  const splitHeadTargetRef = useRef<HeadAction['target'] | null>(null);
  splitHeadTargetRef.current = splitHeadAction?.target ?? null;
  const runSplitHeadAction = useCallback((): void => {
    if (splitHeadTargetRef.current === 'question') scrollPaneToQuestion(paneRoot.current);
    else if (splitHeadTargetRef.current) scrollPaneToRecover(paneRoot.current);
  }, [paneRoot]);
  const { openBranchInSplit } = usePaneContext();
  const [branchMergeOpen, setBranchMergeOpen] = useState<boolean>(false);
  const [branchDiscardOpen, setBranchDiscardOpen] = useState<boolean>(false);
  const [handBackOpen, setHandBackOpen] = useState<boolean>(false);
  useEffect(() => {
    setBranchMergeOpen(false);
    setBranchDiscardOpen(false);
    setHandBackOpen(false);
  }, [key]);
  const custody: TopicCustodyFlags = useMemo(() => topicCustodyFlags(t, topicProject, webOps), [t, topicProject, webOps]);
  const openHandBack = useCallback((): void => setHandBackOpen(true), []);
  const takeOver = useTakeOver(key);
  const splitLaunchSupported: boolean = Boolean(useSettings().data?.data?.launch?.supports_branch);
  const canSplitBranch: boolean = canBranchFromTopic(t, splitLaunchSupported);
  const isActiveBranch: boolean = Boolean(t?.branched_from && t.kind === 'topic' && t.branch?.state !== 'discarded' && !t.caps?.readonly_reason);
  const supportsBranchDistill: boolean = Boolean(isActiveBranch && canDo(webOps, 'branch_distill') && topicAllows(t, 'branch_distill'));
  const supportsBranchMerge: boolean = Boolean(isActiveBranch && canDo(webOps, 'branch_merge') && topicAllows(t, 'branch_merge'));
  const legacyBranchBringBack: boolean = Boolean(isActiveBranch && !canDo(webOps, 'branch_merge') && canDo(webOps, 'say') && topicAllows(t, 'say'));
  const canBranchMerge: boolean = supportsBranchMerge || legacyBranchBringBack;
  const canBranchDiscard: boolean = Boolean(isActiveBranch && canDo(webOps, 'branch_discard') && topicAllows(t, 'branch_discard'));
  const branchMergeLabel: string = supportsBranchDistill ? '提炼并回' : '带回原话题';
  const triggerBranchMerge = useCallback((): void => setBranchMergeOpen(true), []);
  const triggerBranchDiscard = useCallback((): void => setBranchDiscardOpen(true), []);
  const handleBranchDiscarded = useCallback((): void => {
    if (!t) return;
    const dest: string = t.branched_from?.key ? `/topics/${encodeURIComponent(t.branched_from.key)}` : '/';
    if (desktop && inSplit) {
      const next = closePaneTab(`topic:${t.key}`, paneId, { force: true, recordHistory: false });
      void routerNav(paneTargetPath(focusedPaneOf(next).target), { replace: true });
      return;
    }
    if (desktop) {
      const destTarget = parsePaneTarget(dest);
      if (destTarget) {
        const res = replaceTargetInGroup(`topic:${t.key}`, destTarget, { groupId: paneId, preview: false });
        void routerNav(paneTargetPath(focusedPaneOf(res.state).target), { replace: true });
        return;
      }
    }
    void nav(dest, { replace: true });
  }, [t, desktop, inSplit, paneId, routerNav, nav]);
  const openSplitBranch = useCallback((): void => {
    if (!t) return;
    const srcHint = {
      key: t.key,
      number: t.number ?? null,
      title: t.title || '',
      ...(t.repos?.length ? { repos: t.repos } : {}),
    };
    saveBranchDraft({ from_topic: t.key, source: srcHint });
    const path: string = buildBranchNewPath({ topicKey: t.key, projectKey: t.project_key });
    const locState = { branchSource: srcHint };
    if (desktop && wide && openBranchInSplit) {
      const target = parsePaneTarget(path);
      if (target && openBranchInSplit(target, { preferRight: true, sourcePaneId: paneId, state: locState })) {
        return;
      }
    }
    void nav(path, { state: locState });
  }, [t, desktop, wide, openBranchInSplit, paneId, nav]);
  useEffect(() => {
    if (!inSplit || !paneActive || !key || !t) {
      setTopicPaneActions(paneId, null);
      return undefined;
    }
    setTopicPaneActions(paneId, {
      topicKey: key,
      drawerCount,
      headActionLabel: splitHeadAction?.label ?? null,
      openDrawer,
      onBranchTopic: canSplitBranch ? openSplitBranch : undefined,
      onBranchMerge: canBranchMerge ? triggerBranchMerge : undefined,
      branchMergeLabel: canBranchMerge ? branchMergeLabel : undefined,
      onBranchDiscard: canBranchDiscard ? triggerBranchDiscard : undefined,
      onInvite: !isOutsideTopic(t) && topicAllows(t, 'say') ? triggerInvite : undefined,
      runHeadAction: splitHeadAction ? runSplitHeadAction : null,
      noteOpen,
      noteUnsentCount: noteAllowed ? noteUnsentCount : 0,
      toggleNote: noteAllowed ? onToggleNote : undefined,
      panelOpen,
      panelUnread,
      togglePanel: hasPanel ? onTogglePanel : undefined,
    });
    return () => setTopicPaneActions(paneId, null);
  }, [inSplit, paneActive, paneId, key, t, drawerCount, splitHeadAction, openDrawer, canSplitBranch, openSplitBranch, canBranchMerge, branchMergeLabel, triggerBranchMerge, canBranchDiscard, triggerBranchDiscard, triggerInvite, runSplitHeadAction, noteAllowed, noteOpen, noteUnsentCount, onToggleNote, hasPanel, panelOpen, panelUnread, onTogglePanel]);
  // 非 /topics/<key> 路径（如分屏切焦或保活冻结过渡帧）直接空渲染，不误跳看板
  if (!key) return null;
  // 尚未常驻快照的老话题或直答话题：点开直接自动载入对话，有了再画正文
  if (!t && (fetchWanted(loc.search) || knownOlderTopic || missingTopic)) {
    const fromChat: boolean = fetchFromChat(loc.search);
    const loadingTitle: string = formatUnsyncedTabTitle(topicHint, fromChat ? 'chat' : 'direct');
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title={loadingTitle} back={fromChat ? undefined : '/topics'} />
          <ArchiveFetch topicKey={key} here={false} hint={topicHint} />
        </div>
      </div>
    );
  }
  // 线上快照已落地但不含该话题、仍在核验轮次接口的极短过渡帧：只画页头，避免空输入框一闪而过
  if (!t && !data?.topic && snapSlice.snapReady && snapLive && turnsLoading) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title={topicHint ? formatUnsyncedTabTitle(topicHint) : '话题'} back="/topics" />
        </div>
      </div>
    );
  }
  return (
    <div className="a-topic" ref={topicBoxRef}>
      <div className="a-center">
        {t && fetchWanted(loc.search) ? <ArchiveFetch topicKey={key} here /> : null}
        <TopicHead
          t={t}
          proj={topicProject}
          qKeys={qKeys}
          workspace={workspace}
          turns={turns}
          turnsReady={turnsReady}
          running={running}
          failed={failed}
          lastStatus={last?.status}
          drawerCount={drawerCount}
          progressOpen={progressOpen}
          onOpenDrawer={openDrawer}
          noteSupported={noteAllowed}
          noteOpen={noteOpen}
          noteUnsentCount={noteUnsentCount}
          noteFeishuLinked={noteFeishuLinked}
          onToggleNote={onToggleNote}
          panelCount={topicPanels.length}
          panelOpen={panelOpen}
          panelUnread={panelUnread}
          onTogglePanel={onTogglePanel}
          onInvite={triggerInvite}
          onBranchMerge={canBranchMerge ? triggerBranchMerge : undefined}
          branchMergeLabel={branchMergeLabel}
          onBranchDiscard={canBranchDiscard ? triggerBranchDiscard : undefined}
          browserControl={browserAllowed ? (browserSession?.control ?? null) : null}
          onOpenBrowser={browserAllowed && browserSession ? openTopicBrowser : undefined}
          custody={custody}
          onHandBack={openHandBack}
          onTakeOver={takeOver}
        />
        {desktop && inSplit && t?.branched_from ? (
          <div className="br-strip" data-testid="split-branch-strip">
            <div className="br-strip-left">
              <Link
                to={`/topics/${encodeURIComponent(t.branched_from.key)}`}
                state={{ topicHint: { number: t.branched_from.number, title: t.branched_from.title } }}
                onClick={() => rememberTopicHint(t.branched_from!.key, { number: t.branched_from!.number, title: t.branched_from!.title })}
                className="br-strip-link"
              >
                <ArrowUpLeft size={14} aria-hidden="true" />
                <span>
                  静默支线 · 来自 {branchOriginLabel(t.branched_from)}
                  {t.branched_from.title ? `「${t.branched_from.title}」` : ''}
                </span>
              </Link>
              {t.branch?.state === 'merged' ? <span className="br-strip-state">已并回</span> : null}
              {t.branch?.state === 'discarded' ? <span className="br-strip-state">已舍弃</span> : null}
            </div>
            {canBranchMerge || canBranchDiscard ? (
              <div className="br-strip-acts">
                {canBranchMerge ? (
                  <button
                    type="button"
                    className="btn sm"
                    onClick={triggerBranchMerge}
                    data-testid="split-branch-merge-btn"
                  >
                    <Sparkles size={13} aria-hidden="true" />
                    <span>{branchMergeLabel}</span>
                  </button>
                ) : null}
                {canBranchDiscard ? (
                  <button
                    type="button"
                    className="btn sm"
                    onClick={triggerBranchDiscard}
                    data-testid="split-branch-discard-btn"
                  >
                    <Trash2 size={13} aria-hidden="true" />
                    <span>舍弃</span>
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
        <WorkerFailoverBar topicKey={key} topicLabel={t?.number ? `T${t.number}` : undefined} failover={t?.worker_failover} />
        <OwnerSendTopicBanner topic={t} />
        {browserAllowed && browserSession?.control === 'need_human' ? (
          <div className="bt-chat-echo" role="status" data-testid="chat-handoff-card">
            <div className="bt-chat-echo-main">
              <span className="bt-drive-dot is-warn" aria-hidden="true" />
              <div className="bt-chat-echo-text">
                <span className="bt-chat-echo-title">
                  {browserSession.requestKind === 'confirm' ? '网页签请你确认后继续' : '网页签请你接手处理'}
                </span>
                <span className="bt-chat-echo-reason">
                  {browserSession.requestReason || '需要你完成扫码、登录或确认后交还'}
                </span>
              </div>
            </div>
            <button
              type="button"
              className="bt-chat-echo-btn"
              onClick={openTopicBrowser}
              data-testid="chat-handoff-jump-btn"
            >
              {desktop ? '去右侧接管' : '打开网页签接管'}
            </button>
          </div>
        ) : null}
        <Conversation
          key={key}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          hold={hold}
          inviteSignal={inviteSignal}
          onNoteExcerpt={!noteAllowed || (noteReadOnly && !topicProject) ? undefined : onNoteExcerpt}
          composerAppendSignal={composerAppendSignal}
          readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}
          composerLead={
            !hold ? (
              <>
                <PendingBranchBanner notes={t?.pending_branch_notes} />
                <TopicAutoWakeBar topic={t} />
              </>
            ) : undefined
          }
          // 顶部仅在显式开启旧版只读代发草稿时露轻巧无框提示带，在等的长命令/回看/周期任务统一在输入框上方常驻
          lead={
            desktop && wide ? (
              <TopicOverview topicKey={key} />
            ) : (
              <>
                <TopicOverview topicKey={key} mobile />
                <MobileProgress topicKey={key} />
              </>
            )
          }
          tail={desktop && !wide ? <MobileTopicMemory topicKey={key} /> : undefined}
        />
        <TopicDeliveryCapsule topic={t} turns={turns} />
      </div>
      {!desktop && noteAllowed ? (
        <NoteSheet
          open={noteOpen}
          onClose={onCloseMobileNote}
          topic={t}
          topicKey={key}
          topicTitle={noteDisplayTitle}
          project={topicProject}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          onInsertComposer={onInsertComposer}
          onNavigateTopic={(targetKey: string) => void nav(`/topics/${encodeURIComponent(targetKey)}`)}
        />
      ) : null}
      {!desktop && (hasPanel || Boolean(deepLinkPanel)) ? (
        <PanelSheet
          open={panelOpen && paneActive}
          onClose={onCloseMobilePanel}
          topicKey={key}
          topic={t}
          readOnly={topicReadOnly}
          topicRunning={running}
          pendingQuestion={snapSlice.hasOpenAsk}
          deepLinkPanel={deepLinkPanel}
          turnFilter={turnFilter}
          onSelectPanel={onSelectMobilePanel}
          onClearTurnFilter={onClearMobileTurnFilter}
        />
      ) : null}
      {!desktop ? (
        <Sheet open={drawerOpen && paneActive} onClose={() => setDrawerOpen(false)} title="进度与产物">
          <ProgressRail topicKey={key} />
        </Sheet>
      ) : null}
      {branchMergeOpen && t?.branched_from ? (
        <React.Suspense fallback={null}>
          <BringBackTopicModalLazy
            sourceTopicKey={t.key}
            sourceTitle={t.number ? `T${t.number} ${t.title || ''}`.trim() : (t.title || '支线')}
            target={t.branched_from}
            autoDistill={supportsBranchDistill}
            onClose={() => setBranchMergeOpen(false)}
          />
        </React.Suspense>
      ) : null}
      {branchDiscardOpen && t?.branched_from ? (
        <React.Suspense fallback={null}>
          <DiscardBranchModalLazy
            sourceTopicKey={t.key}
            sourceLabel={t.number ? `T${t.number}` : '这条支线'}
            target={t.branched_from}
            onClose={() => setBranchDiscardOpen(false)}
            onDiscarded={handleBranchDiscarded}
          />
        </React.Suspense>
      ) : null}
      {handBackOpen && t && custody.handBack ? (
        <React.Suspense fallback={null}>
          <HandBackModalLazy
            topicKey={t.key}
            topicLabel={t.number ? `T${t.number}` : '这个话题'}
            projectTitle={topicProject?.title}
            onClose={() => setHandBackOpen(false)}
          />
        </React.Suspense>
      ) : null}
    </div>
  );
};
export default TopicPage;
