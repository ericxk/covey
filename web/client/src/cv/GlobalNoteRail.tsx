/**
 * 工作区级唯一右侧辅助栏（GlobalNoteRail，方案 A v2）：
 * - 挂在 Shell.tsx 的 .ws-body 内与 .sp-stage 同级，合入「笔记」与「进度与产物」两个页签，消除桌面双侧抽屉互撞；
 * - 默认跟随当前聚焦分屏格的话题/专项，支持一键「锁定当前对象」、520/640px 宽度切换与三档像素自适应（停靠 / 浮层降级）；
 * - 停靠态按 Esc 不关；浮层降级态按 Esc 逐层关且阻断冒泡，不误停后台运行中的 Agent；
 * - 笔记页签支持一键「摊开为独立分屏格」，降格关闭全局栏并升格为 WorkTab(kind='doc') 独立分屏窗格。
 */
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeftRight, Columns2, Pin, PinOff, X } from 'lucide-react';
import type { NoteScope, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { openQuestionsByTopicOf, useSnapshot, useSnapshotLive, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { Segmented } from '@/components/ui/tabs';
import { IconButton } from '@/components/ui/button';
import { isLeftGroup, topicAllows } from './groups';
import { watchEscapeDismiss } from './popDismiss';
import { useCollapsed } from './store';
import { noteDocKey, panelDocKey, parseDocKey } from './docRoute';
import { ProgressRail } from './TopicOverview';
import { TopicBadge } from './RoleAvatar';
import { TopicText } from './TopicChip';
import { selectTopicView } from './topicSelectors';
import {
  closePaneTab,
  findGroupOfTab,
  focusedPaneOf,
  focusPaneGroup,
  MIN_SPLIT_VIEWPORT_W,
  openTargetBeside,
  openTargetInGroup,
  openWorkTabPermanent,
  paneTargetPath,
  parsePaneTarget,
  rootSplitDirOf,
  usePaneLayout,
  useSplitViewport,
  visiblePanesOf,
  type PaneTarget,
} from './splitLayout';
import { tabId } from './workTabs';
import {
  computeGlobalNoteRailLayout,
  isNotesSupported,
  isProjectNoteEnded,
  type GlobalNoteRailLayout,
} from './noteModel';
import {
  setGlobalNoteRailOpen,
  setGlobalNoteTarget,
  setGlobalRightRailTab,
  toggleNoteFollowMode,
  toggleNoteWidthPreset,
  useGlobalNoteRailState,
  useNoteScopeForTopic,
  type NoteTargetRef,
  type RightRailTab,
} from './noteStore';
import { NoteBody } from './NoteBody';
import { SandboxPanelHost } from './SandboxPanelHost';
import {
  hasUnreadPanel,
  parsePanelDeepLink,
  pickActivePanel,
  resolveTopicPanels,
  withoutTurnSearch,
  withPanelSearch,
  type PanelKeyRef,
} from './panelModel';
import {
  clearPanelTurnFiltersForTopic,
  setActivePanelForTopic,
  setPanelTurnFilter,
  useActivePanelForTopic,
  usePanelSeenMap,
} from './panelStore';
import './notes.css';
import './panel.css';

function resolveFocusedTargetFromPane(
  target: PaneTarget | null,
  snap: SnapshotResponse | undefined,
): NoteTargetRef | null {
  if (!target) return null;
  if (target.kind === 'topic') {
    const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === target.key);
    return {
      scope: 'topic',
      key: target.key,
      topicKey: target.key,
      projectKey: t?.project_key,
    };
  }
  if (target.kind === 'project') {
    return {
      scope: 'project',
      key: target.key,
      projectKey: target.key,
    };
  }
  if (target.kind === 'doc') {
    const parsed = parseDocKey(target.key);
    if (parsed?.docKind === 'note') {
      if (parsed.scope === 'project') {
        return { scope: 'project', key: parsed.targetKey, projectKey: parsed.targetKey, fixedScope: 'project' };
      }
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.targetKey);
      return {
        scope: 'topic',
        key: parsed.targetKey,
        topicKey: parsed.targetKey,
        projectKey: t?.project_key,
        fixedScope: 'topic',
      };
    }
    if (parsed?.docKind === 'canvas' || parsed?.docKind === 'artifact' || parsed?.docKind === 'panel') {
      const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === parsed.topicKey);
      return {
        scope: 'topic',
        key: parsed.topicKey,
        topicKey: parsed.topicKey,
        projectKey: t?.project_key,
      };
    }
  }
  return null;
}

