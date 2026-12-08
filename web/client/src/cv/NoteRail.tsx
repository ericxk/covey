/**
 * 桌面端方案 A 右伴可伸缩精读边栏：
 * - 宽屏（容器净宽 >= 780px）：右侧并排展开，最小 320px，上限动态放宽至约 65% 容器宽且对话列保底 360px（宽存 localStorage）；
 * - 分屏窄窗（容器净宽 < 780px）：自动退化为该窗格右侧轻滑层，不加暗色全屏遮罩，左侧分屏窗格零遮挡；
 * - 内部直接挂载 NoteBody，支持 Esc 聚焦态收起与双击分割线恢复默认宽。
 */
import React, { useEffect, useRef, useState } from 'react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { computeNoteRailLayout, NOTE_WIDTH_DEFAULT, type NoteAnchorInfo } from './noteModel';
import { setNoteRailWidth, useNoteRailWidth } from './noteStore';
import { NoteBody } from './NoteBody';
import './notes.css';

export interface NoteRailProps {
  open: boolean;
  containerRef: React.RefObject<HTMLDivElement | null>;
  focused: boolean;
  topic: SnapshotTopic | undefined;
  topicKey: string;
  topicTitle: string;
  project?: SnapshotProject;
  topicReadOnly?: boolean;
  noteReadOnly?: boolean;
  onClose: () => void;
  onInsertComposer: (markdown: string) => void;
  onJumpAnchor: (anchor: NoteAnchorInfo) => void;
  onNavigateTopic?: (topicKey: string) => void;
}

export const NoteRail: React.FC<NoteRailProps> = ({
  open,
  containerRef,
  focused,
  topic,
  topicKey,
  topicTitle,
  project,
  topicReadOnly = false,
  noteReadOnly = false,
  onClose,
  onInsertComposer,
  onJumpAnchor,
  onNavigateTopic,
}) => {
  const savedWidth: number = useNoteRailWidth();
  const [containerWidth, setContainerWidth] = useState<number>(0);
  const [dragging, setDragging] = useState<boolean>(false);
  const dragStartRef = useRef<{ x: number; w: number; maxW: number; minW: number } | null>(null);
  const dragCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => () => {
    dragCleanupRef.current?.();
  }, []);

  useEffect(() => {
    const el: HTMLDivElement | null = containerRef.current;
    if (!el || !open) return undefined;
    const measure = (): void => {
      const w: number = Math.round(el.getBoundingClientRect().width);
      if (w > 0) setContainerWidth(w);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const ro = new ResizeObserver(() => measure());
    ro.observe(el);
    return () => ro.disconnect();
  }, [containerRef, open]);

  useEffect(() => {
    if (!open || !focused) return undefined;
    const onKey = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      const active = document.activeElement;
      if (active instanceof Element && active.closest('[data-testid="note-feishu-panel"], [data-testid="note-target-menu"]')) {
        return;
      }
      onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, focused, onClose]);

  if (!open) return null;

  const layout = computeNoteRailLayout(containerWidth, savedWidth);

  const onResizeDown = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (layout.mode !== 'docked') return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    const liveContainerW: number = Math.round(containerRef.current?.getBoundingClientRect().width ?? containerWidth);
    const liveLayout = computeNoteRailLayout(liveContainerW, savedWidth);
    dragStartRef.current = { x: e.clientX, w: liveLayout.width, maxW: liveLayout.maxWidth, minW: liveLayout.minWidth };
    setDragging(true);
    const prevBodyCursor: string = document.body.style.cursor;
    document.body.style.cursor = 'col-resize';
    let lastW: number = liveLayout.width;

    const onMove = (ev: PointerEvent): void => {
      const st = dragStartRef.current;
      if (!st) return;
      const dx: number = st.x - ev.clientX;
      lastW = Math.max(st.minW, Math.min(st.maxW, Math.round(st.w + dx)));
      setNoteRailWidth(lastW, false, st.maxW);
    };
    const cleanup = (): void => {
      dragStartRef.current = null;
      dragCleanupRef.current = null;
      setDragging(false);
      document.body.style.cursor = prevBodyCursor;
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onEnd);
      window.removeEventListener('pointercancel', onEnd);
    };
    const onEnd = (): void => {
      const maxW: number = dragStartRef.current?.maxW ?? liveLayout.maxWidth;
      cleanup();
      setNoteRailWidth(lastW, true, maxW);
    };
    dragCleanupRef.current = cleanup;
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onEnd);
    window.addEventListener('pointercancel', onEnd);
  };

  return (
    <aside
      className={`nr-rail is-${layout.mode}${dragging ? ' is-dragging' : ''}`}
      style={{ width: layout.width }}
      aria-label="旁栏精读笔记"
      data-testid="note-rail"
      data-note-mode={layout.mode}
    >
      {layout.mode === 'docked' ? (
        <div
          className="nr-resize"
          role="separator"
          aria-orientation="vertical"
          aria-label="左右拖拽调整笔记栏宽度"
          aria-valuemin={layout.minWidth}
          aria-valuemax={layout.maxWidth}
          aria-valuenow={layout.width}
          title="左右拖拽调整宽度（双击恢复默认）"
          data-testid="note-rail-resize"
          onPointerDown={onResizeDown}
          onDoubleClick={() => setNoteRailWidth(NOTE_WIDTH_DEFAULT, true, layout.maxWidth)}
        />
      ) : null}
      <NoteBody
        topic={topic}
        topicKey={topicKey}
        topicTitle={topicTitle}
        project={project}
        topicReadOnly={topicReadOnly}
        noteReadOnly={noteReadOnly}
        onClose={onClose}
        onInsertComposer={onInsertComposer}
        onJumpAnchor={onJumpAnchor}
        onNavigateTopic={onNavigateTopic}
      />
    </aside>
  );
};
