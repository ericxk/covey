/**
 * 用量战报 v2.1 导出与剪贴板工具：
 * - 将共享 600 × 820 纯 SVG 光栅化到 2 倍高清画布（1200 × 1640）；
 * - 缩放到 150 × 205 探测画布一次读像素，按“不透明像素占比 > 90% 且非主色占比 ≥ 0.5%”拦截空白/透明/纯色异常图，
 *   避免 48 点网格抽样误伤 m13 / m24 / m26 等留白较多的正常海报；
 * - 复制图片在点击同步调用栈内直接发起 clipboard.write，保活 Safari / iOS / 飞书内置浏览器用户手势。
 */

export const V2_POSTER_W = 600;
export const V2_POSTER_H = 820;
export const V2_POSTER_SCALE = 2;
export const V2_EXPORT_W = V2_POSTER_W * V2_POSTER_SCALE;
export const V2_EXPORT_H = V2_POSTER_H * V2_POSTER_SCALE;
export const V2_MIN_PNG_BYTES = 4096;

const PROBE_W = 150;
const PROBE_H = 205;
const MIN_OPAQUE_RATIO = 0.9;
const MIN_NON_DOMINANT_RATIO = 0.005;
const SVG_LOAD_TIMEOUT_MS = 10_000;
const COLOR_BUCKETS = 32_768; // 5-bit per channel (32 × 32 × 32)

export type V2CopyImageStatus = 'copied' | 'unsupported' | 'denied' | 'failed';

let sharedProbeCanvas: HTMLCanvasElement | null = null;

/** 按不透明像素占比（> 90%）与非主色像素占比（≥ 0.5%）判断画布是否确实绘出了海报 */
export function hasRenderedPosterPixels(data: Uint8ClampedArray, pixelCount: number): boolean {
  if (pixelCount <= 0 || data.length < pixelCount * 4) return false;
  const counts = new Uint32Array(COLOR_BUCKETS);
  let opaqueCount = 0;
  let maxBucket = 0;
  for (let i = 0; i < pixelCount; i += 1) {
    const off = i * 4;
    if (data[off + 3] < 200) continue;
    opaqueCount += 1;
    const key = ((data[off] >> 3) << 10) | ((data[off + 1] >> 3) << 5) | (data[off + 2] >> 3);
    const next = counts[key] + 1;
    counts[key] = next;
    if (next > maxBucket) maxBucket = next;
  }
  if (opaqueCount / pixelCount <= MIN_OPAQUE_RATIO) return false;
  return (opaqueCount - maxBucket) / opaqueCount >= MIN_NON_DOMINANT_RATIO;
}

function readProbePixels(
  canvas: { width: number; height: number; getContext?: HTMLCanvasElement['getContext'] },
): { data: Uint8ClampedArray; pixels: number } | null {
  if (typeof canvas.getContext !== 'function') return null;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  if (typeof document !== 'undefined' && typeof HTMLCanvasElement !== 'undefined' && canvas instanceof HTMLCanvasElement) {
    if (!sharedProbeCanvas) sharedProbeCanvas = document.createElement('canvas');
    sharedProbeCanvas.width = PROBE_W;
    sharedProbeCanvas.height = PROBE_H;
    const pCtx = sharedProbeCanvas.getContext('2d', { willReadFrequently: true });
    if (!pCtx) return null;
    pCtx.clearRect(0, 0, PROBE_W, PROBE_H);
    pCtx.drawImage(canvas, 0, 0, PROBE_W, PROBE_H);
    return { data: pCtx.getImageData(0, 0, PROBE_W, PROBE_H).data, pixels: PROBE_W * PROBE_H };
  }
  if (typeof ctx.getImageData !== 'function') return null;
  return { data: ctx.getImageData(0, 0, PROBE_W, PROBE_H).data, pixels: PROBE_W * PROBE_H };
}

/** 校验目标画布已按 2 倍高清尺寸（1200 × 1640）绘制，且不是全透明或单一纯色的空白图 */
export function isV2CanvasReady(
  canvas: { width: number; height: number; getContext?: HTMLCanvasElement['getContext'] } | null,
): boolean {
  if (!canvas || canvas.width !== V2_EXPORT_W || canvas.height !== V2_EXPORT_H) return false;
  const sample = readProbePixels(canvas);
  if (!sample) return false;
  return hasRenderedPosterPixels(sample.data, sample.pixels);
}

