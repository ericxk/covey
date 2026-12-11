/**
 * 桌面端多窗格分屏壳层组件：
 * - SplitPaneHeader：每个分屏格的单层 36px 极简头（:: 拖拽手柄、序号微标、标题与状态、宽格内联专项 3 签与窄格下拉、⤢ 最大化、× 关格）
 * - SplitDividers：1px 暖石发丝线 + 8px 透明拖拽热区（直接写 Grid CSS 变量零重绘）+ 双击复位均分
 * - SplitDropOverlay：28% 边缘停靠与 44% 中央替换/互换暖石蓝半透明预览层
 * - SplitSwitcher：嵌入 36px 顶签栏最右的 单/双/三/四 4 键切器与右键布局菜单
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation } from 'react-router-dom';
import { Activity, ChevronDown, FileText, Folder, GripVertical, LayoutDashboard, LayoutTemplate, Maximize2, Minimize2, NotebookPen, X } from 'lucide-react';
import type { SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useSettings, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { usePluginsIndex } from '@client/src/hooks/use-plugins';
import { Dot } from './ui';
import { pluginsSupported } from './plugins';
import { findWorkbenchApp, parseAppItemKey, type WorkbenchAppItem } from './workbenchApps';
import { WorkbenchIcon } from './WorkbenchIcon';
import { RoleAvatar, TopicBadge } from './RoleAvatar';
import { openQuestionKeys, selectTopicView } from './topicSelectors';
import { groupTag } from './groups';
import { anchorPop, type AnchorPopBox, type RectBox } from './popPlace';
import { portalRoot } from './useFloatingPop';
import { isMacPlatform, openWorkTabPermanent, useWorkTabs, type WorkTab } from './workTabs';
import {
  MIN_PANE_H,
  MIN_PANE_W,
  canUseMode,
  clampCols3,
  clampSplitRatio,
  dockTargetToPane,
  focusedPaneOf,
  hitTestSplitPane,
  paneTargetId,
  paneTargetPath,
  resetSplitRatios,
  setSplitDrag,
  setSplitMode,
  smartRefillOtherPanes,
  targetToWorkTab,
  updateSplitRatios,
  useSplitDrag,
  type DropZone,
  type PaneSlot,
  type PaneTarget,
  type SplitDragSession,
  type SplitLayoutState,
  type SplitMode,
} from './splitLayout';

import { SplitPaneMoreMenu } from './SplitPaneMoreMenu';
import { useTopicPaneActions } from './PaneContext';
import { parseDocKey, resolveDocDisplayMeta } from './docRoute';
import { useArtifactMeta } from './docCache';
import { useCanvasMeta } from './canvasStore';
import { ArtifactFileIcon } from './ArtifactIcon';
import { isNotesSupported } from './noteModel';
import { toggleGlobalNoteRail, useGlobalNoteRailState, useNoteStore } from './noteStore';

function paneMetaOf(
  target: PaneTarget,
  snap: SnapshotResponse | undefined,
  live: boolean,
  appItem?: WorkbenchAppItem,
  docTitleOverride?: string,
): { title: string; code: string; topicNumber?: number | null; tone: ReturnType<typeof selectTopicView>['tone'] | null; avatar?: string } {
  const qKeys: Set<string> = openQuestionKeys(snap);
  if (target.kind === 'board') {
    return { title: '看板', code: '', tone: null };
  }
  if (target.kind === 'app') {
    return { title: appItem?.title ?? target.key, code: '', tone: null };
  }
  if (target.kind === 'doc') {
    const docMeta = resolveDocDisplayMeta(target.key, snap, { docTitleOverride });
    return { title: docMeta.title, code: docMeta.code, tone: null };
  }
  if (target.kind === 'activity') {
    return { title: '全部动态', code: '', tone: null };
  }
  if (target.kind === 'butler') {
    const bt: SnapshotTopic | undefined = snap?.butler_key ? snap.topics.find((t: SnapshotTopic) => t.key === snap.butler_key) : undefined;
    const v = bt ? selectTopicView(bt, { qKeys, live }) : null;
    const showDot: boolean = !!v && (v.waiting || v.stopped || v.stuck || v.doing || v.unreadResult);
    return { title: '管家', code: '', tone: showDot && v ? v.tone : null, avatar: 'butler' };
  }
  if (target.kind === 'project') {
    const p: SnapshotProject | undefined = snap?.projects.find((x: SnapshotProject) => x.key === target.key);
    const lead: SnapshotTopic | undefined = p?.lead_topic_key ? snap?.topics.find((x: SnapshotTopic) => x.key === p.lead_topic_key) : undefined;
    const v = lead ? selectTopicView(lead, { qKeys, live }) : null;
    const showDot: boolean = !!v && (v.waiting || v.stopped || v.stuck || v.doing || v.unreadResult);
    return { title: p?.title ?? target.key, code: '', tone: showDot && v ? v.tone : null, avatar: p?.avatar };
  }
  const t: SnapshotTopic | undefined = snap?.topics.find((x: SnapshotTopic) => x.key === target.key);
  const v = t ? selectTopicView(t, { qKeys, live }) : null;
  const code: string = t?.number ? `T${t.number}` : '';
  const grp: string = t?.chat ? groupTag(t) : '';
  const title: string = t ? (grp ? `${grp} · ${t.title}` : t.title) : target.key;
  return { title, code, topicNumber: t?.number ?? null, tone: v ? v.tone : 'idle' };
}

/** 启动一次窗格 / 顶签 / 侧栏指针拖拽停靠会话 */
export function startSplitPointerDrag(opts: {
  target: PaneTarget;
  label: string;
  fromPaneId?: string;
  startX: number;
  startY: number;
  onCommitUrl?: (url: string) => void;
}): {
  move: (clientX: number, clientY: number) => void;
  finish: (cancelled?: boolean) => boolean;
} {
  let active = false;
  let lastHit: { paneId: string; zone: DropZone } | null = null;

  const move = (clientX: number, clientY: number): void => {
    active = true;
    lastHit = hitTestSplitPane(clientX, clientY);
    setSplitDrag({
      target: opts.target,
      label: opts.label,
      fromPaneId: opts.fromPaneId,
      hoverPaneId: lastHit?.paneId ?? null,
      hoverZone: lastHit?.zone ?? null,
      clientX,
      clientY,
    });
  };

  const finish = (cancelled = false): boolean => {
    setSplitDrag(null);
    if (!active || cancelled || !lastHit) return false;
    const wt: WorkTab | null = targetToWorkTab(opts.target);
    if (wt) openWorkTabPermanent(wt);
    const next: SplitLayoutState = dockTargetToPane(
      { target: opts.target, fromPaneId: opts.fromPaneId },
      lastHit.paneId,
      lastHit.zone,
    );
    if (opts.onCommitUrl) {
      opts.onCommitUrl(paneTargetPath(focusedPaneOf(next).target));
    }
    return true;
  };

  return { move, finish };
}

