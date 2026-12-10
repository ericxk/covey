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
  advanceCanvasLoad,
  buildCanvasSrcDoc,
  canPushCanvasTheme,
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
  const themeRef = useRef<'light' | 'dark'>(theme);
  const frameRef = useRef<HTMLIFrameElement>(null);
  const readyTimerRef = useRef<number | null>(null);
  const frameStateRef = useRef<{
    token: string;
    loads: number;
    ready: boolean;
    navBlocked: boolean;
    scriptError: boolean;
    syncedTheme: 'light' | 'dark';
  }>({
    token: '',
    loads: 0,
    ready: false,
    navBlocked: false,
    scriptError: false,
    syncedTheme: theme,
  });

  const getFrameState = useCallback((forToken: string, forTheme: 'light' | 'dark') => {
    if (frameStateRef.current.token !== forToken) {
      frameStateRef.current = {
        token: forToken,
        loads: 0,
        ready: false,
        navBlocked: false,
        scriptError: false,
        syncedTheme: forTheme,
      };
    }
    return frameStateRef.current;
  }, []);

  const canvasStates: TurnCanvasState[] = useMemo(() => {
    if (canvas.states?.length) return canvas.states;
    if (states.length > 1) return states.map(([label]) => ({ label, value: label }));
    return [];
  }, [canvas.states, states]);

  const initialIdx: number = useMemo(() => {
    const raw = standalone ? pick : (canvas.pick ?? pick ?? 0);
    return canvasStates.length ? Math.max(0, Math.min(raw, canvasStates.length - 1)) : 0;
  }, [standalone, canvas.pick, pick, canvasStates.length]);

  const [stateIdx, setStateIdx] = useState<number>(initialIdx);
  const [height, setHeight] = useState<number>(CANVAS_DEFAULT_HEIGHT);
  const [selected, setSelected] = useState<SelectedCanvasItem | null>(null);
  const [scriptError, setScriptError] = useState<boolean>(false);
  const [navBlocked, setNavBlocked] = useState<boolean>(false);
  const [excerptDone, setExcerptDone] = useState<boolean>(false);
  const [lightboxOpen, setLightboxOpen] = useState<boolean>(false);

  useEffect(() => {
    if (standalone) setStateIdx(initialIdx);
  }, [standalone, initialIdx]);

  const safeIdx: number = canvasStates.length ? Math.max(0, Math.min(stateIdx, canvasStates.length - 1)) : 0;
  const activeState: TurnCanvasState | undefined = canvasStates[safeIdx];
  const displayCaption: string = caption.trim() || canvas.caption || '图解';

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
    if (!excerptDone) return undefined;
    const t: number = window.setTimeout(() => setExcerptDone(false), 1800);
    return () => window.clearTimeout(t);
  }, [excerptDone]);

  // 每次切换图解内容或档位轮换通信令牌并重建 iframe，杜绝旧文档卸载/加载事件串扰新实例
  const { token, srcDoc, bakedTheme } = useMemo(() => {
    const nextToken: string = createCanvasToken();
    const nextTheme: 'light' | 'dark' = initialThemeRef.current;
    return {
      token: nextToken,
      bakedTheme: nextTheme,
      srcDoc: buildCanvasSrcDoc({
        html: canvas.html,
        theme: nextTheme,
        varyName: canvas.vary_name,
        stateValue: activeState?.value,
        token: nextToken,
        mode: standalone ? 'split' : 'inline',
      }),
    };
  }, [canvas.html, canvas.vary_name, activeState?.value, standalone]);

  useEffect(() => {
    getFrameState(token, bakedTheme);
    if (readyTimerRef.current) {
      window.clearTimeout(readyTimerRef.current);
      readyTimerRef.current = null;
    }
    setNavBlocked(false);
    setScriptError(false);
    setSelected(null);
    return () => {
      if (readyTimerRef.current) {
        window.clearTimeout(readyTimerRef.current);
        readyTimerRef.current = null;
      }
    };
  }, [token, bakedTheme, getFrameState]);

  const pushTheme = useCallback(
    (nextTheme: 'light' | 'dark'): void => {
      try {
        frameRef.current?.contentWindow?.postMessage(
          { [CANVAS_MSG_TAG]: 1, token, type: 'theme', theme: nextTheme },
          '*',
        );
        getFrameState(token, bakedTheme).syncedTheme = nextTheme;
      } catch {
        /* 沙箱尚未就绪时由首载握手同步 */
      }
    },
    [token, bakedTheme, getFrameState],
  );

  useEffect(() => {
    themeRef.current = theme;
    initialThemeRef.current = theme;
    const st = getFrameState(token, bakedTheme);
    if (canPushCanvasTheme(st.loads, st.navBlocked, st.ready) && theme !== st.syncedTheme) {
      pushTheme(theme);
    }
  }, [theme, token, bakedTheme, getFrameState, pushTheme]);

  const handleFrameLoad = useCallback((): void => {
    const st = getFrameState(token, bakedTheme);
    if (st.navBlocked || st.scriptError) return;
    const next = advanceCanvasLoad(st.loads);
    st.loads = next.loads;
    if (next.navBlocked) {
      st.navBlocked = true;
      setNavBlocked(true);
      return;
    }
    if (next.allowTheme) {
      if (st.ready) {
        if (themeRef.current !== st.syncedTheme) {
          pushTheme(themeRef.current);
        }
      } else {
        if (readyTimerRef.current) window.clearTimeout(readyTimerRef.current);
        readyTimerRef.current = window.setTimeout(() => {
          const cur = getFrameState(token, bakedTheme);
          if (!cur.ready && !cur.navBlocked && !cur.scriptError) {
            cur.navBlocked = true;
            setNavBlocked(true);
          }
        }, 180);
      }
    }
  }, [token, bakedTheme, getFrameState, pushTheme]);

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
      const st = getFrameState(token, bakedTheme);
      // 已触发脚本异常回退静态图后，卸载 iframe 会引发 pagehide/nav，不再改判为异常跳转
      if (st.navBlocked || st.scriptError) return;
      const msg = parseCanvasMessage(ev.data, token);
      if (!msg) return;
      // 文档卸载跳转（pagehide）送达父页面时 ev.source 可能已断开为 null，只要随机令牌匹配即立即阻断
      if (msg.type === 'nav') {
        st.navBlocked = true;
        setNavBlocked(true);
        return;
      }
      if (!frameRef.current || ev.source !== frameRef.current.contentWindow) return;
      switch (msg.type) {
        case 'ready': {
          st.ready = true;
          if (readyTimerRef.current) {
            window.clearTimeout(readyTimerRef.current);
            readyTimerRef.current = null;
          }
          if (themeRef.current !== st.syncedTheme && canPushCanvasTheme(st.loads, st.navBlocked, true)) {
            pushTheme(themeRef.current);
          }
          break;
        }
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
        case 'error': {
          st.scriptError = true;
          if (readyTimerRef.current) {
            window.clearTimeout(readyTimerRef.current);
            readyTimerRef.current = null;
          }
          setScriptError(true);
          break;
        }
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [token, bakedTheme, standalone, getFrameState, pushTheme]);

  const clearSelection = (): void => {
    setSelected(null);
    const st = getFrameState(token, bakedTheme);
    if (!canPushCanvasTheme(st.loads, st.navBlocked, st.ready)) return;
    try {
      frameRef.current?.contentWindow?.postMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'clear-selection' }, '*');
    } catch {
      /* ignore */
    }
  };

  if (navBlocked && fallbackImages.length > 0) {
    return (
      <FigureImages
        caption={displayCaption}
        states={states}
        pick={safeIdx}
        fallbackNotice="检测到图解内异常跳转，已自动切回静态图"
      />
    );
  }

  if (scriptError && fallbackImages.length > 0) {
    return (
      <FigureImages
        caption={displayCaption}
        states={states}
        pick={safeIdx}
        fallbackNotice="图解脚本异常，已自动切回静态图"
      />
    );
  }

  const canSplit: boolean = !standalone && Boolean(topicKey && turnKey);

  return (
    <figure className="cv-canvas" data-testid="sandbox-canvas" data-canvas-id={canvas.id}>
      <div className="cv-canvas-hd">
        <div className="cv-canvas-hd-top">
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
        <div className="cv-canvas-warn" data-testid="canvas-trust-hint">
          图解内容由模型生成，不要在里面输入账号密码
        </div>
      </div>

      <div className="cv-canvas-stage">
        {navBlocked ? (
          <div className="cv-canvas-note" data-testid="canvas-nav-blocked">
            检测到图解内异常跳转，已停止加载该视图。
          </div>
        ) : (
          <iframe
            key={token}
            ref={frameRef}
            className="cv-canvas-frame"
            title={displayCaption}
            sandbox="allow-scripts"
            referrerPolicy="no-referrer"
            srcDoc={srcDoc}
            style={{ height: `${height}px` }}
            onLoad={handleFrameLoad}
          />
        )}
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
        <div className="cv-canvas-note">图解脚本执行异常，部分交互可能不可用。</div>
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