const ProjectProgressSummary: React.FC<{ project: SnapshotProject; snap: SnapshotResponse | undefined }> = ({ project, snap }) => {
  const { topics, stoppedCount } = useMemo(() => {
    const all: SnapshotTopic[] = (snap?.topics ?? [])
      .filter((t: SnapshotTopic) => t.kind === 'topic' && t.project_key === project.key);
    const stopped: number = all.filter((t: SnapshotTopic) => selectTopicView(t).tone === 'stopped').length;
    const recent: SnapshotTopic[] = [...all]
      .sort((a: SnapshotTopic, b: SnapshotTopic) => (b.updated_at ?? 0) - (a.updated_at ?? 0))
      .slice(0, 12);
    return { topics: recent, stoppedCount: stopped };
  }, [snap?.topics, project.key]);
  return (
    <div className="a-rail gnr-proj-prog" data-testid="project-progress-rail">
      {project.goal ? (
        <div className="a-rgoal">
          <span className="a-rgoal-l">目标</span>
          <p className="a-rgoal-t"><TopicText text={project.goal} /></p>
        </div>
      ) : null}
      <div className="a-rbig">
        <b>{project.counts.topics} 个话题</b>
        <span>
          {[
            project.counts.waiting ? `${project.counts.waiting} 等你` : '',
            project.counts.running ? `${project.counts.running} 在做` : '',
            stoppedCount ? `${stoppedCount} 停住了` : '',
          ].filter(Boolean).join(' · ') || '当前平稳'}
        </span>
      </div>
      {topics.length ? (
        <ul className="a-rfiles">
          {topics.map((t: SnapshotTopic) => (
            <li key={t.key}>
              <Link to={`/topics/${encodeURIComponent(t.key)}`} className="gnr-proj-topic">
                <TopicBadge number={t.number} />
                <b>{t.title}</b>
              </Link>
            </li>
          ))}
        </ul>
      ) : (
        <p className="a-note">这个专项下还没有子话题。</p>
      )}
      <div className="gnr-proj-foot">
        <Link to={`/projects/${encodeURIComponent(project.key)}/brief`} className="btn sm">
          打开专项简报与文件
        </Link>
      </div>
    </div>
  );
};