/* ---------- 1. 单层 36px 窗格头 ---------- */

const PROJ_SUB_TABS: readonly { id: 'chat' | 'brief' | 'memory'; sub: string; label: string }[] = [
  { id: 'chat', sub: '', label: '对话' },
  { id: 'brief', sub: '/brief', label: '简报' },
  { id: 'memory', sub: '/memory', label: '记忆' },
];

export const SplitPaneHeader: React.FC<{
  pane: PaneSlot;
  paneIndex: number;
  focused: boolean;
  maximized: boolean;
  snap: SnapshotResponse | undefined;
  live: boolean;
  onFocus: () => void;
  onToggleMaximize: () => void;
  onClosePane: () => void;
  onSwitchProjectSub: (sub: string) => void;
  onCommitUrl: (url: string) => void;
}> = ({
  pane,
  paneIndex,
  focused,
  maximized,
  snap,
  live,
  onFocus,
  onToggleMaximize,
  onClosePane,
  onSwitchProjectSub,
  onCommitUrl,
}) => {
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const ops = useSettings().data?.data?.ops;
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);
  const globalNote = useGlobalNoteRailState();
  const parsedDoc = pane.target.kind === 'doc' ? parseDocKey(pane.target.key) : null;
  const artifactMeta = useArtifactMeta(parsedDoc?.docKind === 'artifact' ? parsedDoc.key : undefined);
  const canvasMeta = useCanvasMeta(parsedDoc?.docKind === 'canvas' ? parsedDoc.key : undefined);
  const workTabs = useWorkTabs();
  const tabTitle: string | undefined = parsedDoc?.docKind === 'artifact' || parsedDoc?.docKind === 'canvas'
    ? workTabs.find((tb: WorkTab) => tb.type === 'doc' && tb.key === parsedDoc.key)?.title
    : undefined;
  const noteLiveTitle: string | undefined = useNoteStore((s) => (
    parsedDoc?.docKind === 'note'
      ? s.entries[`${parsedDoc.scope}:${parsedDoc.targetKey}`]?.meta?.feishu?.doc_title
      : undefined
  ));
  const docLiveTitle: string | undefined = parsedDoc?.docKind === 'artifact'
    ? (artifactMeta?.name || tabTitle)
    : parsedDoc?.docKind === 'canvas'
      ? (canvasMeta?.caption || tabTitle)
      : noteLiveTitle;
  const pluginsIdx = usePluginsIndex(pluginsSupported(ops) && pane.target.kind === 'app', false);
  const appItem: WorkbenchAppItem | undefined = useMemo(() => {
    if (pane.target.kind !== 'app') return undefined;
    const parsed = parseAppItemKey(pane.target.key);
    if (!parsed) return undefined;
    return findWorkbenchApp(pluginsIdx.data?.data, parsed.pluginId, parsed.entryId) ?? undefined;
  }, [pane.target, pluginsIdx.data?.data]);
  const topicActions = useTopicPaneActions(pane.id);
  const activeTopicNote = pane.target.kind === 'topic' && topicActions && topicActions.topicKey === pane.target.key && topicActions.toggleNote
    ? topicActions
    : null;
  const projPaneKey: string = pane.target.kind === 'project' ? pane.target.key : '';
  const activeProjectNote = projPaneKey && noteSupported
    ? {
        noteOpen: globalNote.open && globalNote.activeTarget?.scope === 'project' && globalNote.activeTarget.key === projPaneKey,
        toggleNote: () => toggleGlobalNoteRail({ scope: 'project', key: projPaneKey, projectKey: projPaneKey }),
      }
    : null;
  const meta = useMemo(() => paneMetaOf(pane.target, snap, live, appItem, docLiveTitle), [pane.target, snap, live, appItem, docLiveTitle]);
  const projSub: string = pane.target.kind === 'project' ? (pane.target.sub ?? '') : '';
  const activeProjTab: 'chat' | 'brief' | 'memory' = projSub.startsWith('/brief') || projSub.startsWith('/rail')
    ? 'brief'
    : projSub.startsWith('/memory')
      ? 'memory'
      : 'chat';
  const activeProjLabel: string = PROJ_SUB_TABS.find((tb) => tb.id === activeProjTab)?.label ?? '对话';
  const loc = useLocation();
  const [subMenuPos, setSubMenuPos] = useState<RectBox | null>(null);
  const subMenuRef = useRef<HTMLDivElement>(null);
  const subBtnRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (pane.target.kind !== 'project') setSubMenuPos(null);
  }, [pane.target.kind]);
  useEffect(() => {
    setSubMenuPos(null);
  }, [loc.pathname]);

  useEffect(() => {
    if (!subMenuPos) return undefined;
    const onDown = (e: PointerEvent): void => {
      const node = e.target as Node | null;
      if (subMenuRef.current?.contains(node) || subBtnRef.current?.contains(node)) return;
      setSubMenuPos(null);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setSubMenuPos(null);
    };
    const onResize = (): void => setSubMenuPos(null);
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, [subMenuPos]);

  const subMenuBox: AnchorPopBox | null = subMenuPos && typeof window !== 'undefined'
    ? anchorPop({
        trigger: subMenuPos,
        width: 112,
        height: 112,
        viewport: { width: window.innerWidth, height: window.innerHeight },
        align: 'right',
        prefer: 'below',
        gap: 4,
      })
    : null;

  const onDragHandleDown = (e: React.PointerEvent<HTMLButtonElement>): void => {
    if (e.button !== 0 || maximized) return;
    e.preventDefault();
    e.stopPropagation();
    onFocus();
    const startX: number = e.clientX;
    const startY: number = e.clientY;
    let moved = false;
    const session = startSplitPointerDrag({
      target: pane.target,
      label: meta.code ? `${meta.code} ${meta.title}` : meta.title,
      fromPaneId: pane.id,
      startX,
      startY,
      onCommitUrl,
    });
    const onMove = (ev: PointerEvent): void => {
      if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 6) return;
      moved = true;
      session.move(ev.clientX, ev.clientY);
    };
    const cleanup = (ev: PointerEvent): void => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', cleanup);
      window.removeEventListener('pointercancel', cleanup);
      session.finish(ev.type === 'pointercancel');
    };
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', cleanup);
    window.addEventListener('pointercancel', cleanup);
  };

  return (
    <header
      className={`sp-hd${focused ? ' is-focused' : ''}`}
      data-testid={`split-pane-head-${pane.id}`}
      onDoubleClick={(e: React.MouseEvent) => {
        if ((e.target as Element)?.closest('button, a, input')) return;
        onToggleMaximize();
      }}
    >
      <div className="sp-hd-l">
        {maximized ? null : (
          <button
            type="button"
            className="sp-grip"
            aria-label={`拖拽移动窗格 ${paneIndex}`}
            title="拖拽停靠或与其他窗格互换"
            data-testid={`split-pane-drag-${pane.id}`}
            onPointerDown={onDragHandleDown}
          >
            <GripVertical className="sp-ic" aria-hidden="true" />
          </button>
        )}
        <span className="sp-idx" data-testid={`split-pane-idx-${pane.id}`} aria-hidden="true">
          {paneIndex}
        </span>
        <span className="sp-kind" aria-hidden="true">
          {pane.target.kind === 'board' ? (
            <LayoutDashboard className="sp-ic" />
          ) : pane.target.kind === 'app' ? (
            <WorkbenchIcon name={appItem?.icon ?? 'grid'} className="sp-ic" />
          ) : pane.target.kind === 'activity' ? (
            <Activity className="sp-ic" />
          ) : pane.target.kind === 'butler' ? (
            meta.tone ? <Dot tone={meta.tone} /> : <RoleAvatar name="butler" size={14} />
          ) : pane.target.kind === 'project' ? (
            meta.tone ? <Dot tone={meta.tone} /> : <Folder className="sp-ic" />
          ) : pane.target.kind === 'doc' ? (
            parsedDoc?.docKind === 'artifact' ? (
              <ArtifactFileIcon name={meta.title} ext={artifactMeta?.ext} className="sp-ic" />
            ) : parsedDoc?.docKind === 'canvas' ? (
              <LayoutTemplate className="sp-ic" />
            ) : (
              <FileText className="sp-ic" />
            )
          ) : (
            <Dot tone={meta.tone ?? 'idle'} />
          )}
        </span>
        {meta.topicNumber ? <TopicBadge number={meta.topicNumber} className="sp-code" /> : meta.code ? <span className="sp-code">{meta.code}</span> : null}
        <span className="sp-ttl" title={meta.title}>{meta.title}</span>
      </div>

      {pane.target.kind === 'project' ? (
        <>
          <nav className="sp-ptabs" aria-label="专项视图">
            {PROJ_SUB_TABS.map((tb) => (
              <button
                key={tb.id}
                type="button"
                className={`sp-ptab${activeProjTab === tb.id ? ' on' : ''}`}
                aria-current={activeProjTab === tb.id ? 'page' : undefined}
                onClick={(e: React.MouseEvent) => {
                  e.stopPropagation();
                  onSwitchProjectSub(tb.sub);
                }}
              >
                {tb.label}
              </button>
            ))}
          </nav>
          <div className="sp-pdrop-wrap">
            <button
              ref={subBtnRef}
              type="button"
              className={`sp-pdrop-btn${subMenuPos ? ' on' : ''}`}
              aria-haspopup="menu"
              aria-expanded={Boolean(subMenuPos)}
              aria-label={`切换专项视图（当前：${activeProjLabel}）`}
              data-testid={`split-pane-tab-drop-${pane.id}`}
              onClick={(e: React.MouseEvent<HTMLButtonElement>) => {
                e.stopPropagation();
                if (subMenuPos) {
                  setSubMenuPos(null);
                  return;
                }
                const r: DOMRect = e.currentTarget.getBoundingClientRect();
                setSubMenuPos({ left: r.left, right: r.right, top: r.top, bottom: r.bottom });
              }}
            >
              <span>{activeProjLabel}</span>
              <ChevronDown className="sp-pdrop-ic" aria-hidden="true" />
            </button>
          </div>
          {subMenuPos && subMenuBox
            ? createPortal(
                <div
                  ref={subMenuRef}
                  className="wt-menu sp-pdrop-menu"
                  role="menu"
                  aria-label="专项视图"
                  data-testid={`split-pane-tab-menu-${pane.id}`}
                  style={{
                    position: 'fixed',
                    left: subMenuBox.left,
                    width: subMenuBox.width,
                    ...(subMenuBox.top !== undefined ? { top: subMenuBox.top } : { bottom: subMenuBox.bottom }),
                    zIndex: 82,
                  }}
                  onClick={(e: React.MouseEvent) => e.stopPropagation()}
                  onDoubleClick={(e: React.MouseEvent) => e.stopPropagation()}
                >
                  {PROJ_SUB_TABS.map((tb) => (
                    <button
                      key={tb.id}
                      type="button"
                      role="menuitem"
                      className={`wt-mi${activeProjTab === tb.id ? ' on' : ''}`}
                      aria-current={activeProjTab === tb.id ? 'page' : undefined}
                      data-testid={`split-pane-tab-opt-${tb.id}`}
                      onClick={(e: React.MouseEvent) => {
                        e.stopPropagation();
                        setSubMenuPos(null);
                        onSwitchProjectSub(tb.sub);
                      }}
                    >
                      {tb.label}
                    </button>
                  ))}
                </div>,
                portalRoot(),
              )
            : null}
        </>
      ) : null}

      <div className="sp-hd-r">
        {activeTopicNote ? (
          <button
            type="button"
            className={`sp-note-btn short${activeTopicNote.noteOpen ? ' is-on' : ''}`}
            data-testid={`split-pane-note-${pane.id}`}
            aria-pressed={Boolean(activeTopicNote.noteOpen)}
            aria-label={activeTopicNote.noteOpen ? '收起精读笔记' : '打开精读笔记'}
            title="精读笔记"
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              activeTopicNote.toggleNote?.();
            }}
          >
            <NotebookPen strokeWidth={1.6} aria-hidden="true" />
            <span>笔记</span>
            {activeTopicNote.noteUnsentCount ? <span className="nr-open-n short">{activeTopicNote.noteUnsentCount}</span> : null}
          </button>
        ) : activeProjectNote ? (
          <button
            type="button"
            className={`sp-note-btn short${activeProjectNote.noteOpen ? ' is-on' : ''}`}
            data-testid={`split-pane-note-${pane.id}`}
            aria-pressed={activeProjectNote.noteOpen}
            aria-label={activeProjectNote.noteOpen ? '收起专项总记' : '打开专项总记'}
            title="专项总记"
            onClick={(e: React.MouseEvent) => {
              e.stopPropagation();
              activeProjectNote.toggleNote();
            }}
          >
            <NotebookPen strokeWidth={1.6} aria-hidden="true" />
            <span>笔记</span>
          </button>
        ) : null}
        <SplitPaneMoreMenu pane={pane} snap={snap} />
        <button
          type="button"
          className="sp-btn"
          data-testid={`split-pane-max-${pane.id}`}
          aria-label={maximized ? '还原分屏' : `最大化窗格 ${paneIndex}`}
          title={maximized ? `还原分屏（${mac ? '⌥⇧回车' : 'Alt+Shift+回车'}）` : `临时最大化（${mac ? '⌥⇧回车' : 'Alt+Shift+回车'}）`}
          onClick={(e: React.MouseEvent) => {
            e.stopPropagation();
            onToggleMaximize();
          }}
        >
          {maximized ? <Minimize2 className="sp-ic" aria-hidden="true" /> : <Maximize2 className="sp-ic" aria-hidden="true" />}
        </button>
        <button
          type="button"
          className="sp-btn sp-btn-x"
          data-testid={`split-pane-close-${pane.id}`}
          aria-label={`关闭窗格 ${paneIndex}`}
          title={`关闭此窗格（${mac ? '⌥⇧W' : 'Alt+Shift+W'}）`}
          onClick={(e: React.MouseEvent) => {
            e.stopPropagation();
            onClosePane();
          }}
        >
          <X className="sp-ic" aria-hidden="true" />
        </button>
      </div>
    </header>
  );
};

