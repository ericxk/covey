/**
 * 独立 / 分屏交互图解文档签承载页（/docs/canvas/:topicKey/:turnKey/:canvasIdx，v89）：
 * - 优先使用缓存元信息瞬时渲染，同时订阅 useTurns(topicKey) 保证整页刷新后仍可按 turn.canvases 恢复；
 * - 支持一键与原话题左右分屏（左原话题、右宽屏画布）、节点点选追问与深浅色实时同步。
 */
import React, { useEffect, useMemo } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowLeft, Columns2 } from 'lucide-react';
import type { TurnCanvas, TurnView } from '@shared/api.interface';
import { useTurns } from '@client/src/hooks/use-workbench';
import { openCanvasBesideTopic, registerCanvasMeta, useCanvasMeta } from './canvasStore';
import { canvasDocKey } from './docRoute';
import { richBlocks, type RichBlock } from './richBlocks';
import { SandboxCanvas } from './SandboxCanvas';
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
  const { viewportWidth } = useSplitViewport();
  const docKey: string = canvasDocKey(topicKey, turnKey, canvasIdx);
  const cached = useCanvasMeta(docKey);
  const { data: turnsData, isLoading } = useTurns(topicKey);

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
  const backPath = `/topics/${encodeURIComponent(topicKey)}`;
  const canSplitBeside: boolean = !inSplit && desktop && viewportWidth >= MIN_SPLIT_VIEWPORT_W;

  useEffect(() => {
    if (!canvas) return;
    registerCanvasMeta(docKey, {
      caption,
      canvas,
      states,
      pick: activePick,
      seq: turn?.seq ?? cached?.seq,
      origSeq: (turn as (TurnView & { orig_seq?: number }) | undefined)?.orig_seq ?? turn?.seq ?? cached?.origSeq,
    });
    setWorkTabTitle({ type: 'doc', key: docKey }, caption);
  }, [docKey, caption, canvas, states, activePick, cached?.seq, cached?.origSeq, turn]);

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
      <div className="cv-canvas-doc-body">
        {canvas ? (
          <SandboxCanvas
            canvas={canvas}
            caption={caption}
            states={states}
            pick={activePick}
            topicKey={topicKey}
            turnKey={turnKey}
            seq={turn?.seq ?? cached?.seq}
            origSeq={(turn as (TurnView & { orig_seq?: number }) | undefined)?.orig_seq ?? turn?.seq ?? cached?.origSeq}
            canvasIdx={canvasIdx}
            standalone
          />
        ) : (
          <div className="cv-canvas-doc-empty">
            {isLoading ? '正在加载图解…' : '未找到该轮次的图解，可能尚未同步或已清理。'}
          </div>
        )}
      </div>
    </div>
  );
};
