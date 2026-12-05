/**
 * 网页端截屏与发送前裁切/标注/打码的纯逻辑层（不依赖 React，单测可直接导入验证）。
 */

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Point {
  x: number;
  y: number;
}

export type CaptureTool = 'crop' | 'rect' | 'arrow' | 'pen' | 'mosaic' | 'text';
export type ResizeHandle = 'nw' | 'n' | 'ne' | 'e' | 'se' | 's' | 'sw' | 'w';

export type Annotation =
  | { id: string; tool: 'rect'; rect: Rect; color: string; size: number }
  | { id: string; tool: 'arrow'; from: Point; to: Point; color: string; size: number }
  | { id: string; tool: 'pen'; points: Point[]; color: string; size: number }
  | { id: string; tool: 'mosaic'; rect: Rect; block: number }
  | { id: string; tool: 'text'; at: Point; text: string; color: string; size: number };

export const CAPTURE_COLORS = ['#ef4444', '#f59e0b', '#22c55e', '#2563eb', '#111318', '#ffffff'] as const;
export const CAPTURE_SIZES = [2, 4, 7] as const;

export function canScreenCapture(): boolean {
  return typeof navigator !== 'undefined'
    && typeof navigator.mediaDevices?.getDisplayMedia === 'function';
}

export function normalizeRect(x1: number, y1: number, x2: number, y2: number): Rect {
  const x = Math.min(x1, x2);
  const y = Math.min(y1, y2);
  return { x, y, w: Math.abs(x2 - x1), h: Math.abs(y2 - y1) };
}

export function clampRect(r: Rect, maxW: number, maxH: number, minSide = 8): Rect {
  const w = Math.max(minSide, Math.min(Math.round(r.w), maxW));
  const h = Math.max(minSide, Math.min(Math.round(r.h), maxH));
  const x = Math.max(0, Math.min(Math.round(r.x), Math.max(0, maxW - w)));
  const y = Math.max(0, Math.min(Math.round(r.y), Math.max(0, maxH - h)));
  return { x, y, w, h };
}

export function moveRect(r: Rect, dx: number, dy: number, maxW: number, maxH: number): Rect {
  const x = Math.max(0, Math.min(Math.round(r.x + dx), Math.max(0, maxW - r.w)));
  const y = Math.max(0, Math.min(Math.round(r.y + dy), Math.max(0, maxH - r.h)));
  return { x, y, w: r.w, h: r.h };
}

export function resizeRect(r: Rect, handle: ResizeHandle, dx: number, dy: number, maxW: number, maxH: number, minSide = 16): Rect {
  let left = r.x;
  let right = r.x + r.w;
  let top = r.y;
  let bottom = r.y + r.h;

  if (handle.includes('w')) left = Math.max(0, Math.min(right - minSide, left + dx));
  if (handle.includes('e')) right = Math.min(maxW, Math.max(left + minSide, right + dx));
  if (handle.includes('n')) top = Math.max(0, Math.min(bottom - minSide, top + dy));
  if (handle.includes('s')) bottom = Math.min(maxH, Math.max(top + minSide, bottom + dy));

  return {
    x: Math.round(left),
    y: Math.round(top),
    w: Math.round(right - left),
    h: Math.round(bottom - top),
  };
}

export function hitHandle(r: Rect, px: number, py: number, tol = 10): ResizeHandle | null {
  const cx = r.x + r.w / 2;
  const cy = r.y + r.h / 2;
  const points: [ResizeHandle, number, number][] = [
    ['nw', r.x, r.y],
    ['n', cx, r.y],
    ['ne', r.x + r.w, r.y],
    ['e', r.x + r.w, cy],
    ['se', r.x + r.w, r.y + r.h],
    ['s', cx, r.y + r.h],
    ['sw', r.x, r.y + r.h],
    ['w', r.x, cy],
  ];
  for (const [name, hx, hy] of points) {
    if (Math.abs(px - hx) <= tol && Math.abs(py - hy) <= tol) return name;
  }
  return null;
}

export function pointInRect(r: Rect, px: number, py: number): boolean {
  return px >= r.x && px <= r.x + r.w && py >= r.y && py <= r.y + r.h;
}

export function formatShotName(now: Date = new Date()): string {
  const pad = (n: number): string => String(n).padStart(2, '0');
  return `截图-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}.png`;
}

export interface MosaicCell {
  x: number;
  y: number;
  w: number;
  h: number;
  sampleX: number;
  sampleY: number;
}

/** 计算马赛克区域网格，供 Canvas 读取像素均色后不可逆覆盖 */
export function mosaicCells(rect: Rect, block = 12, maxW = Infinity, maxH = Infinity): MosaicCell[] {
  const step = Math.max(6, Math.round(block));
  const x0 = Math.max(0, Math.floor(rect.x));
  const y0 = Math.max(0, Math.floor(rect.y));
  const x1 = Math.min(maxW, Math.ceil(rect.x + rect.w));
  const y1 = Math.min(maxH, Math.ceil(rect.y + rect.h));
  const out: MosaicCell[] = [];
  for (let y = y0; y < y1; y += step) {
    for (let x = x0; x < x1; x += step) {
      const w = Math.min(step, x1 - x);
      const h = Math.min(step, y1 - y);
      out.push({
        x,
        y,
        w,
        h,
        sampleX: Math.min(x1 - 1, x + Math.floor(w / 2)),
        sampleY: Math.min(y1 - 1, y + Math.floor(h / 2)),
      });
    }
  }
  return out;
}