/* ---------- 2. 1px 发丝线 + 8px 拖拽热区 ---------- */

export const SplitDividers: React.FC<{
  state: SplitLayoutState;
  effectiveMode: SplitMode;
  stageRef: React.RefObject<HTMLDivElement | null>;
}> = ({ state, effectiveMode, stageRef }) => {
  if (effectiveMode === 'single') return null;

  const beginDrag = (
    axis: 'col' | 'row' | 'rowR' | 'c1' | 'c2' | 'cross',
    e: React.PointerEvent<HTMLDivElement>,
  ): void => {
    if (e.button !== 0) return;
    const stage: HTMLDivElement | null = stageRef.current;
    if (!stage) return;
    e.preventDefault();
    e.stopPropagation();
    const rect: DOMRect = stage.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const targetEl: HTMLDivElement = e.currentTarget;
    try {
      targetEl.setPointerCapture(e.pointerId);
    } catch {
      /* 测试环境可能不支持 pointer capture */
    }
    stage.dataset.resizing = '1';

    let nextCol: number = state.ratios.col;
    let nextRow: number = state.ratios.row;
    let nextRowR: number = state.ratios.rowR;
    let nextCols3: [number, number] = [...state.ratios.cols3] as [number, number];

    const applyMove = (clientX: number, clientY: number): void => {
      const rx: number = (clientX - rect.left) / rect.width;
      const ry: number = (clientY - rect.top) / rect.height;
      if (axis === 'col' || axis === 'cross') {
        nextCol = clampSplitRatio(rx, rect.width, MIN_PANE_W);
        stage.style.setProperty('--sp-col', `${(nextCol * 100).toFixed(3)}%`);
      }
      if (axis === 'row' || axis === 'cross') {
        nextRow = clampSplitRatio(ry, rect.height, MIN_PANE_H);
        stage.style.setProperty('--sp-row', `${(nextRow * 100).toFixed(3)}%`);
      }
      if (axis === 'rowR') {
        nextRowR = clampSplitRatio(ry, rect.height, MIN_PANE_H);
        stage.style.setProperty('--sp-row-r', `${(nextRowR * 100).toFixed(3)}%`);
      }
      if (axis === 'c1') {
        const minFrac: number = Math.max(0.22, MIN_PANE_W / rect.width);
        const total12: number = nextCols3[0] + nextCols3[1];
        const a: number = Math.max(minFrac, Math.min(total12 - minFrac, rx));
        nextCols3 = clampCols3(a, total12 - a, rect.width);
        stage.style.setProperty('--sp-c1', `${(nextCols3[0] * 100).toFixed(3)}%`);
        stage.style.setProperty('--sp-c2', `${(nextCols3[1] * 100).toFixed(3)}%`);
      }
      if (axis === 'c2') {
        const minFrac: number = Math.max(0.22, MIN_PANE_W / rect.width);
        const b: number = Math.max(minFrac, Math.min(1 - nextCols3[0] - minFrac, rx - nextCols3[0]));
        nextCols3 = clampCols3(nextCols3[0], b, rect.width);
        stage.style.setProperty('--sp-c1', `${(nextCols3[0] * 100).toFixed(3)}%`);
        stage.style.setProperty('--sp-c2', `${(nextCols3[1] * 100).toFixed(3)}%`);
      }
    };

    const onMove = (ev: PointerEvent): void => applyMove(ev.clientX, ev.clientY);
    const onEnd = (): void => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onEnd);
      window.removeEventListener('pointercancel', onEnd);
      delete stage.dataset.resizing;
      if (axis === 'col') updateSplitRatios({ col: nextCol });
      else if (axis === 'row') updateSplitRatios({ row: nextRow });
      else if (axis === 'rowR') updateSplitRatios({ rowR: nextRowR });
      else if (axis === 'cross') updateSplitRatios({ col: nextCol, row: nextRow });
      else updateSplitRatios({ cols3: nextCols3 });
    };

    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onEnd);
    window.addEventListener('pointercancel', onEnd);
  };

  const onKeyNudge = (axis: 'col' | 'row' | 'rowR', e: React.KeyboardEvent<HTMLDivElement>): void => {
    const step: number = e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -0.02 : e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 0.02 : 0;
    if (!step) return;
    e.preventDefault();
    const rect: DOMRect | undefined = stageRef.current?.getBoundingClientRect();
    if (axis === 'col') {
      updateSplitRatios({ col: clampSplitRatio(state.ratios.col + step, rect?.width ?? 1200, MIN_PANE_W) });
    } else if (axis === 'row') {
      updateSplitRatios({ row: clampSplitRatio(state.ratios.row + step, rect?.height ?? 800, MIN_PANE_H) });
    } else {
      updateSplitRatios({ rowR: clampSplitRatio(state.ratios.rowR + step, rect?.height ?? 800, MIN_PANE_H) });
    }
  };

  const onReset = (e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    resetSplitRatios();
  };

  if (effectiveMode === 'split-2' && state.split2Dir === 'row') {
    return (
      <div
        className="sp-div sp-div-v"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖动调整左右窗格宽度，双击恢复均分"
        data-testid="split-divider-col"
        tabIndex={0}
        onPointerDown={(e) => beginDrag('col', e)}
        onDoubleClick={onReset}
        onKeyDown={(e) => onKeyNudge('col', e)}
      >
        <span className="sp-div-grip" aria-hidden="true" />
      </div>
    );
  }

  if (effectiveMode === 'split-2' && state.split2Dir === 'col') {
    return (
      <div
        className="sp-div sp-div-h"
        role="separator"
        aria-orientation="horizontal"
        aria-label="拖动调整上下窗格高度，双击恢复均分"
        data-testid="split-divider-row"
        tabIndex={0}
        onPointerDown={(e) => beginDrag('row', e)}
        onDoubleClick={onReset}
        onKeyDown={(e) => onKeyNudge('row', e)}
      >
        <span className="sp-div-grip" aria-hidden="true" />
      </div>
    );
  }

  if (effectiveMode === 'split-3') {
    return (
      <>
        <div
          className="sp-div sp-div-v"
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整主副列宽度，双击恢复默认比例"
          data-testid="split-divider-col"
          tabIndex={0}
          onPointerDown={(e) => beginDrag('col', e)}
          onDoubleClick={onReset}
          onKeyDown={(e) => onKeyNudge('col', e)}
        >
          <span className="sp-div-grip" aria-hidden="true" />
        </div>
        <div
          className="sp-div sp-div-h sp-div-hr"
          role="separator"
          aria-orientation="horizontal"
          aria-label="拖动调整右侧上下窗格高度，双击恢复均分"
          data-testid="split-divider-row-r"
          tabIndex={0}
          onPointerDown={(e) => beginDrag('rowR', e)}
          onDoubleClick={onReset}
          onKeyDown={(e) => onKeyNudge('rowR', e)}
        >
          <span className="sp-div-grip" aria-hidden="true" />
        </div>
      </>
    );
  }

  if (effectiveMode === 'split-3-cols') {
    return (
      <>
        <div
          className="sp-div sp-div-v sp-div-c1"
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整第 1 与第 2 列宽度，双击恢复三列均分"
          data-testid="split-divider-c1"
          tabIndex={0}
          onPointerDown={(e) => beginDrag('c1', e)}
          onDoubleClick={onReset}
        >
          <span className="sp-div-grip" aria-hidden="true" />
        </div>
        <div
          className="sp-div sp-div-v sp-div-c2"
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整第 2 与第 3 列宽度，双击恢复三列均分"
          data-testid="split-divider-c2"
          tabIndex={0}
          onPointerDown={(e) => beginDrag('c2', e)}
          onDoubleClick={onReset}
        >
          <span className="sp-div-grip" aria-hidden="true" />
        </div>
      </>
    );
  }

  // split-4 (2×2)
  return (
    <>
      <div
        className="sp-div sp-div-v"
        role="separator"
        aria-orientation="vertical"
        aria-label="拖动调整左右列宽度，双击恢复四宫格均分"
        data-testid="split-divider-col"
        tabIndex={0}
        onPointerDown={(e) => beginDrag('col', e)}
        onDoubleClick={onReset}
        onKeyDown={(e) => onKeyNudge('col', e)}
      >
        <span className="sp-div-grip" aria-hidden="true" />
      </div>
      <div
        className="sp-div sp-div-h"
        role="separator"
        aria-orientation="horizontal"
        aria-label="拖动调整上下行高度，双击恢复四宫格均分"
        data-testid="split-divider-row"
        tabIndex={0}
        onPointerDown={(e) => beginDrag('row', e)}
        onDoubleClick={onReset}
        onKeyDown={(e) => onKeyNudge('row', e)}
      >
        <span className="sp-div-grip" aria-hidden="true" />
      </div>
      <div
        className="sp-div-cross"
        role="button"
        aria-label="拖动四宫格中心交叉点同步调宽高，双击恢复均分"
        title="拖动同步调宽高 · 双击均分"
        data-testid="split-divider-cross"
        tabIndex={0}
        onPointerDown={(e) => beginDrag('cross', e)}
        onDoubleClick={onReset}
      />
    </>
  );
};