export const GlobalNoteRail: React.FC<{ hidden?: boolean }> = ({ hidden = false }) => {
  const { open, railTab, followMode, activeTarget, widthPreset } = useGlobalNoteRailState();
  const split = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const userSideCollapsed: boolean = useCollapsed();
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const panelSeenMap = usePanelSeenMap();
  const [mountedPanelTopic, setMountedPanelTopic] = useState<string>('');

  const visiblePanes = useMemo(
    () => visiblePanesOf(split, viewportWidth),
    [split, viewportWidth],
  );

  const focusedPaneTarget: PaneTarget | null = useMemo(() => {
    if (visiblePanes.length > 1) {
      return focusedPaneOf(split).target;
    }
    return parsePaneTarget(loc.pathname, loc.search, loc.hash) ?? focusedPaneOf(split).target;
  }, [visiblePanes.length, split, loc.pathname, loc.search, loc.hash]);

  const focusedNoteTarget: NoteTargetRef | null = useMemo(
    () => resolveFocusedTargetFromPane(focusedPaneTarget, snap),
    [focusedPaneTarget, snap],
  );

  useEffect(() => {
    if (!open || hidden || followMode !== 'auto' || !focusedNoteTarget) return;
    setGlobalNoteTarget(focusedNoteTarget);
  }, [open, hidden, followMode, focusedNoteTarget]);

  const effectiveTarget: NoteTargetRef | null = followMode === 'auto'
    ? (focusedNoteTarget ?? activeTarget)
    : (activeTarget ?? focusedNoteTarget);

  const layout: GlobalNoteRailLayout = useMemo(
    () => computeGlobalNoteRailLayout({
      viewportWidth,
      visiblePaneCount: visiblePanes.length,
      split2Dir: rootSplitDirOf(split.root),
      widthPreset,
      userSideCollapsed,
    }),
    [viewportWidth, visiblePanes.length, split.root, widthPreset, userSideCollapsed],
  );

  const closeRailRef = useRef<() => void>(() => setGlobalNoteRailOpen(false));

  // 停靠态按 Esc 不关；仅工作区浮层降级态（<1308px 或三四分屏）经 popDismiss 共享栈逐层关闭并阻断冒泡到 window
  useEffect(() => {
    if (!open || hidden || !layout.closeOnEscape) return undefined;
    return watchEscapeDismiss({
      onClose: () => closeRailRef.current(),
      stopPropagation: true,
    });
  }, [open, hidden, layout.closeOnEscape]);

  const topicKeyForScope: string = effectiveTarget?.topicKey ?? (effectiveTarget?.scope === 'topic' ? effectiveTarget.key : '');
  const topicPathForScope: string = topicKeyForScope ? `/topics/${encodeURIComponent(topicKeyForScope)}` : '';
  const onCurrentTopicUrl: boolean = Boolean(topicPathForScope && loc.pathname === topicPathForScope);
  const handleCloseRail = (): void => {
    setGlobalNoteRailOpen(false);
    if (topicKeyForScope) clearPanelTurnFiltersForTopic(topicKeyForScope);
    if (onCurrentTopicUrl && parsePanelDeepLink(loc.search)) {
      void nav(`${loc.pathname}${withPanelSearch(loc.search, null, { clearTurn: true })}${loc.hash}`, { replace: true });
    }
  };
  closeRailRef.current = handleCloseRail;
  const topicObj: SnapshotTopic | undefined = topicKeyForScope
    ? snap?.topics.find((t: SnapshotTopic) => t.key === topicKeyForScope)
    : undefined;
  const projectKey: string = effectiveTarget?.scope === 'project'
    ? effectiveTarget.key
    : (topicObj?.project_key ?? effectiveTarget?.projectKey ?? '');
  const projectObj: SnapshotProject | undefined = projectKey
    ? snap?.projects.find((p: SnapshotProject) => p.key === projectKey)
    : undefined;

  const fixedTargetScope: NoteScope | undefined = effectiveTarget?.fixedScope
    ?? (effectiveTarget?.scope === 'project' && !effectiveTarget.topicKey ? 'project' : undefined);
  const topicNoteScope: NoteScope = useNoteScopeForTopic(topicKeyForScope, Boolean(projectKey) && !fixedTargetScope);
  const actualScope: NoteScope = fixedTargetScope ?? topicNoteScope;
  const actualKey: string = actualScope === 'project' ? projectKey : topicKeyForScope;

  const hasProgress: boolean = Boolean(topicKeyForScope || projectObj);
  const topicPanels = useMemo(() => resolveTopicPanels(topicObj), [topicObj]);
  // 仅当地址栏正好处于当前话题且带 ?panel= 时才启用深链；携带 ?turn= 时同步转存进 panelStore，避免 URL 残留 ?turn=
  const rawDeepLinkPanel = useMemo(() => parsePanelDeepLink(loc.search), [loc.search]);
  const deepLinkPanel = onCurrentTopicUrl ? rawDeepLinkPanel : null;
  const turnFilter: string = deepLinkPanel?.turnKey ?? '';
  const railTurnConsumedRef = useRef<string>('');
  useLayoutEffect(() => {
    if (!topicKeyForScope || !deepLinkPanel?.turnKey) {
      if (!deepLinkPanel) railTurnConsumedRef.current = '';
      return;
    }
    const sig = `${topicKeyForScope}|${deepLinkPanel.pluginId}:${deepLinkPanel.panelId}|${deepLinkPanel.turnKey}`;
    if (railTurnConsumedRef.current === sig) return;
    railTurnConsumedRef.current = sig;
    setPanelTurnFilter(topicKeyForScope, deepLinkPanel.pluginId, deepLinkPanel.panelId, deepLinkPanel.turnKey);
  }, [topicKeyForScope, deepLinkPanel]);
  const storedPanel = useActivePanelForTopic(topicKeyForScope);
  const hasPanel: boolean = Boolean(topicKeyForScope && (topicPanels.length > 0 || (railTab === 'panel' && deepLinkPanel)));
  const hasPanelUnread: boolean = useMemo(
    () => hasUnreadPanel(topicPanels, topicKeyForScope, panelSeenMap),
    [topicPanels, topicKeyForScope, panelSeenMap],
  );
  const pendingQuestion: boolean = useMemo(
    () => Boolean(topicKeyForScope && openQuestionsByTopicOf(snap?.questions).has(topicKeyForScope)),
    [snap?.questions, topicKeyForScope],
  );
  const topicRunning: boolean = useMemo(
    () => Boolean(topicObj && selectTopicView(topicObj, { live: snapLive }).doing),
    [topicObj, snapLive],
  );
  const noteAllowedForTarget: boolean = noteSupported && (
    actualScope === 'project'
    || topicAllows(topicObj, 'note_op')
  );
  const activeTab: RightRailTab = railTab === 'panel' && hasPanel
    ? 'panel'
    : !noteAllowedForTarget
      ? (hasProgress ? 'progress' : hasPanel ? 'panel' : 'progress')
      : railTab === 'progress' && hasProgress
        ? 'progress'
        : 'notes';

  // 同话题下在「面板」与「笔记/进度」之间切换时保活单实例 iframe 与 SSE 连接；切话题或关栏即销毁
  useEffect(() => {
    if (!open || hidden || !hasPanel || !topicKeyForScope) {
      if (mountedPanelTopic) setMountedPanelTopic('');
      return;
    }
    if (activeTab === 'panel' && mountedPanelTopic !== topicKeyForScope) {
      setMountedPanelTopic(topicKeyForScope);
    } else if (mountedPanelTopic && mountedPanelTopic !== topicKeyForScope) {
      setMountedPanelTopic('');
    }
  }, [open, hidden, hasPanel, topicKeyForScope, activeTab, mountedPanelTopic]);

  if (hidden || !open || !effectiveTarget) return null;
  if (activeTab === 'notes' && (!noteAllowedForTarget || !actualKey)) return null;
  if (activeTab === 'progress' && !hasProgress) return null;
  if (activeTab === 'panel' && !hasPanel) return null;

  const keepPanelMounted: boolean = Boolean(
    hasPanel && topicKeyForScope && (activeTab === 'panel' || mountedPanelTopic === topicKeyForScope),
  );
  const activePanelRef = pickActivePanel(topicPanels, storedPanel, deepLinkPanel);

  const topicReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : Boolean(topicObj && !topicAllows(topicObj, 'say'));
  const noteReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : isLeftGroup(topicObj) || !topicAllows(topicObj, 'note_op');
  const panelReadOnly: boolean = Boolean(topicObj && !topicAllows(topicObj, 'say'));

  const handlePromoteToSplit = (): void => {
    const docKey: string = noteDocKey(actualScope, actualKey);
    const target: PaneTarget = { kind: 'doc', key: docKey };
    setGlobalNoteRailOpen(false);
    openWorkTabPermanent({ type: 'doc', key: docKey });
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      const res = openTargetInGroup(target);
      void nav(paneTargetPath(focusedPaneOf(res.state).target));
      return;
    }
    const next = openTargetBeside(target);
    void nav(paneTargetPath(focusedPaneOf(next).target));
  };

  const handlePromotePanelToSplit = (): void => {
    const targetPanel: PanelKeyRef | null = activePanelRef
      ? { pluginId: activePanelRef.plugin_id, panelId: activePanelRef.panel_id }
      : deepLinkPanel;
    if (!topicKeyForScope || !targetPanel) return;
    const docKey: string = panelDocKey(topicKeyForScope, targetPanel.pluginId, targetPanel.panelId);
    const target: PaneTarget = { kind: 'doc', key: docKey };
    setGlobalNoteRailOpen(false);
    openWorkTabPermanent({ type: 'doc', key: docKey, title: activePanelRef?.title || targetPanel.panelId });
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      const res = openTargetInGroup(target);
      void nav(paneTargetPath(focusedPaneOf(res.state).target));
      return;
    }
    const next = openTargetBeside(target);
    void nav(paneTargetPath(focusedPaneOf(next).target));
  };

  const handleSelectPanel = (nextPanel: PanelKeyRef): void => {
    if (!topicKeyForScope) return;
    clearPanelTurnFiltersForTopic(topicKeyForScope);
    if (onCurrentTopicUrl) {
      void nav(`${loc.pathname}${withPanelSearch(loc.search, nextPanel, { clearTurn: true })}${loc.hash}`, { replace: true });
    }
  };

  const handleClearTurnFilter = (): void => {
    if (topicKeyForScope) clearPanelTurnFiltersForTopic(topicKeyForScope);
    if (onCurrentTopicUrl && new URLSearchParams(loc.search).has('turn')) {
      void nav(`${loc.pathname}${withoutTurnSearch(loc.search)}${loc.hash}`, { replace: true });
    }
  };

  const handleFocusSplitPanel = (panel: PanelKeyRef): void => {
    if (!topicKeyForScope) return;
    const docKey: string = panelDocKey(topicKeyForScope, panel.pluginId, panel.panelId);
    const id: string = tabId({ type: 'doc', key: docKey });
    const group = findGroupOfTab(split, id);
    if (group) {
      openTargetInGroup({ kind: 'doc', key: docKey }, { groupId: group.id, flash: true });
      const next = focusPaneGroup(group.id, { flash: true });
      void nav(paneTargetPath(focusedPaneOf(next).target));
      return;
    }
    const res = openTargetInGroup({ kind: 'doc', key: docKey });
    void nav(paneTargetPath(focusedPaneOf(res.state).target));
  };

  const handleReclaimSplitPanel = (panel: PanelKeyRef): void => {
    if (!topicKeyForScope) return;
    const docKey: string = panelDocKey(topicKeyForScope, panel.pluginId, panel.panelId);
    const id: string = tabId({ type: 'doc', key: docKey });
    const group = findGroupOfTab(split, id);
    const next = closePaneTab(id, group?.id);
    setActivePanelForTopic(topicKeyForScope, panel);
    void nav(paneTargetPath(focusedPaneOf(next).target), { replace: true });
  };

  const widthPx: number = layout.widthPx;
  const availableTabs: { value: RightRailTab; label: React.ReactNode }[] = [];
  if (noteAllowedForTarget && actualKey) availableTabs.push({ value: 'notes', label: '笔记' });
  if (hasProgress) availableTabs.push({ value: 'progress', label: '进度与产物' });
  if (hasPanel) {
    availableTabs.push({
      value: 'panel',
      label: (
        <span className="pa-seg-lbl">
          <span>面板</span>
          {hasPanelUnread ? <span className="pa-tab-dot" aria-hidden="true" /> : null}
        </span>
      ),
    });
  }
  const tabItems = availableTabs.length >= 2 ? availableTabs : null;

  const commonControls = (
    <>
      <button
        type="button"
        className={`nr-ic-btn${followMode === 'pinned' ? ' is-on' : ''}`}
        data-testid="note-follow-toggle"
        aria-pressed={followMode === 'pinned'}
        aria-label={followMode === 'pinned' ? '已锁定当前面板，点击恢复跟随聚焦格' : '锁定当前面板，切格时不自动切换'}
        title={followMode === 'pinned' ? '已锁定（点此恢复跟随聚焦格）' : '跟随聚焦格（点此锁定）'}
        onClick={() => toggleNoteFollowMode(effectiveTarget)}
      >
        {followMode === 'pinned' ? <Pin strokeWidth={1.6} aria-hidden="true" /> : <PinOff strokeWidth={1.6} aria-hidden="true" />}
      </button>
      <button
        type="button"
        className={`nr-ic-btn${widthPreset === 'wide' ? ' is-on' : ''}`}
        data-testid="note-width-toggle"
        aria-pressed={widthPreset === 'wide'}
        aria-label={widthPreset === 'wide' ? '切回 520px 标准宽' : '切至 640px 宽栏模式'}
        title={widthPreset === 'wide' ? '当前 640px 宽栏（点此切回 520px）' : '当前 520px（点此切至 640px 宽栏）'}
        onClick={() => toggleNoteWidthPreset()}
      >
        <ArrowLeftRight strokeWidth={1.6} aria-hidden="true" />
      </button>
    </>
  );

  return (
    <aside
      className={`gnr-rail is-${layout.mode}`}
      data-testid="global-note-rail"
      data-note-mode={layout.mode}
      data-note-width={widthPx}
      data-note-follow={followMode}
      data-rail-tab={activeTab}
      data-note-ui="1"
      aria-label="右侧辅助栏"
      style={{ width: widthPx }}
    >
      {tabItems ? (
        <div className="gnr-tabbar" data-testid="right-rail-tabs">
          <Segmented
            value={activeTab}
            onValueChange={setGlobalRightRailTab}
            items={tabItems}
            label="右侧栏页签"
            size="sm"
          />
          {activeTab === 'progress' || activeTab === 'panel' ? (
            <div className="gnr-tabbar-acts">
              {commonControls}
              {activeTab === 'panel' && (activePanelRef || deepLinkPanel) ? (
                <button
                  type="button"
                  className="nr-ic-btn"
                  data-testid="panel-promote-split"
                  aria-label="摊开为独立分屏格"
                  title="摊开为独立分屏格（保留当前面板状态）"
                  onClick={handlePromotePanelToSplit}
                >
                  <Columns2 strokeWidth={1.6} aria-hidden="true" />
                </button>
              ) : null}
              <IconButton
                label="关闭右侧栏"
                size="sm"
                data-testid="note-rail-close"
                onClick={handleCloseRail}
              >
                <X strokeWidth={1.6} />
              </IconButton>
            </div>
          ) : null}
        </div>
      ) : activeTab === 'progress' || activeTab === 'panel' ? (
        <div className="gnr-tabbar" data-testid="right-rail-tabs">
          <span className="gnr-tabbar-title">{activeTab === 'panel' ? '插件面板' : '进度与产物'}</span>
          <div className="gnr-tabbar-acts">
            {commonControls}
            {activeTab === 'panel' && (activePanelRef || deepLinkPanel) ? (
              <button
                type="button"
                className="nr-ic-btn"
                data-testid="panel-promote-split"
                aria-label="摊开为独立分屏格"
                title="摊开为独立分屏格（保留当前面板状态）"
                onClick={handlePromotePanelToSplit}
              >
                <Columns2 strokeWidth={1.6} aria-hidden="true" />
              </button>
            ) : null}
            <IconButton
              label="关闭右侧栏"
              size="sm"
              data-testid="note-rail-close"
              onClick={handleCloseRail}
            >
              <X strokeWidth={1.6} />
            </IconButton>
          </div>
        </div>
      ) : null}

      {keepPanelMounted ? (
        <div className="gnr-panel-slot" hidden={activeTab !== 'panel'} data-testid="global-panel-slot">
          <SandboxPanelHost
            key={topicKeyForScope}
            topicKey={topicKeyForScope}
            topic={topicObj}
            layout="rail"
            readOnly={panelReadOnly}
            topicRunning={topicRunning}
            pendingQuestion={pendingQuestion}
            deepLinkPanel={deepLinkPanel}
            turnFilter={turnFilter}
            visible={activeTab === 'panel'}
            onSelectPanel={handleSelectPanel}
            onClearTurnFilter={handleClearTurnFilter}
            onFocusSplitPanel={handleFocusSplitPanel}
            onReclaimSplitPanel={handleReclaimSplitPanel}
          />
        </div>
      ) : null}

      {activeTab === 'progress' ? (
        <div className="gnr-progress-body" data-testid="topic-drawer">
          {topicKeyForScope ? (
            <ProgressRail topicKey={topicKeyForScope} />
          ) : projectObj ? (
            <ProjectProgressSummary project={projectObj} snap={snap} />
          ) : null}
        </div>
      ) : activeTab === 'notes' ? (
        <NoteBody
          topic={topicObj}
          topicKey={topicKeyForScope}
          topicTitle={topicObj?.title || ''}
          project={projectObj}
          projectKey={projectKey}
          fixedScope={fixedTargetScope}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          containerWidth={widthPx}
          onClose={handleCloseRail}
          onNavigateTopic={(tk: string) => void nav(`/topics/${encodeURIComponent(tk)}`)}
          headerControls={(
            <>
              {commonControls}
              <button
                type="button"
                className="nr-ic-btn"
                data-testid="note-promote-split"
                aria-label="摊开为独立分屏格"
                title="摊开为独立分屏格（升格为独立文档标签）"
                onClick={handlePromoteToSplit}
              >
                <Columns2 strokeWidth={1.6} aria-hidden="true" />
              </button>
            </>
          )}
        />
      ) : null}
    </aside>
  );
};
