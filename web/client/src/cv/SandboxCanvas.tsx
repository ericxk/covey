/**
 * 隔离沙箱画布组件（v89）：在对话阅读列（740px）与分屏文档签中用严格隔离的 iframe sandbox="allow-scripts"
 * 渲染经过校验的图解 HTML/SVG，支持浅/深色无闪实时同步、多档位切换、节点点选追问与摘录到笔记，脚本报错时自动回落静态 PNG。
 */
import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { BookmarkPlus, Check, Columns2, Image as ImageIcon, MessageSquarePlus, X } from 'lucide-react';
import type { TurnCanvas, TurnCanvasState } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import {
  buildCanvasSrcDoc,
  CANVAS_DEFAULT_HEIGHT,
  CANVAS_MAX_INLINE_HEIGHT,
  CANVAS_MIN_HEIGHT,
  CANVAS_MSG_TAG,
  createCanvasToken,
  formatCanvasAskPrompt,
  formatCanvasExcerptText,
  parseCanvasMessage,
} from './canvasDoc';
import { openCanvasInSplit } from './canvasStore';
import { NoteExcerptCtx } from './noteExcerptCtx';
import { dispatchNoteComposerInsert } from './noteStore';
import { useUi } from './store';
import { FigureImages, Lightbox, type DrawnImage } from './TurnImages';
import './canvas.css';

interface SelectedCanvasItem {
  kind: 'node' | 'selection';
  label: string;
  detail: string;
}

export interface SandboxCanvasProps {
  canvas: TurnCanvas;
  caption: string;
  states: readonly [string, string][];
  pick: number;
  topicKey?: string;
  turnKey?: string;
  seq?: number;
  origSeq?: number;
  canvasIdx?: number;
  standalone?: boolean;
}