/** 在给定 Canvas 2D 上下文上绘制一条标注（坐标系为原图自然像素，可用 offsetX/offsetY 裁切偏移） */
export function drawAnnotation(
  ctx: CanvasRenderingContext2D,
  ann: Annotation,
  sourcePixels: ImageData | null,
  offsetX = 0,
  offsetY = 0,
): void {
  ctx.save();
  if (ann.tool === 'mosaic') {
    const cells = mosaicCells(ann.rect, ann.block, sourcePixels ? sourcePixels.width : Infinity, sourcePixels ? sourcePixels.height : Infinity);
    for (const c of cells) {
      if (sourcePixels) {
        const idx = (c.sampleY * sourcePixels.width + c.sampleX) * 4;
        const r = sourcePixels.data[idx] ?? 120;
        const g = sourcePixels.data[idx + 1] ?? 120;
        const b = sourcePixels.data[idx + 2] ?? 120;
        ctx.fillStyle = `rgb(${r},${g},${b})`;
      } else {
        ctx.fillStyle = '#888888';
      }
      ctx.fillRect(c.x - offsetX, c.y - offsetY, c.w, c.h);
    }
    ctx.restore();
    return;
  }

  ctx.strokeStyle = ann.color;
  ctx.fillStyle = ann.color;
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';

  if (ann.tool === 'rect') {
    ctx.lineWidth = ann.size;
    ctx.strokeRect(ann.rect.x - offsetX, ann.rect.y - offsetY, ann.rect.w, ann.rect.h);
  } else if (ann.tool === 'arrow') {
    const x1 = ann.from.x - offsetX;
    const y1 = ann.from.y - offsetY;
    const x2 = ann.to.x - offsetX;
    const y2 = ann.to.y - offsetY;
    const angle = Math.atan2(y2 - y1, x2 - x1);
    const headLen = Math.max(12, ann.size * 4);
    ctx.lineWidth = ann.size;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - headLen * Math.cos(angle - Math.PI / 6), y2 - headLen * Math.sin(angle - Math.PI / 6));
    ctx.lineTo(x2 - headLen * Math.cos(angle + Math.PI / 6), y2 - headLen * Math.sin(angle + Math.PI / 6));
    ctx.closePath();
    ctx.fill();
  } else if (ann.tool === 'pen') {
    if (ann.points.length >= 2) {
      ctx.lineWidth = ann.size;
      ctx.beginPath();
      ctx.moveTo(ann.points[0].x - offsetX, ann.points[0].y - offsetY);
      for (let i = 1; i < ann.points.length; i += 1) {
        ctx.lineTo(ann.points[i].x - offsetX, ann.points[i].y - offsetY);
      }
      ctx.stroke();
    }
  } else if (ann.tool === 'text') {
    const fontSize = Math.max(16, ann.size * 5 + 10);
    ctx.font = `600 ${fontSize}px -apple-system, BlinkMacSystemFont, "PingFang SC", "Segoe UI", sans-serif`;
    ctx.textBaseline = 'top';
    const lines = ann.text.split('\n');
    const lh = Math.round(fontSize * 1.3);
    lines.forEach((line, idx) => {
      const tx = ann.at.x - offsetX;
      const ty = ann.at.y - offsetY + idx * lh;
      ctx.lineWidth = 3;
      ctx.strokeStyle = ann.color === '#ffffff' ? 'rgba(17,19,24,0.75)' : 'rgba(255,255,255,0.85)';
      ctx.strokeText(line, tx, ty);
      ctx.fillText(line, tx, ty);
    });
  }
  ctx.restore();
}

/** 通过浏览器 Screen Capture API 抓一帧高清静态图，立刻释放共享轨道 */
export async function captureScreenFrame(): Promise<{ url: string; width: number; height: number; cleanup: () => void }> {
  if (!canScreenCapture()) {
    throw new Error('当前浏览器或内嵌容器不支持网页直接截屏，可用系统或飞书快捷键截屏后 Ctrl/⌘+V 粘贴');
  }
  const stream = await navigator.mediaDevices.getDisplayMedia({
    video: { displaySurface: 'monitor' } as MediaTrackConstraints,
    audio: false,
  });
  const video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  video.srcObject = stream;
  try {
    await new Promise<void>((resolve, reject) => {
      const onReady = (): void => resolve();
      video.onloadedmetadata = () => {
        void video.play().then(onReady).catch(reject);
      };
      video.onerror = () => reject(new Error('无法读取屏幕画面'));
    });
    // 等待浏览器合成一帧有效像素
    await new Promise<void>((r) => window.requestAnimationFrame(() => window.requestAnimationFrame(() => r())));
    const width = video.videoWidth || 1280;
    const height = video.videoHeight || 720;
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) throw new Error('浏览器画布初始化失败');
    ctx.drawImage(video, 0, 0, width, height);
    const blob = await new Promise<Blob>((resolve, reject) => {
      canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('截屏导出失败'))), 'image/png');
    });
    const url = URL.createObjectURL(blob);
    return { url, width, height, cleanup: () => URL.revokeObjectURL(url) };
  } finally {
    stream.getTracks().forEach((track) => track.stop());
    video.srcObject = null;
  }
}
