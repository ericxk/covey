/* 专项页「简报」（单主轴重构）：
 * 桌面单主轴（<= 960px 居中）与手机单列、零嵌套滚动、无 340px 重复右栏与全局条目依赖网。
 * 结构：精简头部（主状态一行 + 单行可展开目标 + 全部话题 / 给负责人派活）→ 核心主线（置顶，0 条零占位）→ 等你（0 项零占位）→
 * 在推（一件事一线，手机用左侧 SVG 地铁纵轨）→ 做完了（24 小时 | 3 天 | 7 天自动降档）→
 * 底部双列轻摘要（正式报告前 5 + 近期决定前 5）→ 页脚一行（全部话题 / 全部附件 / 历史与用量）。 */
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ChevronDown,
  ChevronRight,
  ChevronUp,
  FolderOpen,
  History,
  ListTree,
} from 'lucide-react';
import type {
  ReportResponse,
  SnapshotProject,
  SnapshotResponse,
  SnapshotTopic,
  TopicCatalogRow,
} from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useProjectFull, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { getDraft, setDraft } from '@client/src/lib/conv-store';
import { usePaneLocation, usePaneNavigate, usePaneRootRef } from './PaneContext';
import { useTick } from './ui';
import { topicHref } from './lib';
import { withQuote } from './progressData';
import { briefGoalToggle, cleanGoalText } from './briefOne';
import { linesOf, type BriefLinesModel, type DoneWindow } from './briefLines';
import { DoingSection, DoneSection, MainlineSection, WaitingSection, type BriefGo } from './BriefLines';
import { BriefAllFilesPanel, BriefBottomSummary } from './BriefDeliverables';
import { TopicText } from './TopicChip';
import { ProjectTimeline } from './ProjectReport';
import { TIMELINE_ID } from './reportView';
import { scrollBehavior } from './scrollMotion';
import './brief.css';
import './briefone.css';

/** 文件份数：优先认精简快照的 library_count，缺失时从补齐后的 library 数组数 */
const libraryCount = (p: Pick<SnapshotProject, 'library' | 'library_count'>): number =>
  p.library_count ?? p.library?.length ?? 0;

