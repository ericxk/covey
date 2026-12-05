/**
 * 网页端截屏与图片框选标注弹层（参考飞书聊天框截图交互）：
 * - 支持全图/框选裁切（8 方向句柄调节与拖动选区）
 * - 支持矩形框、箭头、画笔、像素马赛克打码、文字批注
 * - 支持 Ctrl/⌘+Z 撤销、重置、Esc 取消、Enter 完成并直接回填输入框附件
 */
import React, { useCallback, useEffect, useRef, useState } from 'react';
import { ArrowUpRight, Check, Crop, Grid3x3, Pencil, RotateCcw, Square, Type, Undo2, X } from 'lucide-react';
import {
  CAPTURE_COLORS,
  CAPTURE_SIZES,
  clampRect,
  drawAnnotation,
  formatShotName,
  hitHandle,
  moveRect,
  normalizeRect,
  pointInRect,
  resizeRect,
  type Annotation,
  type CaptureTool,
  type Point,
  type Rect,
  type ResizeHandle,
} from './screenCapture';
import './screenCapture.css';

export interface ScreenCaptureProps {
  imageUrl: string;
  filename?: string;
  /** true 时默认进入自由框选（截屏场景）；false 时默认选中整图（二次标注已有图片场景） */
  initialFullSelect?: boolean;
  onConfirm: (file: File) => void;
  onCancel: () => void;
}

const HANDLE_CURSORS: Record<ResizeHandle, string> = {
  nw: 'nwse-resize',
  se: 'nwse-resize',
  ne: 'nesw-resize',
  sw: 'nesw-resize',
  n: 'ns-resize',
  s: 'ns-resize',
  e: 'ew-resize',
  w: 'ew-resize',
};

