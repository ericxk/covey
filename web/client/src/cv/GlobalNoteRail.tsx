/**
 * 工作区级全局宽笔记栏（GlobalNoteRail）：
 * - 挂在 Shell.tsx 的 .ws-body 内与 .sp-stage 同级，视觉上为与主舞台成对的 12px 圆角暖石纸面；
 * - 默认跟随当前聚焦分屏格的话题/专项，支持一键「锁定当前文档」保持不被切换；
 * - 支持 520px / 640px 宽度切换、三档分屏像素自适应（单格停靠 / 双开并排或自动收侧栏 / <1308px 与三四开走不遮顶栏工作区浮层）；
 * - 停靠态按 Esc 不关；浮层降级态按 Esc 逐层关且阻断冒泡，不误停后台运行中的 Agent；
 * - 支持一键「摊开为独立分屏格」，降格关闭全局栏并升格为 WorkTab(kind='doc') 独立分屏窗格。
 */
import React, { useEffect, useMemo } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ArrowLeftRight, Columns2, Pin, PinOff } from 'lucide-react';
import type { NoteScope, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { useSnapshot, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { isLeftGroup, topicAllows } from './groups';
import { watchEscapeDismiss } from './popDismiss';
import { useCollapsed } from './store';
import { noteDocKey, parseDocKey } from './docRoute';
import { openWorkTabPermanent } from './workTabs';
import {
  focusedPaneOf,
  MIN_SPLIT_VIEWPORT_W,
  openTargetInNewSplit,
  openTargetInPane,
  paneTargetPath,
  parsePaneTarget,
  useSplitLayout,
  useSplitViewport,
  visiblePanesOf,
  type PaneTarget,
} from './splitLayout';
import {
  computeGlobalNoteRailLayout,
  isNotesSupported,
  isProjectNoteEnded,
  type GlobalNoteRailLayout,
} from './noteModel';
import {
  setGlobalNoteRailOpen,
  setGlobalNoteTarget,
  toggleNoteFollowMode,
  toggleNoteWidthPreset,
  useGlobalNoteRailState,
  useNoteScopeForTopic,
  type NoteTargetRef,
} from './noteStore';
import { NoteBody } from './NoteBody';
import './notes.css';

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
    if (parsed?.docKind === 'canvas' || parsed?.docKind === 'artifact') {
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

export const GlobalNoteRail: React.FC<{ hidden?: boolean }> = ({ hidden = false }) => {
  const { open, followMode, activeTarget, widthPreset } = useGlobalNoteRailState();
  const split = useSplitLayout();
  const { viewportWidth } = useSplitViewport();
  const userSideCollapsed: boolean = useCollapsed();
  const loc = useLocation();
  const nav = useNavigate();
  const { data: snap } = useSnapshot();
  const webContract: number | undefined = useWebContract();
  const webOps: readonly string[] | undefined = useWebOps();
  const noteSupported: boolean = isNotesSupported(webContract, webOps);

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
      split2Dir: split.split2Dir,
      widthPreset,
      userSideCollapsed,
    }),
    [viewportWidth, visiblePanes.length, split.split2Dir, widthPreset, userSideCollapsed],
  );

  // 停靠态按 Esc 不关；仅工作区浮层降级态（<1308px 或三四分屏）经 popDismiss 共享栈逐层关闭并阻断冒泡到 window
  useEffect(() => {
    if (!open || hidden || !layout.closeOnEscape) return undefined;
    return watchEscapeDismiss({
      onClose: () => setGlobalNoteRailOpen(false),
      stopPropagation: true,
    });
  }, [open, hidden, layout.closeOnEscape]);

  const topicKeyForScope: string = effectiveTarget?.topicKey ?? (effectiveTarget?.scope === 'topic' ? effectiveTarget.key : '');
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

  if (hidden || !open || !noteSupported || !effectiveTarget || !actualKey) return null;

  const topicReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : Boolean(topicObj && !topicAllows(topicObj, 'say'));
  const noteReadOnly: boolean = actualScope === 'project'
    ? isProjectNoteEnded(projectObj)
    : isLeftGroup(topicObj);

  const handlePromoteToSplit = (): void => {
    const docKey: string = noteDocKey(actualScope, actualKey);
    const target: PaneTarget = { kind: 'doc', key: docKey };
    setGlobalNoteRailOpen(false);
    openWorkTabPermanent({ type: 'doc', key: docKey });
    if (viewportWidth > 0 && viewportWidth < MIN_SPLIT_VIEWPORT_W) {
      const res = openTargetInPane(target);
      void nav(paneTargetPath(focusedPaneOf(res.state).target));
      return;
    }
    const next = openTargetInNewSplit(target);
    void nav(paneTargetPath(focusedPaneOf(next).target));
  };

  const widthPx: number = layout.widthPx;

  return (
    <aside
      className={`gnr-rail is-${layout.mode}`}
      data-testid="global-note-rail"
      data-note-mode={layout.mode}
      data-note-width={widthPx}
      data-note-follow={followMode}
      data-note-ui="1"
      aria-label="全局宽笔记栏"
      style={{ width: widthPx }}
    >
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
        onClose={() => setGlobalNoteRailOpen(false)}
        onNavigateTopic={(tk: string) => void nav(`/topics/${encodeURIComponent(tk)}`)}
        headerControls={(
          <>
            <button
              type="button"
              className={`nr-ic-btn${followMode === 'pinned' ? ' is-on' : ''}`}
              data-testid="note-follow-toggle"
              aria-pressed={followMode === 'pinned'}
              aria-label={followMode === 'pinned' ? '已锁定当前笔记，点击恢复跟随聚焦格' : '锁定当前笔记，切格时不自动切换'}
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
              aria-label={widthPreset === 'wide' ? '切回 520px 标准宽' : '切至 640px 宽编辑模式'}
              title={widthPreset === 'wide' ? '当前 640px 宽编辑（点此切回 520px）' : '当前 520px（点此切至 640px 宽编辑）'}
              onClick={() => toggleNoteWidthPreset()}
            >
              <ArrowLeftRight strokeWidth={1.6} aria-hidden="true" />
            </button>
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
    </aside>
  );
};