export const ProjectBriefOne: React.FC<{
  p: SnapshotProject;
  snap: SnapshotResponse;
  lead: SnapshotTopic | undefined;
  base: string;
  rep?: ReportResponse;
  topics: SnapshotTopic[];
  olderTopics?: readonly TopicCatalogRow[];
  allTopicsTotal?: number;
}> = ({
  p,
  snap,
  lead,
  base,
  rep,
  topics,
  olderTopics = [],
  allTopicsTotal,
}) => {
  const desktop: boolean = useIsDesktop();
  const live: boolean = useSnapshotLive();
  const now: number = useTick(30000);
  const nav = usePaneNavigate();
  const paneRoot = usePaneRootRef();
  const loc = usePaneLocation();

  // 精简快照补齐详情（background / checklist / actions / library / decisions / milestones）
  const { p: full, loading: fullLoading } = useProjectFull(p);
  const detailPending: boolean =
    (fullLoading || !live) && full.actions === undefined && full.checklist === undefined;

  const [goalOpen, setGoalOpen] = useState<boolean>(false);
  const [goalOverflow, setGoalOverflow] = useState<boolean>(false);
  const goalRef = useRef<HTMLParagraphElement | null>(null);
  const [manualWindow, setManualWindow] = useState<DoneWindow | undefined>(undefined);
  const [filesOpen, setFilesOpen] = useState<boolean>(false);
  const [historyOpen, setHistoryOpen] = useState<boolean>(() => loc.hash === `#${TIMELINE_ID}`);
  const [highlightedId, setHighlightedId] = useState<string>('');
  const flashTimerRef = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
    },
    [],
  );

  const displayTopicTotal: number = allTopicsTotal !== undefined
    ? allTopicsTotal
    : topics.length + Math.max(olderTopics.length, p.older_topic_count ?? 0);

  const model: BriefLinesModel = useMemo(
    () => linesOf(full, snap, now, { window: manualWindow, catalog: olderTopics, live, detailPending }),
    [full, snap, now, manualWindow, olderTopics, live, detailPending],
  );

  const fileCount: number = Math.max(libraryCount(full), model.deliverables.all.length);
  const filesWaiting: boolean = (fullLoading || model.loading) && !(full.library?.length);

  const jumpToElement = useCallback(
    (id: string, smooth: boolean, block: ScrollLogicalPosition = 'center'): void => {
      const scope: ParentNode = paneRoot.current ?? document;
      const el: HTMLElement | null = scope.querySelector<HTMLElement>(`#${id}`);
      el?.scrollIntoView({ behavior: smooth ? scrollBehavior() : 'auto', block });
    },
    [paneRoot],
  );

  const onJumpAction = useCallback(
    (actionId: string): void => {
      if (!actionId) return;
      jumpToElement(`brief-line-${actionId}`, true);
      setHighlightedId(actionId);
      if (flashTimerRef.current !== null) window.clearTimeout(flashTimerRef.current);
      flashTimerRef.current = window.setTimeout(() => {
        flashTimerRef.current = null;
        setHighlightedId('');
      }, 1800);
    },
    [jumpToElement],
  );

  const hasRep: boolean = Boolean(rep);
  const hashAlignedRef = useRef<string>('');
  // 旧 /report -> /brief#bo-timeline 自动展开，并在简报与复盘数据到位后顶对齐时间轴
  useEffect(() => {
    if (loc.hash !== `#${TIMELINE_ID}`) {
      hashAlignedRef.current = '';
      return undefined;
    }
    setHistoryOpen(true);
    if (model.loading) return undefined;
    const stage = `${p.key}:${hasRep ? 'rep' : 'base'}`;
    if (hashAlignedRef.current === stage) return undefined;
    const id = window.setTimeout(() => {
      jumpToElement(TIMELINE_ID, false, 'start');
      hashAlignedRef.current = stage;
    }, 60);
    return () => window.clearTimeout(id);
  }, [loc.hash, model.loading, hasRep, p.key, jumpToElement]);

  const go: BriefGo = {
    topic: (t: SnapshotTopic, quote: string) => {
      setDraft(t.key, withQuote(quote, getDraft(t.key)));
      nav(topicHref(t));
    },
    lead: (quote: string) => {
      if (lead) setDraft(lead.key, withQuote(quote, getDraft(lead.key)));
      nav(`${base}/chat`, { replace: true });
    },
  };

  const goalText: string = cleanGoalText(full.goal || p.goal);
  const bgText: string = (full.background || p.background || '').trim();

  // 按实际容器宽度实测目标单行是否溢出；展开后干干净净无省略号
  useLayoutEffect(() => {
    const el: HTMLParagraphElement | null = goalRef.current;
    if (!el || !goalText) {
      setGoalOverflow(false);
      return undefined;
    }
    let cancelled = false;
    const measure = (): void => {
      if (cancelled || goalOpen) return;
      setGoalOverflow(el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1);
    };
    measure();
    const ro = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
    ro?.observe(el);
    void document.fonts?.ready.then(measure);
    return () => {
      cancelled = true;
      ro?.disconnect();
    };
  }, [goalText, goalOpen]);

  const goalToggle = briefGoalToggle({ hasBg: Boolean(bgText), goalOverflow, open: goalOpen });
  const topicsUrl = `${base}/topics`;
  const chatUrl = `${base}/chat`;

  const onToggleHistory = (): void => {
    const next: boolean = !historyOpen;
    setHistoryOpen(next);
    if (next) {
      window.setTimeout(() => jumpToElement(TIMELINE_ID, true, 'start'), 60);
    }
  };

  return (
    <div className="bo-page" data-testid="project-brief-page">
      <div className="bo-grid">
        <div className="bo-main">
          {/* 1. 精简头部：主状态一行 + 单行可展开目标（桌面保留轻量全部话题入口，手机不与上方三段页签重复） */}
          <header className="bo-head" data-testid="brief-header">
            <div className="bo-st-row">
              <div className="bo-st-lead">
                <i className={`bl-dot h-${model.hold}`} aria-hidden="true" />
                {model.loading ? (
                  <span
                    className="bo-skel-st"
                    role="status"
                    aria-busy="true"
                    data-testid="brief-loading-status"
                  >
                    正在载入简报…
                  </span>
                ) : (
                  <strong className={`bo-st-words h-${model.hold}`} data-testid="brief-status-line">
                    {model.headSummary}
                  </strong>
                )}
              </div>
              {desktop ? (
                <div className="bo-head-acts">
                  <Link to={topicsUrl} className="btn sm bo-hbtn" data-testid="brief-all-topics-btn">
                    <ListTree aria-hidden="true" />
                    <span>全部 {displayTopicTotal} 话题</span>
                  </Link>
                </div>
              ) : null}
            </div>

            {goalText ? (
              <div className="bo-goal-wrap">
                <div className={`bo-goal-row${goalOpen ? ' is-open' : ''}`}>
                  <p ref={goalRef} className={`bo-goal-text${goalOpen ? '' : ' is-clamped'}`}>
                    <span className="bo-goal-lbl">目标：</span>
                    <TopicText text={goalText} />
                  </p>
                  {goalToggle.show ? (
                    <button
                      type="button"
                      className="bo-bg-btn short"
                      aria-expanded={goalOpen}
                      data-testid="brief-bg-toggle"
                      onClick={() => setGoalOpen((v: boolean) => !v)}
                    >
                      <span>{goalToggle.label}</span>
                      {goalOpen ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
                    </button>
                  ) : null}
                </div>
                {goalOpen && bgText ? (
                  <div className="bo-bg-box" data-testid="brief-bg-box">
                    <span className="bo-bg-lbl">背景</span>
                    <p><TopicText text={bgText} /></p>
                  </div>
                ) : null}
              </div>
            ) : bgText ? (
              <div className="bo-goal-wrap">
                <div className="bo-bg-box" data-testid="brief-bg-box">
                  <span className="bo-bg-lbl">背景</span>
                  <p><TopicText text={bgText} /></p>
                </div>
              </div>
            ) : null}
          </header>

          {/* 2. 三大板块：精简快照详情到达前展示干净骨架，绝不走零动作退路闪出错数 */}
          {model.loading ? (
            <section
              className="bl-sec bl-skel-sec"
              aria-busy="true"
              aria-label="简报载入中"
              data-testid="brief-loading-skeleton"
            >
              <div className="bl-skel-bar is-sm" />
              <div className="bl-skel-card">
                <div className="bl-skel-bar is-md" />
                <div className="bl-skel-bar is-lg" />
              </div>
              <div className="bl-skel-card">
                <div className="bl-skel-bar is-md" />
                <div className="bl-skel-bar is-lg" />
              </div>
            </section>
          ) : (
            <>
              <MainlineSection
                rows={model.mainline}
                stalledCount={model.mainlineStalled}
                now={now}
                live={live}
                go={go}
                onJumpAction={onJumpAction}
              />

              <WaitingSection
                groups={model.waiting}
                totalCount={model.waitingCount}
                now={now}
                live={live}
                go={go}
              />

              <DoingSection
                doing={model.doing}
                looseTopics={model.looseTopics}
                unstructured={model.unstructured}
                emptyProject={model.emptyProject}
                ended={model.ended}
                desktop={desktop}
                chatUrl={chatUrl}
                topicsUrl={topicsUrl}
                now={now}
                live={live}
                highlightedId={highlightedId}
                onJumpAction={onJumpAction}
              />

              <DoneSection
                done={model.done}
                allDoneCount={model.allDone.length}
                windowUsed={model.windowUsed}
                windowCounts={model.windowCounts}
                doneFallbackAll={model.doneFallbackAll}
                desktop={desktop}
                topicsUrl={topicsUrl}
                now={now}
                live={live}
                onSelectWindow={setManualWindow}
                onJumpAction={onJumpAction}
              />
            </>
          )}

          {/* 3. 底部双列轻摘要：正式报告前 5（过滤聊天截图）+ 近期决定前 5 */}
          <BriefBottomSummary
            deliverables={model.deliverables}
            fileCount={fileCount}
            filesWaiting={filesWaiting}
            decisions={model.decisions}
            milestones={model.milestones}
            loading={model.loading}
            now={now}
            onOpenAllFiles={() => setFilesOpen(true)}
          />

          {/* 4. 页脚一行：全部 N 话题 › | 全部附件 › | 历史与用量 › */}
          <nav className="bo-footer" aria-label="简报更多入口" data-testid="brief-footer">
            <Link to={topicsUrl} className="bo-flink short" data-testid="brief-footer-topics">
              <ListTree aria-hidden="true" />
              <span>全部 {displayTopicTotal} 话题</span>
              <ChevronRight className="bo-fchev" aria-hidden="true" />
            </Link>
            <button
              type="button"
              className="bo-flink short"
              data-testid="brief-footer-files"
              onClick={() => setFilesOpen(true)}
            >
              <FolderOpen aria-hidden="true" />
              <span>全部附件{fileCount > 0 ? ` (${fileCount})` : ''}</span>
              <ChevronRight className="bo-fchev" aria-hidden="true" />
            </button>
            <button
              type="button"
              className={`bo-flink short${historyOpen ? ' is-on' : ''}`}
              aria-expanded={historyOpen}
              data-testid="brief-footer-history"
              onClick={onToggleHistory}
            >
              <History aria-hidden="true" />
              <span>历史与用量</span>
              {historyOpen ? (
                <ChevronUp className="bo-fchev" aria-hidden="true" />
              ) : (
                <ChevronRight className="bo-fchev" aria-hidden="true" />
              )}
            </button>
          </nav>

          {/* 5. 历史与用量（点页脚「历史与用量 ›」或旧 /report 锚点原地展开） */}
          {historyOpen ? (
            <ProjectTimeline
              p={p}
              topics={topics}
              allTopicsTotal={displayTopicTotal}
              lead={lead}
              rep={rep}
              now={now}
              defaultOpen
              open={historyOpen}
              onOpenChange={setHistoryOpen}
            />
          ) : null}
        </div>
      </div>

      <BriefAllFilesPanel
        open={filesOpen}
        desktop={desktop}
        deliverables={model.deliverables}
        filesWaiting={filesWaiting}
        now={now}
        onClose={() => setFilesOpen(false)}
      />
    </div>
  );
};

export default ProjectBriefOne;