export const ScreenCapture: React.FC<ScreenCaptureProps> = ({
  imageUrl,
  filename,
  initialFullSelect = false,
  onConfirm,
  onCancel,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const pixelsRef = useRef<ImageData | null>(null);

  const [imgSize, setImgSize] = useState<{ w: number; h: number } | null>(null);
  const [crop, setCrop] = useState<Rect | null>(null);
  const [tool, setTool] = useState<CaptureTool>('crop');
  const [color, setColor] = useState<string>(CAPTURE_COLORS[0]);
  const [size, setSize] = useState<number>(CAPTURE_SIZES[1]);
  const [annotations, setAnnotations] = useState<Annotation[]>([]);
  const [draftAnn, setDraftAnn] = useState<Annotation | null>(null);
  const [textDraft, setTextDraft] = useState<{ at: Point; value: string } | null>(null);
  const [cursor, setCursor] = useState<string>('crosshair');
  const [exporting, setExporting] = useState<boolean>(false);

  const dragRef = useRef<{
    mode: 'new-crop' | 'move-crop' | 'resize-crop' | 'draw';
    start: Point;
    startRect?: Rect;
    handle?: ResizeHandle;
    annId?: string;
  } | null>(null);

  // 加载底图并缓存原始像素（马赛克采样用）
  useEffect(() => {
    let alive = true;
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      if (!alive) return;
      imgRef.current = img;
      const w = img.naturalWidth || img.width;
      const h = img.naturalHeight || img.height;
      setImgSize({ w, h });
      const off = document.createElement('canvas');
      off.width = w;
      off.height = h;
      const octx = off.getContext('2d');
      if (octx) {
        octx.drawImage(img, 0, 0, w, h);
        try {
          pixelsRef.current = octx.getImageData(0, 0, w, h);
        } catch {
          pixelsRef.current = null;
        }
      }
      if (initialFullSelect) {
        setCrop({ x: 0, y: 0, w, h });
        setTool('rect');
      } else {
        setCrop({ x: Math.round(w * 0.1), y: Math.round(h * 0.1), w: Math.round(w * 0.8), h: Math.round(h * 0.8) });
        setTool('crop');
      }
    };
    img.src = imageUrl;
    return () => {
      alive = false;
    };
  }, [imageUrl, initialFullSelect]);

  // 绘制画布：底图 + 暗幕 + 清晰选区 + 所有标注 + 拖拽句柄
  useEffect(() => {
    const canvas = canvasRef.current;
    const img = imgRef.current;
    if (!canvas || !img || !imgSize) return;
    canvas.width = imgSize.w;
    canvas.height = imgSize.h;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.clearRect(0, 0, imgSize.w, imgSize.h);
    ctx.drawImage(img, 0, 0, imgSize.w, imgSize.h);

    const allAnns = draftAnn ? [...annotations, draftAnn] : annotations;
    for (const ann of allAnns) {
      drawAnnotation(ctx, ann, pixelsRef.current);
    }

    if (crop) {
      ctx.save();
      ctx.fillStyle = 'rgba(0, 0, 0, 0.52)';
      ctx.beginPath();
      ctx.rect(0, 0, imgSize.w, imgSize.h);
      ctx.rect(crop.x, crop.y, crop.w, crop.h);
      ctx.fill('evenodd');

      const scale = Math.max(1, imgSize.w / (canvas.clientWidth || imgSize.w));
      ctx.strokeStyle = '#60a5fa';
      ctx.lineWidth = Math.max(1.5, 2 * scale);
      ctx.strokeRect(crop.x, crop.y, crop.w, crop.h);

      const hr = Math.max(4, 5 * scale);
      const handles: [number, number][] = [
        [crop.x, crop.y],
        [crop.x + crop.w / 2, crop.y],
        [crop.x + crop.w, crop.y],
        [crop.x + crop.w, crop.y + crop.h / 2],
        [crop.x + crop.w, crop.y + crop.h],
        [crop.x + crop.w / 2, crop.y + crop.h],
        [crop.x, crop.y + crop.h],
        [crop.x, crop.y + crop.h / 2],
      ];
      ctx.fillStyle = '#ffffff';
      ctx.strokeStyle = '#2563eb';
      ctx.lineWidth = Math.max(1, 1.5 * scale);
      for (const [hx, hy] of handles) {
        ctx.fillRect(hx - hr, hy - hr, hr * 2, hr * 2);
        ctx.strokeRect(hx - hr, hy - hr, hr * 2, hr * 2);
      }
      ctx.restore();
    }
  }, [imgSize, crop, annotations, draftAnn]);

  const toImagePoint = (e: React.PointerEvent<HTMLCanvasElement>): Point => {
    const canvas = canvasRef.current;
    if (!canvas || !imgSize) return { x: 0, y: 0 };
    const box = canvas.getBoundingClientRect();
    const scaleX = imgSize.w / Math.max(1, box.width);
    const scaleY = imgSize.h / Math.max(1, box.height);
    return {
      x: Math.max(0, Math.min(imgSize.w, (e.clientX - box.left) * scaleX)),
      y: Math.max(0, Math.min(imgSize.h, (e.clientY - box.top) * scaleY)),
    };
  };

  const commitTextDraft = useCallback((): void => {
    if (!textDraft) return;
    const clean = textDraft.value.trim();
    if (clean) {
      setAnnotations((prev) => [
        ...prev,
        { id: `t-${Date.now()}`, tool: 'text', at: textDraft.at, text: clean, color, size },
      ]);
    }
    setTextDraft(null);
  }, [textDraft, color, size]);

  const handleConfirm = useCallback(async (): Promise<void> => {
    if (exporting || !imgRef.current || !imgSize) return;
    setExporting(true);
    try {
      const activeCrop = crop ? clampRect(crop, imgSize.w, imgSize.h) : { x: 0, y: 0, w: imgSize.w, h: imgSize.h };
      const finalAnns = textDraft && textDraft.value.trim()
        ? [...annotations, { id: `t-${Date.now()}`, tool: 'text' as const, at: textDraft.at, text: textDraft.value.trim(), color, size }]
        : annotations;
      const out = document.createElement('canvas');
      out.width = activeCrop.w;
      out.height = activeCrop.h;
      const ctx = out.getContext('2d');
      if (!ctx) return;
      ctx.drawImage(
        imgRef.current,
        activeCrop.x,
        activeCrop.y,
        activeCrop.w,
        activeCrop.h,
        0,
        0,
        activeCrop.w,
        activeCrop.h,
      );
      for (const ann of finalAnns) {
        drawAnnotation(ctx, ann, pixelsRef.current, activeCrop.x, activeCrop.y);
      }
      const blob = await new Promise<Blob | null>((resolve) => out.toBlob(resolve, 'image/png'));
      if (!blob) return;
      const name = filename && /\.(png|jpe?g|webp)$/iu.test(filename)
        ? filename.replace(/\.[^.]+$/u, '.png')
        : formatShotName();
      onConfirm(new File([blob], name, { type: 'image/png' }));
    } finally {
      setExporting(false);
    }
  }, [exporting, imgSize, crop, annotations, textDraft, color, size, filename, onConfirm]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        if (textDraft) {
          setTextDraft(null);
          return;
        }
        onCancel();
      } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        if (textDraft) return;
        e.preventDefault();
        setAnnotations((prev) => prev.slice(0, -1));
      } else if (e.key === 'Enter' && !textDraft) {
        e.preventDefault();
        void handleConfirm();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [textDraft, onCancel, handleConfirm]);

  const onPointerDown = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    if (!imgSize) return;
    if (textDraft) commitTextDraft();
    const pt = toImagePoint(e);
    e.currentTarget.setPointerCapture(e.pointerId);

    const canvas = canvasRef.current;
    const scale = canvas && canvas.clientWidth ? imgSize.w / canvas.clientWidth : 1;
    const tol = Math.max(10, 12 * scale);

    if (tool === 'crop') {
      if (crop) {
        const h = hitHandle(crop, pt.x, pt.y, tol);
        if (h) {
          dragRef.current = { mode: 'resize-crop', start: pt, startRect: crop, handle: h };
          return;
        }
        if (pointInRect(crop, pt.x, pt.y)) {
          dragRef.current = { mode: 'move-crop', start: pt, startRect: crop };
          return;
        }
      }
      dragRef.current = { mode: 'new-crop', start: pt };
      setCrop({ x: Math.round(pt.x), y: Math.round(pt.y), w: 1, h: 1 });
      return;
    }

    if (tool === 'text') {
      setTextDraft({ at: pt, value: '' });
      return;
    }

    const id = `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    dragRef.current = { mode: 'draw', start: pt, annId: id };
    if (tool === 'rect') {
      setDraftAnn({ id, tool: 'rect', rect: { x: pt.x, y: pt.y, w: 0, h: 0 }, color, size });
    } else if (tool === 'arrow') {
      setDraftAnn({ id, tool: 'arrow', from: pt, to: pt, color, size });
    } else if (tool === 'pen') {
      setDraftAnn({ id, tool: 'pen', points: [pt], color, size });
    } else if (tool === 'mosaic') {
      setDraftAnn({ id, tool: 'mosaic', rect: { x: pt.x, y: pt.y, w: 0, h: 0 }, block: Math.max(10, Math.round(12 * scale)) });
    }
  };

  const onPointerMove = (e: React.PointerEvent<HTMLCanvasElement>): void => {
    if (!imgSize) return;
    const pt = toImagePoint(e);
    const d = dragRef.current;
    if (!d) {
      if (tool === 'crop' && crop) {
        const canvas = canvasRef.current;
        const scale = canvas && canvas.clientWidth ? imgSize.w / canvas.clientWidth : 1;
        const h = hitHandle(crop, pt.x, pt.y, Math.max(10, 12 * scale));
        if (h) setCursor(HANDLE_CURSORS[h]);
        else if (pointInRect(crop, pt.x, pt.y)) setCursor('move');
        else setCursor('crosshair');
      } else {
        setCursor(tool === 'text' ? 'text' : 'crosshair');
      }
      return;
    }

    const dx = pt.x - d.start.x;
    const dy = pt.y - d.start.y;
    if (d.mode === 'new-crop') {
      setCrop(clampRect(normalizeRect(d.start.x, d.start.y, pt.x, pt.y), imgSize.w, imgSize.h, 8));
    } else if (d.mode === 'move-crop' && d.startRect) {
      setCrop(moveRect(d.startRect, dx, dy, imgSize.w, imgSize.h));
    } else if (d.mode === 'resize-crop' && d.startRect && d.handle) {
      setCrop(resizeRect(d.startRect, d.handle, dx, dy, imgSize.w, imgSize.h));
    } else if (d.mode === 'draw' && draftAnn) {
      if (draftAnn.tool === 'rect') {
        setDraftAnn({ ...draftAnn, rect: normalizeRect(d.start.x, d.start.y, pt.x, pt.y) });
      } else if (draftAnn.tool === 'mosaic') {
        setDraftAnn({ ...draftAnn, rect: normalizeRect(d.start.x, d.start.y, pt.x, pt.y) });
      } else if (draftAnn.tool === 'arrow') {
        setDraftAnn({ ...draftAnn, to: pt });
      } else if (draftAnn.tool === 'pen') {
        setDraftAnn({ ...draftAnn, points: [...draftAnn.points, pt] });
      }
    }
  };

  const onPointerUp = (): void => {
    const d = dragRef.current;
    dragRef.current = null;
    if (d?.mode === 'draw' && draftAnn) {
      const keep =
        draftAnn.tool === 'pen'
          ? draftAnn.points.length >= 2
          : draftAnn.tool === 'arrow'
            ? Math.hypot(draftAnn.to.x - draftAnn.from.x, draftAnn.to.y - draftAnn.from.y) >= 6
            : draftAnn.tool === 'rect' || draftAnn.tool === 'mosaic'
              ? draftAnn.rect.w >= 4 && draftAnn.rect.h >= 4
              : true;
      if (keep) setAnnotations((prev) => [...prev, draftAnn]);
      setDraftAnn(null);
    }
  };

  // 计算文字输入框的相对百分比位置
  const textPosStyle: React.CSSProperties | undefined = textDraft && imgSize
    ? { left: `${(textDraft.at.x / imgSize.w) * 100}%`, top: `${(textDraft.at.y / imgSize.h) * 100}%`, color }
    : undefined;

  const tools: { id: CaptureTool; label: string; icon: React.ReactNode }[] = [
    { id: 'crop', label: '裁切选区', icon: <Crop /> },
    { id: 'rect', label: '矩形框', icon: <Square /> },
    { id: 'arrow', label: '箭头', icon: <ArrowUpRight /> },
    { id: 'pen', label: '画笔', icon: <Pencil /> },
    { id: 'mosaic', label: '马赛克打码', icon: <Grid3x3 /> },
    { id: 'text', label: '文字', icon: <Type /> },
  ];

  const showStyleRow = tool === 'rect' || tool === 'arrow' || tool === 'pen' || tool === 'text';

  return (
    <div className="sc-mask" role="dialog" aria-modal="true" aria-label="截图与标注">
      <div className="sc-stage">
        <div className="sc-canvas-wrap">
          <canvas
            ref={canvasRef}
            className="sc-canvas"
            style={{ cursor }}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={onPointerUp}
          />
          {crop && imgSize ? (
            <div className="sc-dims">
              {crop.w} × {crop.h}
            </div>
          ) : null}
          {textDraft && textPosStyle ? (
            <input
              type="text"
              className="sc-text-in"
              style={textPosStyle}
              autoFocus
              value={textDraft.value}
              placeholder="输入批注，回车确认"
              onChange={(e) => setTextDraft({ ...textDraft, value: e.target.value })}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  e.stopPropagation();
                  commitTextDraft();
                } else if (e.key === 'Escape') {
                  e.stopPropagation();
                  setTextDraft(null);
                }
              }}
              onBlur={commitTextDraft}
            />
          ) : null}
        </div>
      </div>

      <div className="sc-dock">
        {showStyleRow ? (
          <div className="sc-subbar">
            <div className="sc-colors">
              {CAPTURE_COLORS.map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`sc-swatch${color === c ? ' on' : ''}`}
                  style={{ background: c }}
                  aria-label={`颜色 ${c}`}
                  onClick={() => setColor(c)}
                />
              ))}
            </div>
            <span className="sc-sep" />
            <div className="sc-sizes">
              {CAPTURE_SIZES.map((s) => (
                <button
                  key={s}
                  type="button"
                  className={`sc-sz${size === s ? ' on' : ''}`}
                  aria-label={`粗细 ${s}`}
                  onClick={() => setSize(s)}
                >
                  <i style={{ width: s + 4, height: s + 4 }} />
                </button>
              ))}
            </div>
          </div>
        ) : null}

        <div className="sc-bar">
          {tools.map((t) => (
            <button
              key={t.id}
              type="button"
              className={`sc-btn${tool === t.id ? ' on' : ''}`}
              onClick={() => setTool(t.id)}
              title={t.label}
              aria-label={t.label}
              aria-pressed={tool === t.id}
            >
              {t.icon}
              <span>{t.label}</span>
            </button>
          ))}
          <span className="sc-sep" />
          <button
            type="button"
            className="sc-btn"
            disabled={!annotations.length}
            onClick={() => setAnnotations((prev) => prev.slice(0, -1))}
            title="撤销（⌘/Ctrl+Z）"
            aria-label="撤销"
          >
            <Undo2 />
          </button>
          <button
            type="button"
            className="sc-btn"
            disabled={!imgSize}
            onClick={() => {
              setAnnotations([]);
              if (imgSize) setCrop({ x: 0, y: 0, w: imgSize.w, h: imgSize.h });
            }}
            title="重置为全图并清空标注"
            aria-label="重置"
          >
            <RotateCcw />
          </button>
          <span className="sc-sep" />
          <button type="button" className="sc-btn" onClick={onCancel} title="取消（Esc）" aria-label="取消">
            <X />
            <span>取消</span>
          </button>
          <button
            type="button"
            className="sc-btn pri"
            disabled={exporting || !imgSize}
            onClick={() => void handleConfirm()}
            title="应用并加入附件（Enter）"
          >
            <Check />
            <span>{exporting ? '处理中…' : '使用图片'}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
