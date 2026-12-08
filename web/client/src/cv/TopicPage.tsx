import React, { startTransition, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, Navigate, useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { BookOpen, ExternalLink, FileText, FolderInput, FolderOutput, Link2, ListOrdered, MoreHorizontal, NotebookPen, PanelRight, Pencil, Pin, Share2, UserPlus, X } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic, TurnView } from '@shared/api.interface';
import { useIsDesktop, useIsWide } from '@client/src/hooks/use-breakpoint';
import { useSettings, useSnapshot, useSnapshotLive, useTurns, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { shortTime } from './format';
import { Conversation } from './Conversation';
import { Head } from './Shell';
import { clearInvalidLastWorkPath } from './workTabs';
import { Pill } from './ui';
import { Sheet } from './m/Sheet';
import { engineText, harnessTitle, toneWord, type ToneKey } from './lib';
import {
  isFailedTurn,
  isRunningTurn,
  openQuestionKeys,
  resolveTopicHeadTone,
  resolveTopicRunning,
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
import { enterHold, hasOpenAsk, shouldTreatTopicMissing, topicKeyOf } from './topicSlot';
import { headAction, type HeadAction } from './railTabs';
import { copyActionLink, topicActionFlags, topicHref, useActionCaps } from './actions';
import { PinButton, pinnedNow, usePinTopic } from './PinBits';
import { moveTopicToProject, RenameInput, TitleEdit } from './TitleEdit';
import { byMember, groupLine, isLeftGroup, readonlyWords, starterWords, topicAllows } from './groups';
import { usePaneActive } from '@client/src/lib/keepAlive';
import {
  PaneRedirect,
  scrollPaneToQuestion,
  scrollPaneToRecover,
  setTopicPaneActions,
  usePaneFocused,
  usePaneId,
  usePaneInSplit,
  usePaneLocation,
  usePaneNavigate,
  usePaneRootRef,
} from './PaneContext';
import { portalRoot } from './useFloatingPop';
import { scrollBehavior } from './scrollMotion';
import { ArchiveFetch, fetchWanted } from './ArchiveFetch';
import { MemoryList, useV43TopicEntries } from './MemoryList';
import { OwnerSendTopicBanner } from './OwnerSendCard';
import { briefOf } from './memoryCenter';
import { useTopicOverlayOps } from './sendOp';
import { NoteRail } from './NoteRail';
import { TopicHeadMore } from './TopicHeadMore';
import { NoteSheet } from './NoteSheet';
import { jumpToNoteAnchor } from './noteAnchorJump';
import type { NoteExcerptRequest } from './noteExcerptCtx';
import { buildExcerptMarkdown, isNotesSupported, type NoteAnchorInfo } from './noteModel';
import {
  appendExcerptToNote,
  fetchNote,
  selectNoteEntry,
  setNoteRailOpen,
  toggleNoteRail,
  useNoteEntry,
  useNoteRailOpen,
  useNoteScopeForTopic,
  useNoteStore,
} from './noteStore';

/** 网页上只能看的话题（如机器人已不在该群）：说明原因，仍支持置顶、改名与记为看过 */
const ReadOnlyBar: React.FC<{ t: SnapshotTopic }> = ({ t }) => (
  <div className="g-ro" role="note" data-testid="topic-readonly-bar">
    <span>{readonlyWords(t)}</span>
    {t.chat?.open_url ? (
      <a className="btn sm" href={t.chat.open_url} target="_blank" rel="noreferrer">
        {isLeftGroup(t) ? '打开原群查看' : '在飞书打开'}
      </a>
    ) : null}
  </div>
);

/** 页头：桌面保留元信息、专项入口、抽屉钮与主按钮；手机瘦身为 3 槽（← ｜ T 号 + 单行标题 ｜ ⋯ 面板） */
const TopicHead: React.FC<{
  t: SnapshotTopic | undefined;
  qKeys: ReadonlySet<string>;
  workspace: string;
  turns: TurnView[];
  turnsReady: boolean;
  running: boolean;
  failed: boolean;
  lastStatus?: string;
  drawerCount: string;
  onOpenDrawer: () => void;
  noteSupported: boolean;
  noteOpen: boolean;
  noteUnsentCount: number;
  noteFeishuLinked: boolean;
  onToggleNote: () => void;
  onInvite: () => void;
}> = ({ t, qKeys, workspace, turns, turnsReady, running, failed, lastStatus, drawerCount, onOpenDrawer, noteSupported, noteOpen, noteUnsentCount, noteFeishuLinked, onToggleNote, onInvite }) => {
  const desktop: boolean = useIsDesktop();
  const nav = usePaneNavigate();
  const paneRoot = usePaneRootRef();
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const caps = useActionCaps();
  const pinTopic = usePinTopic();
  const snapLive: boolean = useSnapshotLive();
  const { data: settings } = useSettings();
  const launch = settings?.data?.launch;
  const [moreOpen, setMoreOpen] = useState<boolean>(false);
  const [renaming, setRenaming] = useState<boolean>(false);
  const [roundsOpen, setRoundsOpen] = useState<boolean>(false);
  const topicKey: string = t?.key ?? '';
  const overlayOps = useTopicOverlayOps(topicKey);
  const v43 = useV43TopicEntries(topicKey, !desktop);
  const ruleCount: number = useMemo(() => (Array.isArray(v43) ? briefOf(v43).total : 0), [v43]);
  const rounds: Round[] = useMemo(() => (moreOpen && !desktop ? groupRounds(turns, t?.round ?? 0).filter((r: Round) => !r.event) : []), [moreOpen, desktop, turns, t?.round]);
  useEffect(() => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
  }, [topicKey]);
  if (!t) return <Head title="话题" back="/lobby" />;
  // 共用操作判定（cv/actions.ts）：桌面与手机页头 ⋯ 保持同一套可见性与动作集合
  const tFlags = topicActionFlags(t, caps, snap?.projects ?? []);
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
  const go = (): void => {
    if (act?.target === 'question') scrollPaneToQuestion(paneRoot.current);
    else scrollPaneToRecover(paneRoot.current);
  };
  const badgeEl: React.ReactNode = (
    <>
      <Pill tone={tn} text={desktop ? stateText : word} />
      {desktop && headEta.label ? (
        <span className="a-heta short" title={headEta.tip} data-testid="topic-head-eta">
          {headEta.label}
        </span>
      ) : null}
      {/* 群话题的两个标签：主区窄时比标题先让（缩成省略号、再窄收起，desktop-v3.css 的 .a-htag），全文在「⋯」顶上那一行 */}
      {byMember(t) ? <span className="tag a-htag" data-testid="topic-member-tag" title={starterWords(t)}>{starterWords(t)}</span> : null}
      {isLeftGroup(t) ? <span className="tag a-htag" data-testid="topic-left-tag" title="机器人已不在该群，这个话题只能看和整理">已退群</span> : null}
    </>
  );
  const mobileTitle: string = topicDisplayTitle(t, turns) || '未命名话题';
  const proj: SnapshotProject | undefined = t.project_key ? snap?.projects.find((p: SnapshotProject) => p.key === t.project_key) : undefined;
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
      {proj ? (
        <>
          <Link to={`/projects/${encodeURIComponent(proj.key)}`} className="m-conv-proj-btn" data-testid="mobile-proj-jump">
            {proj.title}
          </Link>
          <span className="m-conv-sub-sep">·</span>
        </>
      ) : null}
      <span className={`m-conv-sub-txt tone-${tn}`} data-testid="mobile-topic-status">{mobileStepLabel}</span>
      {headEta.label ? (
        <>
          <span className="m-conv-sub-sep">·</span>
          <span className="m-conv-sub-eta" title={headEta.tip} data-testid="mobile-topic-eta">
            {headEta.label}
          </span>
        </>
      ) : null}
    </>
  );
  const closeMore = (): void => {
    setMoreOpen(false);
    setRenaming(false);
    setRoundsOpen(false);
  };
  return (
    <>
      <Head
        title={desktop ? <TitleEdit t={t} /> : mobileTitle}
        mSub={mobileSub}
        back={desktop ? undefined : '/lobby'}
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
              {t.session ? (
                <span className="a-hfold" data-fold="sess">
                  <SessionChip topic={t} />
                </span>
              ) : null}
              <button type="button" className="btn sm tdr-btn" data-fold="drawer" onClick={onOpenDrawer} data-testid="topic-drawer-open">
                <PanelRight aria-hidden="true" />
                <span>进度与产物</span>
                {drawerCount ? <span className="tdr-n">{drawerCount}</span> : null}
              </button>
              <TopicHeadMore
                t={t}
                title={mobileTitle}
                meta={meta}
                drawerCount={drawerCount}
                canPin={tFlags.pin}
                canCopyLink={tFlags.copyLink}
                onOpenDrawer={onOpenDrawer}
                onInvite={t.kind === 'topic' && topicAllows(t, 'say') ? onInvite : undefined}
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
              {shown ? <button type="button" className="btn pri sm a-hact" onClick={go}>{shown.label}</button> : null}
            </span>
          ) : (
            <>
              {noteSupported ? (
                <button
                  type="button"
                  className={`m-hdr-note-btn${noteOpen ? ' is-on' : ''}`}
                  data-testid="mobile-note-btn"
                  aria-label={noteUnsentCount > 0 ? `精读笔记（${noteUnsentCount} 条待发）` : '精读笔记'}
                  aria-pressed={noteOpen}
                  onClick={onToggleNote}
                >
                  <NotebookPen strokeWidth={1.6} aria-hidden="true" />
                  <span>{noteUnsentCount > 0 ? `笔记 ${noteUnsentCount}` : '笔记'}</span>
                </button>
              ) : null}
              <button
                type="button"
                className="m-hdr-art-btn"
                data-testid="mobile-artifacts-btn"
                aria-label={artifactCount ? `产物 ${artifactCount} 个` : '进度与产物'}
                onClick={onOpenDrawer}
              >
                <FileText strokeWidth={1.6} aria-hidden="true" />
                <span>{artifactCount ? `产物 ${artifactCount}` : '进度'}</span>
              </button>
              <button
                type="button"
                className="mtop-more"
                aria-label="话题更多操作"
                aria-expanded={moreOpen}
                onClick={() => setMoreOpen(true)}
                data-testid="topic-more-btn"
              >
                <MoreHorizontal aria-hidden="true" />
                {ruleCount > 0 ? <span className="mtop-more-dot" aria-label={`${ruleCount} 条规矩`}>{ruleCount}</span> : null}
              </button>
            </>
          )
        }
      />
      {!desktop ? (
        <Sheet open={moreOpen} onClose={closeMore} title={t.number ? `T${t.number} ${mobileTitle}` : mobileTitle}>
          <div className="tm-meta">
            <div className="tm-meta-row">{badgeEl}</div>
            {meta ? <div className="tm-meta-sub">{meta}</div> : null}
            {t.session ? (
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
              {drawerCount ? <span className="tm-item-val short">{drawerCount}</span> : null}
            </button>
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
            {tFlags.move && (tFlags.moveOut || tFlags.moveTargets.length > 0) ? (
              <>
                <div className="tm-grp-lbl">调整专项归属</div>
                {tFlags.moveOut ? (
                  <button
                    type="button"
                    className="tm-item"
                    data-testid="topic-more-move-out"
                    onClick={() => {
                      moveTopicToProject(qc, t, null);
                      closeMore();
                    }}
                  >
                    <FolderOutput aria-hidden="true" />
                    <span className="tm-item-tx"><span>移出专项</span></span>
                  </button>
                ) : null}
                {tFlags.moveTargets.map((proj: SnapshotProject) => (
                  <button
                    key={proj.key}
                    type="button"
                    className="tm-item"
                    data-testid="topic-more-move-in"
                    onClick={() => {
                      moveTopicToProject(qc, t, proj.key, proj.title);
                      closeMore();
                    }}
                  >
                    <FolderInput aria-hidden="true" />
                    <span className="tm-item-tx"><span>归入「{proj.title}」</span></span>
                  </button>
                ))}
              </>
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
            {t.kind === 'topic' && topicAllows(t, 'say') ? (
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
                <span className="tm-item-sub">{ruleCount > 0 ? `已生效 ${ruleCount} 条` : '当前还没有针对这个话题记下的规矩'}</span>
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
        </Sheet>
      ) : null}
    </>
  );
};

const TopicPage: React.FC = () => {
  const loc = usePaneLocation();
  const paneId: string = usePaneId();
  const inSplit: boolean = usePaneInSplit();
  const paneActive: boolean = usePaneActive();
  const paneFocused: boolean = usePaneFocused();
  const paneRoot = usePaneRootRef();
  const nav = usePaneNavigate();
  const qc = useQueryClient();
  const topicBoxRef = useRef<HTMLDivElement | null>(null);
  const key: string = topicKeyOf(loc.pathname);
  // 768–1023 的电脑外壳没有右栏：进度和总览照手机放在对话最上面（T1253）
  const wide: boolean = useIsWide();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const { data, isPlaceholderData, isLoading: turnsLoading, isError: turnsError } = useTurns(key);
  // “去回答”第 0 帧（T1081 三期）：进一个有题在等的话题时，先只画页头、问题卡（快照里的题，能直接点答）和输入框；
  // 对话、总览、配置栏、右栏下一帧（rAF + 低优先级）再补。只在进这个话题的那一下决定，停在页里时来了新题不再“先收起来”
  // 地址带 ?seq=、?turn=、?collab=（要定位到某一轮）时不先收起对话（T1120 F1：收起的那一帧定位找不到目标，放开后落到页底）
  const asking: boolean = hasOpenAsk(snap?.questions, key);
  const holdNow: boolean = enterHold(asking, loc.search);
  const [seenKey, setSeenKey] = useState<string>(key);
  const [holdKey, setHoldKey] = useState<string>(holdNow ? key : '');
  const [composerAppendSignal, setComposerAppendSignal] = useState<{ id: number; topicKey: string; text: string } | null>(null);
  if (seenKey !== key) {
    setSeenKey(key);
    setHoldKey(holdNow ? key : '');
    if (composerAppendSignal !== null) setComposerAppendSignal(null);
  }
  const hold: boolean = !!key && holdKey === key;
  useEffect(() => {
    if (!hold) return undefined;
    const id: number = window.requestAnimationFrame(() => startTransition(() => setHoldKey('')));
    return () => window.cancelAnimationFrame(id);
  }, [hold]);
  // 方案 1：话题页不再常驻右侧 300px 进度栏挤压对话；改为按需滑出抽屉，带 ?rail= 参数时自动展开
  const hasRailParam: boolean = new URLSearchParams(loc.search).has('rail');
  const [drawerOpen, setDrawerOpen] = useState<boolean>(hasRailParam);
  const [inviteSignal, setInviteSignal] = useState<number>(0);
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const noteOpen: boolean = useNoteRailOpen(paneId) && noteSupported;
  useEffect(() => {
    if (hasRailParam) setDrawerOpen(true);
  }, [hasRailParam, key]);
  useEffect(() => {
    if (!drawerOpen || !paneFocused) return undefined;
    const onEsc = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setDrawerOpen(false);
    };
    window.addEventListener('keydown', onEsc);
    return () => window.removeEventListener('keydown', onEsc);
  }, [drawerOpen, paneFocused]);
  const qKeys: Set<string> = useMemo(() => openQuestionKeys(snap), [snap]);
  // 精简快照里归档话题没有 config：退回轮次接口回的完整 topic.config（换配置栏照旧有东西画）
  const t: SnapshotTopic | undefined = withTurnsConfig(snap?.topics.find((x: SnapshotTopic) => x.key === key), data?.topic);
  const topicProject: SnapshotProject | undefined = t?.project_key
    ? snap?.projects.find((p: SnapshotProject) => p.key === t.project_key)
    : undefined;
  const noteScope = useNoteScopeForTopic(key, Boolean(topicProject));
  const activeNoteKey: string = noteScope === 'project' && topicProject ? topicProject.key : key;
  const activeNoteEntry = useNoteEntry(noteScope, activeNoteKey);
  const topicNoteEntry = useNoteEntry('topic', key);
  const noteUnsentCount: number = topicNoteEntry.loaded
    ? topicNoteEntry.unsentCount
    : (t?.note_meta?.unsent_count ?? 0);
  const noteFeishuLinked: boolean = Boolean(
    (activeNoteEntry.loaded ? activeNoteEntry.meta?.feishu : undefined)
    ?? (noteScope === 'project' ? topicProject?.note_meta?.feishu : t?.note_meta?.feishu),
  );
  const noteReadOnly: boolean = isLeftGroup(t);
  const topicReadOnly: boolean = Boolean(t && !topicAllows(t, 'say'));
  const missingTopic: boolean = shouldTreatTopicMissing({
    pathname: loc.pathname,
    hasTopic: Boolean(t),
    snapReady: Boolean(snap),
    snapLive,
    fetchWanted: fetchWanted(loc.search),
    turnsLoading,
    turnsError,
    hasTurnsTopic: Boolean(data?.topic),
  });
  useEffect(() => {
    if (missingTopic) clearInvalidLastWorkPath(loc.pathname);
  }, [missingTopic, loc.pathname]);
  const turnsReady: boolean = !!data && !isPlaceholderData;
  const turns: TurnView[] = turnsReady ? (data?.turns ?? []) : [];
  const noteDisplayTitle: string = topicDisplayTitle(t, turns) || '话题';
  const last: TurnView | undefined = lastAgent(turns);
  const hasRunningTurn: boolean = turns.some(isRunningTurn);
  const running: boolean = turnsReady
    ? hasRunningTurn
    : resolveTopicRunning({ turnsReady: false, turns, snapTopic: t, qKeys });
  const failed: boolean = !running && isFailedTurn(last?.status);
  const workspace: string = data?.topic.workspace ?? '';
  const hn: string = harnessTitle(t) || '它';
  const placeholder: string = running
    ? desktop ? `补充说明，${hn}${/[A-Za-z0-9]$/u.test(hn) ? ' ' : ''}将在本轮看到` : '补充说明…'
    : desktop ? `发消息给 ${hn}，开启新一轮` : '发消息…';
  const drawerCount: string = t?.progress?.plan_total
    ? `${t.progress.plan_done ?? 0}/${t.progress.plan_total}`
    : '';
  const openDrawer = useCallback((): void => setDrawerOpen(true), []);
  const onToggleNote = useCallback((): void => {
    toggleNoteRail(paneId);
  }, [paneId]);
  const onCloseNote = useCallback((): void => {
    setNoteRailOpen(paneId, false);
  }, [paneId]);
  const onInsertComposer = useCallback((markdown: string): void => {
    if (!markdown.trim() || !key) return;
    setComposerAppendSignal((prev) => ({ id: (prev?.id ?? 0) + 1, topicKey: key, text: markdown }));
  }, [key]);
  const onNoteExcerpt = useCallback((req: NoteExcerptRequest): void => {
    const excerptMd: string = buildExcerptMarkdown({
      seq: req.seq,
      topicKey: req.topicKey || key,
      heading: req.heading,
      text: req.text,
      kind: req.kind,
    });
    if (!excerptMd) return;
    const targetScope = noteScope;
    const targetKey = targetScope === 'project' && topicProject ? topicProject.key : key;
    if (targetScope === 'topic' && noteReadOnly) {
      toast.error('机器人已不在该群，无法修改当前话题笔记');
      return;
    }
    const before = selectNoteEntry(useNoteStore.getState(), targetScope, targetKey);
    if (before.meta?.encoding_error) {
      setNoteRailOpen(paneId, true);
      toast.error('笔记文件不是 UTF-8 编码，请先修复后再摘录');
      return;
    }
    const okMsg: string = targetScope === 'project' ? '已摘录到专项总记' : '已记入精读笔记';
    appendExcerptToNote(targetScope, targetKey, excerptMd, qc, { paneId, readOnly: false });
    if (before.loaded && !before.loading) {
      toast.success(okMsg);
      return;
    }
    // 笔记未载入或正在拉取时，等本次在途拉取落定后再据实提示，不提前误报已记入
    void fetchNote(targetScope, targetKey, qc, { readOnly: false }).then((after) => {
      if (after.meta?.encoding_error) {
        toast.error('笔记文件不是 UTF-8 编码，请先修复后再摘录');
      } else if (!after.loaded || (after.syncStatus === 'error' && !after.dirty)) {
        toast.warning('暂时没连上服务端，摘录已暂存本机，点击重试加载后将自动合入');
      } else {
        toast.success(okMsg);
      }
    });
  }, [key, noteScope, topicProject, noteReadOnly, qc, paneId]);
  const onJumpAnchor = useCallback((anchor: NoteAnchorInfo): void => {
    if (anchor.topicKey && anchor.topicKey !== key) {
      void nav(`/topics/${encodeURIComponent(anchor.topicKey)}${anchor.seq ? `?seq=${anchor.seq}` : ''}`);
      return;
    }
    const status = jumpToNoteAnchor(paneRoot.current ?? topicBoxRef.current, anchor);
    if (status === 'not_found') {
      if (anchor.seq > 0) {
        void nav(`?seq=${anchor.seq}`, { replace: true });
      }
      toast.message(`未在当前可见对话中找到第 ${anchor.seq} 轮，可先展开更早的对话`);
    }
  }, [key, nav, paneRoot]);
  const triggerInvite = useCallback((): void => setInviteSignal((n: number) => n + 1), []);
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
      onInvite: triggerInvite,
      runHeadAction: splitHeadAction ? runSplitHeadAction : null,
      noteOpen,
      noteUnsentCount: noteSupported ? noteUnsentCount : 0,
      toggleNote: noteSupported ? onToggleNote : undefined,
    });
    return () => setTopicPaneActions(paneId, null);
  }, [inSplit, paneActive, paneId, key, t, drawerCount, splitHeadAction, openDrawer, triggerInvite, runSplitHeadAction, noteSupported, noteOpen, noteUnsentCount, onToggleNote]);
  // 非 /topics/<key> 路径（如分屏切焦或保活冻结过渡帧）直接空渲染，不误跳看板
  if (!key) return null;
  // 超过 30 天、网页上没有的话题（搜索里点了带 ?fetch=1 来）：先取回，有了再画对话；手机保留页头与切换入口
  if (!t && fetchWanted(loc.search)) {
    return (
      <div className="a-topic">
        <div className="a-center">
          <Head title="归档话题" back="/search" />
          <ArchiveFetch topicKey={key} here={false} />
        </div>
      </div>
    );
  }
  // 线上快照与轮次接口均确认话题已不存在：清理失效记录并回到看板；分屏态隔离在当前窗格内重定向，不劫持聚焦格
  if (missingTopic) {
    return inSplit ? <PaneRedirect to="/" replace /> : <Navigate to="/" replace />;
  }
  return (
    <div className="a-topic" ref={topicBoxRef}>
      <div className="a-center">
        {t && fetchWanted(loc.search) ? <ArchiveFetch topicKey={key} here /> : null}
        <TopicHead
          t={t}
          qKeys={qKeys}
          workspace={workspace}
          turns={turns}
          turnsReady={turnsReady}
          running={running}
          failed={failed}
          lastStatus={last?.status}
          drawerCount={drawerCount}
          onOpenDrawer={openDrawer}
          noteSupported={noteSupported}
          noteOpen={noteOpen}
          noteUnsentCount={noteUnsentCount}
          noteFeishuLinked={noteFeishuLinked}
          onToggleNote={onToggleNote}
          onInvite={triggerInvite}
        />
        <OwnerSendTopicBanner topic={t} />
        <Conversation
          key={key}
          topicKey={key}
          mode="topic"
          placeholder={placeholder}
          hold={hold}
          inviteSignal={inviteSignal}
          onNoteExcerpt={!noteSupported || (noteReadOnly && !topicProject) ? undefined : onNoteExcerpt}
          composerAppendSignal={composerAppendSignal}
          readonly={t && !topicAllows(t, 'say') ? <ReadOnlyBar t={t} /> : undefined}
          // 顶部仅在有活跃长命令、到点回来看或代发草稿时露轻巧无框提示带，无则零占位直进对话流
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
      </div>
      {desktop ? (
        <NoteRail
          open={noteOpen}
          containerRef={topicBoxRef}
          focused={paneFocused}
          topic={t}
          topicKey={key}
          topicTitle={noteDisplayTitle}
          project={topicProject}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          onClose={onCloseNote}
          onInsertComposer={onInsertComposer}
          onJumpAnchor={onJumpAnchor}
          onNavigateTopic={(targetKey: string) => void nav(`/topics/${encodeURIComponent(targetKey)}`)}
        />
      ) : (
        <NoteSheet
          open={noteOpen}
          onClose={onCloseNote}
          topic={t}
          topicKey={key}
          topicTitle={noteDisplayTitle}
          project={topicProject}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          onInsertComposer={onInsertComposer}
          onJumpAnchor={onJumpAnchor}
          onNavigateTopic={(targetKey: string) => void nav(`/topics/${encodeURIComponent(targetKey)}`)}
        />
      )}
      {desktop && drawerOpen
        ? createPortal(
            <div className="tdr-mask" role="presentation" onClick={(e: React.MouseEvent) => { if (e.target === e.currentTarget) setDrawerOpen(false); }}>
              <div className="tdr-drawer" role="dialog" aria-label="进度与产物" data-testid="topic-drawer">
                <div className="tdr-head">
                  <b>进度与产物</b>
                  <button type="button" className="tdr-close" aria-label="关闭抽屉" onClick={() => setDrawerOpen(false)}>
                    <X aria-hidden="true" />
                  </button>
                </div>
                <ProgressRail topicKey={key} />
              </div>
            </div>,
            portalRoot(),
          )
        : null}
      {!desktop ? (
        <Sheet open={drawerOpen} onClose={() => setDrawerOpen(false)} title="进度与产物">
          <ProgressRail topicKey={key} />
        </Sheet>
      ) : null}
    </div>
  );
};
export default TopicPage;
