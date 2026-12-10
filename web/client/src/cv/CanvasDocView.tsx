/**
 * 独立 / 分屏图解文档签承载页（/docs/canvas/:topicKey/:turnKey/:canvasIdx，v89/v90）：
 * - 优先使用缓存元信息瞬时渲染，同时订阅 useTurns(topicKey) 保证整页刷新后仍可按 turn.canvases 恢复；
 * - 接通 NoteExcerptCtx 与划词浮条 SelectionToolbar，使分屏画布内既能一键摘录节点也能原生划词写入精读笔记与追问。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, Columns2 } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotProject, SnapshotTopic, TurnCanvas, TurnView } from '@shared/api.interface';
import { useSnapshot, useTurns, useWebContract, useWebOps } from '@client/src/hooks/use-workbench';
import { openCanvasBesideTopic, registerCanvasMeta, useCanvasMeta } from './canvasStore';
import { canvasDocKey } from './docRoute';
import { isLeftGroup } from './groups';
import { NoteExcerptCtx, type NoteExcerptRequest } from './noteExcerptCtx';
import { buildFeishuExcerptMarkdown, isNotesSupported, isProjectNoteEnded } from './noteModel';
import { appendExcerptToNote, dispatchNoteComposerInsert, useNoteScopeForTopic } from './noteStore';
import { richBlocks, type RichBlock } from './richBlocks';
import { SandboxCanvas } from './SandboxCanvas';
import { resolveFeedSelection, SelectionToolbar, type SelectionPopoverState } from './SelectionToolbar';
import { Head } from './Shell';
import { MIN_SPLIT_VIEWPORT_W, useSplitViewport } from './splitLayout';
import { setWorkTabTitle } from './workTabs';

export interface CanvasDocViewProps {
  topicKey: string;
  turnKey: string;
  canvasIdx: number;
  inSplit: boolean;
  desktop: boolean;
}

export const CanvasDocView: React.FC<CanvasDocViewProps> = ({
  topicKey,
  turnKey,
  canvasIdx,
  inSplit,
  desktop,
}) => {
  const topNav = useNavigate();
  const qc = useQueryClient();
  const { viewportWidth } = useSplitViewport();
  const docKey: string = canvasDocKey(topicKey, turnKey, canvasIdx);
  const cached = useCanvasMeta(docKey);
  const { data: snap } = useSnapshot();
  const { data: turnsData, isLoading } = useTurns(topicKey);
  const bodyRef = useRef<HTMLDivElement>(null);
  const [selectionPop, setSelectionPop] = useState<SelectionPopoverState | null>(null);

  const topic: SnapshotTopic | undefined = useMemo(
    () => snap?.topics.find((t: SnapshotTopic) => t.key === topicKey),
    [snap?.topics, topicKey],
  );
  const topicProject: SnapshotProject | undefined = useMemo(
    () => (topic?.project_key ? snap?.projects.find((p: SnapshotProject) => p.key === topic.project_key) : undefined),
    [snap?.projects, topic?.project_key],
  );
  const noteScope = useNoteScopeForTopic(topicKey, Boolean(topicProject));
  const noteReadOnly: boolean = isLeftGroup(topic);
  const noteSupported: boolean = isNotesSupported(useWebContract(), useWebOps());
  const canExcerpt: boolean = noteSupported && !(noteReadOnly && !topicProject);

  const turn: TurnView | undefined = useMemo(() => {
    const list: TurnView[] = turnsData?.turns ?? [];
    return list.find((t: TurnView) => t.key === turnKey);
  }, [turnsData?.turns, turnKey]);

  const canvas: TurnCanvas | undefined = turn?.canvases?.[canvasIdx] ?? cached?.canvas;

  const states: readonly [string, string][] = useMemo(() => {
    if (cached?.states?.length) return cached.states;
    if (!turn?.body || !canvas) return [];
    const blocks: RichBlock[] = richBlocks(turn.body);
    for (const b of blocks) {
      if (b.kind !== 'figure' || !b.states?.length) continue;
      if (canvas.image_id && b.states.some(([, pic]) => pic.toLowerCase() === `img:${canvas.image_id?.toLowerCase()}`)) {
        return b.states;
      }
      if (b.caption?.trim() === canvas.caption?.trim()) return b.states;
    }
    return [];
  }, [cached?.states, turn?.body, canvas]);

  const caption: string = canvas?.caption || cached?.caption || `图解 #${canvasIdx + 1}`;
  const activePick: number = cached?.pick ?? canvas?.pick ?? 0;
  const effectiveSeq: number | undefined = turn?.seq ?? cached?.seq;
  const effectiveOrigSeq: number | undefined =
    (turn as (TurnView & { orig_seq?: number }) | undefined)?.orig_seq ?? turn?.seq ?? cached?.origSeq;
  const backPath = `/topics/${encodeURIComponent(topicKey)}`;
  const canSplitBeside: boolean = !inSplit && desktop && viewportWidth >= MIN_SPLIT_VIEWPORT_W;

  useEffect(() => {
    if (!canvas) return;
    registerCanvasMeta(docKey, {
      caption,
      canvas,
      states,
      pick: activePick,
      seq: effectiveSeq,
      origSeq: effectiveOrigSeq,
    });
    setWorkTabTitle({ type: 'doc', key: docKey }, caption);
  }, [docKey, caption, canvas, states, activePick, effectiveSeq, effectiveOrigSeq]);

  const onNoteExcerpt = useCallback(
    (req: NoteExcerptRequest): void => {
      const excerptMd: string = buildFeishuExcerptMarkdown({
        heading: req.heading || caption,
        text: req.text,
        kind: req.kind,
      });
      if (!excerptMd) return;
      const targetScope = noteScope;
      const targetKey = targetScope === 'project' && topicProject ? topicProject.key : topicKey;
      if (targetScope === 'topic' && noteReadOnly) {
        toast.error('机器人已不在该群，无法修改当前话题笔记');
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
          sourceTopicKey: req.topicKey || topicKey,
          sourceSeq: req.origSeq ?? req.seq ?? effectiveOrigSeq ?? effectiveSeq,
          heading: req.heading || caption,
          openRailTarget: desktop
            ? { scope: 'topic', key: topicKey, topicKey, projectKey: topicProject?.key }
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
    },
    [caption, noteScope, topicProject, topicKey, noteReadOnly, effectiveOrigSeq, effectiveSeq, desktop, qc],
  );

  const excerptCtxVal = useMemo(() => (canExcerpt ? { onExcerpt: onNoteExcerpt } : null), [canExcerpt, onNoteExcerpt]);

  useEffect(() => {
    const syncSel = (): void => {
      const host = bodyRef.current;
      if (!host) {
        setSelectionPop(null);
        return;
      }
      const next = resolveFeedSelection(window.getSelection(), host, {
        width: window.innerWidth,
        height: window.innerHeight,
      });
      setSelectionPop(next);
    };
    const clearSel = (): void => setSelectionPop(null);
    document.addEventListener('mouseup', syncSel);
    document.addEventListener('keyup', syncSel);
    window.addEventListener('resize', clearSel);
    return () => {
      document.removeEventListener('mouseup', syncSel);
      document.removeEventListener('keyup', syncSel);
      window.removeEventListener('resize', clearSel);
    };
  }, []);

  const clearWindowSelection = (): void => {
    setSelectionPop(null);
    try {
      window.getSelection()?.removeAllRanges();
    } catch {
      /* ignore */
    }
  };

  return (
    <div className="cv-canvas-doc" data-testid="canvas-doc-page">
      {!inSplit ? (
        <Head
          title={caption}
          back={desktop ? undefined : backPath}
          right={desktop ? (
            <>
              {canSplitBeside ? (
                <button
                  type="button"
                  className="btn sm"
                  data-testid="canvas-split-with-topic"
                  onClick={() =>
                    openCanvasBesideTopic({
                      topicKey,
                      turnKey,
                      canvasIdx,
                      title: caption,
                      viewportWidth,
                      navigate: topNav,
                    })
                  }
                >
                  <Columns2 strokeWidth={1.6} aria-hidden="true" />
                  <span>与原话题分屏</span>
                </button>
              ) : null}
              <Link className="btn sm" to={backPath}>
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>回到话题</span>
              </Link>
            </>
          ) : undefined}
        />
      ) : null}
      <NoteExcerptCtx.Provider value={excerptCtxVal}>
        <div
          ref={bodyRef}
          className="cv-canvas-doc-body"
          data-seq={effectiveSeq ?? 1}
          data-orig-seq={effectiveOrigSeq ?? effectiveSeq ?? 1}
          data-topic-key={topicKey}
        >
          {canvas ? (
            <SandboxCanvas
              canvas={canvas}
              caption={caption}
              states={states}
              pick={activePick}
              topicKey={topicKey}
              turnKey={turnKey}
              seq={effectiveSeq}
              origSeq={effectiveOrigSeq}
              canvasIdx={canvasIdx}
              standalone
            />
          ) : (
            <div className="cv-canvas-doc-empty">
              {isLoading ? '正在加载图解…' : '未找到该轮次的图解，可能尚未同步或已清理。'}
            </div>
          )}
        </div>
      </NoteExcerptCtx.Provider>
      {selectionPop ? (
        <SelectionToolbar
          selection={selectionPop}
          onAsk={() => {
            dispatchNoteComposerInsert(topicKey, `> 图解「${caption}」\n> ${selectionPop.text}\n\n`);
            clearWindowSelection();
          }}
          onNote={canExcerpt ? () => {
            onNoteExcerpt({
              text: selectionPop.text,
              heading: selectionPop.heading || caption,
              seq: effectiveSeq,
              origSeq: effectiveOrigSeq,
              topicKey,
              kind: 'selection',
            });
            clearWindowSelection();
          } : undefined}
          onCopy={() => {
            void navigator.clipboard?.writeText(selectionPop.text).catch(() => undefined);
            clearWindowSelection();
          }}
        />
      ) : null}
    </div>
  );
};