function canvasToBlob(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise((resolve) => {
    if (typeof canvas.toBlob !== 'function') {
      resolve(null);
      return;
    }
    canvas.toBlob((blob) => resolve(blob), 'image/png');
  });
}

function loadSvgImage(svgMarkup: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const svgBlob = new Blob([svgMarkup], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(svgBlob);
    const img = new Image();
    img.decoding = 'sync';
    let settled = false;
    const finish = (cb: () => void): void => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      URL.revokeObjectURL(url);
      cb();
    };
    const timer = window.setTimeout(() => {
      finish(() => reject(new Error('SVG 战报图像加载超时')));
    }, SVG_LOAD_TIMEOUT_MS);
    img.onload = () => finish(() => resolve(img));
    img.onerror = () => finish(() => reject(new Error('SVG 战报图像解码失败')));
    img.src = url;
  });
}

/** 将纯 SVG 字符串光栅化到 1200 × 1640 高清画布并编码为非空白 PNG Blob */
export async function renderSvgToPngBlob(svgMarkup: string): Promise<Blob | null> {
  if (!svgMarkup || !svgMarkup.includes('<svg')) return null;
  if (typeof document === 'undefined' || typeof Image === 'undefined') return null;
  const canvas: HTMLCanvasElement = document.createElement('canvas');
  canvas.width = V2_EXPORT_W;
  canvas.height = V2_EXPORT_H;
  try {
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    const img = await loadSvgImage(svgMarkup);
    ctx.clearRect(0, 0, V2_EXPORT_W, V2_EXPORT_H);
    ctx.drawImage(img, 0, 0, V2_EXPORT_W, V2_EXPORT_H);
    if (!isV2CanvasReady(canvas)) return null;
    const blob = await canvasToBlob(canvas);
    if (!blob || blob.size < V2_MIN_PNG_BYTES) return null;
    return blob;
  } finally {
    // 立即释放 1200 × 1640 像素缓冲，避免 iOS 连点导出触发画布内存上限
    canvas.width = 0;
    canvas.height = 0;
  }
}

/**
 * 复制 2 倍高清 PNG 到系统剪贴板：
 * 严格在点击同步调用栈内直接发起 clipboard.write（不在 write 前 await），保活 Safari / iOS / 飞书 iOS 手势。
 */
export async function copyV2PngToClipboard(
  makeBlob: () => Promise<Blob | null>,
  preparedBlob?: Blob | null,
): Promise<V2CopyImageStatus> {
  const CItem = (typeof window !== 'undefined'
    ? (window as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem
    : (globalThis as unknown as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem);
  if (typeof navigator === 'undefined' || !navigator.clipboard?.write || !CItem) {
    return 'unsupported';
  }
  const ENCODE_ERR = 'COVEY_V2_PNG_ENCODE_FAILED';
  let encodeFailed = false;
  try {
    const payload: Blob | Promise<Blob> = preparedBlob ?? makeBlob().then(
      (blob) => {
        if (!blob) {
          encodeFailed = true;
          throw new Error(ENCODE_ERR);
        }
        return blob;
      },
      (err: unknown) => {
        encodeFailed = true;
        throw err;
      },
    );
    const item = new CItem({ 'image/png': payload as unknown as Blob });
    await navigator.clipboard.write([item]);
    return 'copied';
  } catch (err: unknown) {
    if (encodeFailed || (err instanceof Error && err.message === ENCODE_ERR)) return 'failed';
    const name = err instanceof Error ? err.name : '';
    if (name === 'NotAllowedError' || name === 'SecurityError') return 'denied';
    if (name === 'NotSupportedError' || name === 'TypeError') return 'unsupported';
    return 'failed';
  }
}

/** 一键复制纯文本发群配文（兼容不支持 Clipboard API 的受限 WebView，复制后还原焦点） */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  const clean = text.trim();
  if (!clean) return false;
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(clean);
      return true;
    } catch {
      // 回退到离屏 textarea 复制
    }
  }
  if (typeof document === 'undefined') return false;
  const prevActive = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const ta = document.createElement('textarea');
  ta.value = clean;
  ta.setAttribute('readonly', 'true');
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  let ok = false;
  try {
    ta.focus();
    ta.select();
    ta.setSelectionRange(0, clean.length);
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  } finally {
    document.body.removeChild(ta);
    prevActive?.focus({ preventScroll: true });
  }
  return ok;
}
