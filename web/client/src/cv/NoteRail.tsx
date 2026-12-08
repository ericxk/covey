/**
 * 桌面端方案 A 右伴可伸缩精读边栏：
 * - 宽屏（容器净宽 >= 780px）：右侧 360–480px 可拖拽并排展开（优先保住对话列 520px 底线，宽存 localStorage）；
 * - 分屏窄窗（容器净宽 < 780px）：自动退化为该窗格右侧轻滑层，不加暗色全屏遮罩，左侧分屏窗格零遮挡；
 * - 内部直接挂载 NoteBody，支持 Esc 聚焦态收起。
 */
import React, { useEffect, useRef, useState } from 'react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { computeNoteRailLayout, type NoteAnchorInfo } from './noteModel';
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
  const dragStartRef = useRef<{ x: number; w: number } | null>(null);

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
    dragStartRef.current = { x: e.clientX, w: layout.width };
    setDragging(true);
    let lastW: number = layout.width;

    const onMove = (ev: PointerEvent): void => {
      const st = dragStartRef.current;
      if (!st) return;
      const dx: number = st.x - ev.clientX;
      lastW = st.w + dx;
      setNoteRailWidth(lastW, false);
    };
    const onEnd = (): void => {
      dragStartRef.current = null;
      setDragging(false);
      setNoteRailWidth(lastW, true);
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onEnd);
      window.removeEventListener('pointercancel', onEnd);
    };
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
          aria-label="拖拽调整笔记栏宽度"
          data-testid="note-rail-resize"
          onPointerDown={onResizeDown}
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