export const SandboxCanvas: React.FC<SandboxCanvasProps> = ({
  canvas,
  caption,
  states,
  pick,
  topicKey,
  turnKey,
  seq,
  origSeq,
  canvasIdx = 0,
  standalone = false,
}) => {
  const ui = useUi();
  const desktop: boolean = useIsDesktop();
  const navigate = useNavigate();
  const excerptCtx = useContext(NoteExcerptCtx);

  const theme: 'light' | 'dark' = ui.light ? 'light' : 'dark';
  const initialThemeRef = useRef<'light' | 'dark'>(theme);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const token: string = useMemo(() => createCanvasToken(), []);

  const canvasStates: TurnCanvasState[] = useMemo(() => {
    if (canvas.states?.length) return canvas.states;
    if (states.length > 1) return states.map(([label]) => ({ label, value: label }));
    return [];
  }, [canvas.states, states]);

  const initialIdx: number = useMemo(() => {
    const raw = canvas.pick ?? pick ?? 0;
    return canvasStates.length ? Math.max(0, Math.min(raw, canvasStates.length - 1)) : 0;
  }, [canvas.pick, pick, canvasStates.length]);

  const [stateIdx, setStateIdx] = useState<number>(initialIdx);
  const [height, setHeight] = useState<number>(CANVAS_DEFAULT_HEIGHT);
  const [selected, setSelected] = useState<SelectedCanvasItem | null>(null);
  const [scriptError, setScriptError] = useState<boolean>(false);
  const [excerptDone, setExcerptDone] = useState<boolean>(false);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);

  const safeIdx: number = canvasStates.length ? Math.max(0, Math.min(stateIdx, canvasStates.length - 1)) : 0;
  const activeState: TurnCanvasState | undefined = canvasStates[safeIdx];
  const displayCaption: string = caption.trim() || canvas.caption || '交互图解';

  const fallbackImages: DrawnImage[] = useMemo(() => {
    const out: DrawnImage[] = [];
    for (const [label, pic] of states) {
      if (pic.startsWith('img:')) {
        out.push({ id: pic.slice(4), note: label ? `${label} · ${displayCaption}` : displayCaption });
      }
    }
    return out;
  }, [states, displayCaption]);

  useEffect(() => {
    setScriptError(false);
    setSelected(null);
  }, [canvas.html, safeIdx]);

  useEffect(() => {
    if (!excerptDone) return undefined;
    const t: number = window.setTimeout(() => setExcerptDone(false), 1800);
    return () => window.clearTimeout(t);
  }, [excerptDone]);

  const srcDoc: string = useMemo(
    () =>
      buildCanvasSrcDoc({
        html: canvas.html,
        theme: initialThemeRef.current,
        varyName: canvas.vary_name,
        stateValue: activeState?.value,
        token,
        mode: standalone ? 'split' : 'inline',
      }),
    [canvas.html, canvas.vary_name, activeState?.value, token, standalone],
  );

  const pushTheme = useCallback(
    (nextTheme: 'light' | 'dark'): void => {
      try {
        frameRef.current?.contentWindow?.postMessage(
          { [CANVAS_MSG_TAG]: 1, token, type: 'theme', theme: nextTheme },
          '*',
        );
      } catch {
        /* 沙箱尚未就绪时由 onLoad 再次同步 */
      }
    },
    [token],
  );

  useEffect(() => {
    initialThemeRef.current = theme;
    pushTheme(theme);
  }, [theme, pushTheme]);

  const doExcerpt = useCallback(
    (text: string, heading?: string): void => {
      if (!excerptCtx || !text.trim()) return;
      excerptCtx.onExcerpt({
        text: text.trim(),
        heading: heading || displayCaption,
        ...(seq ? { seq } : {}),
        ...(origSeq ? { origSeq } : {}),
        ...(topicKey ? { topicKey } : {}),
        kind: 'paragraph',
      });
      setExcerptDone(true);
    },
    [excerptCtx, displayCaption, seq, origSeq, topicKey],
  );

  const doAsk = useCallback(
    (prompt: string): void => {
      if (!topicKey || !prompt.trim()) return;
      dispatchNoteComposerInsert(topicKey, prompt);
    },
    [topicKey],
  );

  useEffect(() => {
    const onMessage = (ev: MessageEvent): void => {
      if (!frameRef.current || ev.source !== frameRef.current.contentWindow) return;
      const msg = parseCanvasMessage(ev.data, token);
      if (!msg) return;
      switch (msg.type) {
        case 'resize': {
          const maxH: number = standalone ? 2400 : CANVAS_MAX_INLINE_HEIGHT;
          setHeight(Math.max(CANVAS_MIN_HEIGHT, Math.min(maxH, msg.height)));
          break;
        }
        case 'select': {
          if (!msg.label && !msg.detail) setSelected(null);
          else setSelected({ kind: 'node', label: msg.label || '选中节点', detail: msg.detail });
          break;
        }
        case 'selection': {
          setSelected({ kind: 'selection', label: '选中文字', detail: msg.text });
          break;
        }
        case 'ask': {
          doAsk(msg.prompt);
          break;
        }
        case 'excerpt': {
          doExcerpt(msg.text, msg.heading);
          break;
        }
        case 'error': {
          setScriptError(true);
          break;
        }
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [token, standalone, doAsk, doExcerpt]);

  const clearSelection = (): void => {
    setSelected(null);
    try {
      frameRef.current?.contentWindow?.postMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'clear-selection' }, '*');
    } catch {
      /* ignore */
    }
  };

  if (scriptError && fallbackImages.length > 0) {
    return (
      <FigureImages
        caption={displayCaption}
        states={states}
        pick={pick}
        fallbackNotice="画布脚本异常，已自动切回静态图"
      />
    );
  }

  const canSplit: boolean = !standalone && Boolean(topicKey && turnKey);

  return (
    <figure className="cv-canvas" data-testid="sandbox-canvas" data-canvas-id={canvas.id}>
      <div className="cv-canvas-hd">
        <figcaption className="cv-canvas-title" title={displayCaption}>
          {displayCaption}
        </figcaption>
        <div className="cv-canvas-acts">
          {canvasStates.length > 1 ? (
            <div className="cv-canvas-seg" role="tablist" aria-label="切换图解档位">
              {canvasStates.map((st: TurnCanvasState, i: number) => (
                <button
                  key={`${st.label}-${i}`}
                  type="button"
                  role="tab"
                  aria-selected={i === safeIdx}
                  className={`cv-canvas-seg-btn${i === safeIdx ? ' on' : ''}`}
                  onClick={() => setStateIdx(i)}
                >
                  {st.label || `档位 ${i + 1}`}
                </button>
              ))}
            </div>
          ) : null}
          {excerptCtx ? (
            <button
              type="button"
              className={`cv-canvas-btn${excerptDone ? ' is-done' : ''}`}
              data-testid="canvas-excerpt-btn"
              title="将图解要点摘录进笔记"
              onClick={() =>
                doExcerpt(
                  formatCanvasExcerptText(displayCaption, selected?.label, selected?.detail),
                  displayCaption,
                )
              }
            >
              {excerptDone ? <Check aria-hidden="true" /> : <BookmarkPlus aria-hidden="true" />}
              <span>{excerptDone ? '已摘录' : '摘录'}</span>
            </button>
          ) : null}
          {topicKey ? (
            <button
              type="button"
              className="cv-canvas-btn"
              data-testid="canvas-ask-btn"
              title="引用此图解追问"
              onClick={() =>
                doAsk(formatCanvasAskPrompt(displayCaption, selected?.label, selected?.detail))
              }
            >
              <MessageSquarePlus aria-hidden="true" />
              <span>追问</span>
            </button>
          ) : null}
          {canSplit ? (
            <button
              type="button"
              className="cv-canvas-btn"
              data-testid="canvas-split-btn"
              title={desktop ? '在右侧分屏展开此图解' : '全屏查看此图解'}
              onClick={() => {
                if (!topicKey || !turnKey) return;
                openCanvasInSplit({
                  topicKey,
                  turnKey,
                  canvasIdx,
                  caption: displayCaption,
                  canvas,
                  states,
                  pick: safeIdx,
                  seq,
                  origSeq,
                  desktop,
                  navigate,
                });
              }}
            >
              <Columns2 aria-hidden="true" />
              <span>{desktop ? '分屏展开' : '全屏'}</span>
            </button>
          ) : null}
          {fallbackImages.length > 0 ? (
            <button
              type="button"
              className="cv-canvas-btn"
              data-testid="canvas-static-btn"
              title="查看静态图（同步版 PNG）"
              onClick={() => setLightboxOpen(true)}
            >
              <ImageIcon aria-hidden="true" />
              <span>静态图</span>
            </button>
          ) : null}
        </div>
      </div>

      <div className="cv-canvas-stage">
        <iframe
          ref={frameRef}
          className="cv-canvas-frame"
          title={displayCaption}
          sandbox="allow-scripts"
          referrerPolicy="no-referrer"
          srcDoc={srcDoc}
          style={{ height: `${height}px` }}
          onLoad={() => pushTheme(theme)}
        />
      </div>

      {selected ? (
        <div className="cv-canvas-sel" data-testid="canvas-selection-bar">
          <span className="cv-canvas-sel-tx" title={selected.detail || selected.label}>
            <strong>{selected.label}</strong>
            {selected.detail && selected.detail !== selected.label ? selected.detail : ''}
          </span>
          <div className="cv-canvas-sel-acts">
            {excerptCtx ? (
              <button
                type="button"
                className="cv-canvas-btn"
                data-testid="canvas-sel-excerpt"
                onClick={() =>
                  doExcerpt(
                    formatCanvasExcerptText(displayCaption, selected.label, selected.detail),
                    selected.label,
                  )
                }
              >
                <BookmarkPlus aria-hidden="true" />
                <span>摘录此项</span>
              </button>
            ) : null}
            {topicKey ? (
              <button
                type="button"
                className="cv-canvas-btn"
                data-testid="canvas-sel-ask"
                onClick={() =>
                  doAsk(formatCanvasAskPrompt(displayCaption, selected.label, selected.detail))
                }
              >
                <MessageSquarePlus aria-hidden="true" />
                <span>追问此项</span>
              </button>
            ) : null}
            <button
              type="button"
              className="cv-canvas-btn"
              aria-label="取消选中"
              title="取消选中"
              onClick={clearSelection}
            >
              <X aria-hidden="true" />
            </button>
          </div>
        </div>
      ) : null}

      {scriptError ? (
        <div className="cv-canvas-note">画布脚本执行异常，部分交互可能不可用。</div>
      ) : null}

      {lightboxOpen && fallbackImages.length > 0 ? (
        <Lightbox
          images={fallbackImages}
          at={Math.min(safeIdx, fallbackImages.length - 1)}
          onAt={(i: number) => setStateIdx(i)}
          onClose={() => setLightboxOpen(false)}
        />
      ) : null}
    </figure>
  );
};