/* ---------- 3. 边缘拖拽停靠预览层 + 轻随光标标签 ---------- */

const ZONE_WORD: Record<DropZone, string> = {
  left: '停靠到左侧',
  right: '停靠到右侧',
  top: '停靠到上方',
  bottom: '停靠到下方',
  center: '替换此格',
};

export const SplitDropOverlay: React.FC<{ paneId: string; paneTarget: PaneTarget }> = ({ paneId, paneTarget }) => {
  const drag: SplitDragSession | null = useSplitDrag();
  if (!drag || drag.hoverPaneId !== paneId || !drag.hoverZone) return null;
  if (drag.fromPaneId === paneId && drag.hoverZone === 'center') return null;
  const sameTarget: boolean = paneTargetId(drag.target) === paneTargetId(paneTarget);
  if (sameTarget && drag.hoverZone === 'center') return null;
  const label: string = drag.hoverZone === 'center' && drag.fromPaneId
    ? '互换位置'
    : ZONE_WORD[drag.hoverZone];
  return (
    <div className={`sp-drop zone-${drag.hoverZone}`} data-testid={`split-drop-${paneId}`} aria-hidden="true">
      <div className="sp-drop-box">
        <span className="sp-drop-lbl">{label}</span>
      </div>
    </div>
  );
};

export const SplitDragGhost: React.FC = () => {
  const drag: SplitDragSession | null = useSplitDrag();
  if (!drag || typeof document === 'undefined' || typeof window === 'undefined') return null;
  const x: number = Math.max(8, Math.min(window.innerWidth - 196, Math.round(drag.clientX + 14)));
  const y: number = Math.max(8, Math.min(window.innerHeight - 40, Math.round(drag.clientY + 14)));
  return createPortal(
    <div
      className="sp-drag-ghost"
      data-testid="split-drag-ghost"
      style={{ transform: `translate3d(${x}px, ${y}px, 0)` }}
      aria-hidden="true"
    >
      {drag.label}
    </div>,
    portalRoot(),
  );
};

/* ---------- 4. 顶栏右侧 4 键分屏切器 + 右键布局菜单 ---------- */

const ModeGlyph: React.FC<{ mode: '1' | '2' | '3' | '4' }> = ({ mode }) => (
  <svg className="sp-sw-ic" viewBox="0 0 14 14" fill="none" aria-hidden="true">
    <rect x="1.25" y="1.75" width="11.5" height="10.5" rx="1.6" stroke="currentColor" strokeWidth="1.25" />
    {mode === '2' ? <line x1="7" y1="2" x2="7" y2="12" stroke="currentColor" strokeWidth="1.25" /> : null}
    {mode === '3' ? (
      <>
        <line x1="7.2" y1="2" x2="7.2" y2="12" stroke="currentColor" strokeWidth="1.25" />
        <line x1="7.2" y1="7" x2="12.5" y2="7" stroke="currentColor" strokeWidth="1.25" />
      </>
    ) : null}
    {mode === '4' ? (
      <>
        <line x1="7" y1="2" x2="7" y2="12" stroke="currentColor" strokeWidth="1.25" />
        <line x1="1.5" y1="7" x2="12.5" y2="7" stroke="currentColor" strokeWidth="1.25" />
      </>
    ) : null}
  </svg>
);

export const SplitSwitcher: React.FC<{
  state: SplitLayoutState;
  viewportWidth: number;
  stageWidth: number;
  tabs: readonly WorkTab[];
  snap: SnapshotResponse | undefined;
  live: boolean;
  onSyncUrl: (url: string) => void;
}> = ({ state, viewportWidth, stageWidth, tabs, snap, live, onSyncUrl }) => {
  const mac: boolean = useMemo(() => isMacPlatform(), []);
  const loc = useLocation();
  const [menuPos, setMenuPos] = useState<RectBox | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setMenuPos(null);
  }, [loc.pathname]);

  useEffect(() => {
    if (!menuPos) return undefined;
    const onDown = (e: PointerEvent): void => {
      if (menuRef.current?.contains(e.target as Node)) return;
      setMenuPos(null);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') setMenuPos(null);
    };
    const onResize = (): void => setMenuPos(null);
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey);
    window.addEventListener('resize', onResize);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('resize', onResize);
    };
  }, [menuPos]);

  const narrowSoftSingle: boolean = viewportWidth > 0 && viewportWidth < 880;
  const can3Cols: boolean = !narrowSoftSingle && canUseMode('split-3-cols', stageWidth);

  const pickMode = (mode: SplitMode, split2Dir?: 'row' | 'col'): void => {
    const next: SplitLayoutState = setSplitMode(mode, tabs, snap, { split2Dir, live });
    setMenuPos(null);
    onSyncUrl(paneTargetPath(focusedPaneOf(next).target));
  };

  const activeKey: 'single' | 'split-2' | 'split-3' | 'split-4' = narrowSoftSingle
    ? 'single'
    : state.mode === 'split-3-cols'
      ? 'split-3'
      : state.mode;

  const menuBox: AnchorPopBox | null = menuPos && typeof window !== 'undefined'
    ? anchorPop({
        trigger: menuPos,
        width: 184,
        height: 220,
        viewport: { width: window.innerWidth, height: window.innerHeight },
        align: 'right',
        prefer: 'below',
        gap: 4,
      })
    : null;

  const onContext = (e: React.MouseEvent): void => {
    e.preventDefault();
    e.stopPropagation();
    setMenuPos({ left: e.clientX, right: e.clientX, top: e.clientY, bottom: e.clientY });
  };

  const mod: string = mac ? '⌥⇧' : 'Alt+Shift+';
  const items: readonly { mode: 'single' | 'split-2' | 'split-3' | 'split-4'; glyph: '1' | '2' | '3' | '4'; label: string; tip: string }[] = [
    { mode: 'single', glyph: '1', label: '单屏', tip: `单屏（${mod}1）` },
    { mode: 'split-2', glyph: '2', label: '双开', tip: `双开分屏（${mod}2 · 右键更多）` },
    { mode: 'split-3', glyph: '3', label: '三开', tip: `三开主次 1+2（${mod}3 · 右键三列）` },
    { mode: 'split-4', glyph: '4', label: '四开', tip: `四开 2×2（${mod}4）` },
  ];

  return (
    <>
      <div
        className="sp-sw"
        role="group"
        aria-label="分屏布局切换（右键展开更多选项）"
        data-testid="split-switcher"
        onContextMenu={onContext}
      >
        {items.map((it) => {
          const disabled: boolean = narrowSoftSingle && it.mode !== 'single';
          const on: boolean = activeKey === it.mode;
          return (
            <button
              key={it.mode}
              type="button"
              className={`sp-sw-btn${on ? ' on' : ''}`}
              aria-label={it.label}
              aria-pressed={on}
              title={disabled ? '窗口宽于 880px 时可用分屏' : it.tip}
              disabled={disabled}
              data-testid={`split-btn-${it.glyph}`}
              onMouseDown={(e: React.MouseEvent) => { if (e.button === 0) e.preventDefault(); }}
              onClick={() => pickMode(it.mode)}
            >
              <ModeGlyph mode={it.glyph} />
            </button>
          );
        })}
      </div>
      {menuPos && menuBox
        ? createPortal(
            <div
              ref={menuRef}
              className="wt-menu sp-menu"
              role="menu"
              aria-label="分屏布局选项"
              data-testid="split-mode-menu"
              style={{
                position: 'fixed',
                left: menuBox.left,
                width: menuBox.width,
                ...(menuBox.top !== undefined ? { top: menuBox.top } : { bottom: menuBox.bottom }),
                zIndex: 82,
              }}
            >
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-row2"
                disabled={narrowSoftSingle}
                onClick={() => pickMode('split-2', 'row')}
              >
                左右双开（50/50）
              </button>
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-col2"
                disabled={narrowSoftSingle}
                onClick={() => pickMode('split-2', 'col')}
              >
                上下双开（50/50）
              </button>
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-tri12"
                disabled={narrowSoftSingle}
                onClick={() => pickMode('split-3')}
              >
                三开主次（1+2）
              </button>
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-tri3"
                disabled={!can3Cols}
                title={can3Cols ? '三列并排' : '主区宽度达到 1080px 后可用'}
                onClick={() => pickMode('split-3-cols')}
              >
                三列均分
              </button>
              <div className="wt-msep" role="separator" />
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-reset"
                disabled={state.mode === 'single'}
                onClick={() => {
                  resetSplitRatios();
                  setMenuPos(null);
                }}
              >
                均分比例
              </button>
              <button
                type="button"
                role="menuitem"
                className="wt-mi"
                data-testid="sp-mi-refill"
                disabled={state.mode === 'single'}
                onClick={() => {
                  const next = smartRefillOtherPanes(tabs, snap, live);
                  setMenuPos(null);
                  onSyncUrl(paneTargetPath(focusedPaneOf(next).target));
                }}
              >
                智能填充其余窗格
              </button>
            </div>,
            portalRoot(),
          )
        : null}
    </>
  );
};
