/**
 * 用量战报 v2.1 导出与剪贴板工具：
 * - 将共享 600 × 820 纯 SVG 光栅化到 2 倍高清画布（1200 × 1640）；
 * - 校验画布尺寸与多点像素非空白，拒绝导出 300 × 150 默认空白图或单色空画布；
 * - 复制图片在点击同步调用栈内直接发起 clipboard.write，保活 Safari / iOS / 飞书内置浏览器用户手势。
 */

export const V2_POSTER_W = 600;
export const V2_POSTER_H = 820;
export const V2_POSTER_SCALE = 2;
export const V2_EXPORT_W = V2_POSTER_W * V2_POSTER_SCALE;
export const V2_EXPORT_H = V2_POSTER_H * V2_POSTER_SCALE;
export const V2_MIN_PNG_BYTES = 4096;

export type V2CopyImageStatus = 'copied' | 'unsupported' | 'denied' | 'failed';

/** 校验目标画布已按 2 倍高清尺寸（1200 × 1640）绘制，且不是全透明或单一纯色的空白图 */
export function isV2CanvasReady(canvas: { width: number; height: number; getContext?: HTMLCanvasElement['getContext'] } | null): boolean {
  if (!canvas || canvas.width !== V2_EXPORT_W || canvas.height !== V2_EXPORT_H) return false;
  if (typeof canvas.getContext !== 'function') return true;
  const ctx = canvas.getContext('2d');
  if (!ctx || typeof ctx.getImageData !== 'function') return true;
  // 在海报 6 × 8 网格采样 48 个点：既不拖慢主线程，又能拦截空白/透明/纯色异常图
  const colors = new Set<number>();
  let opaqueCount = 0;
  for (let row = 1; row <= 8; row += 1) {
    const y = Math.floor((V2_EXPORT_H * row) / 9);
    for (let col = 1; col <= 6; col += 1) {
      const x = Math.floor((V2_EXPORT_W * col) / 7);
      const px = ctx.getImageData(x, y, 1, 1).data;
      if (px[3] >= 200) {
        opaqueCount += 1;
        colors.add((px[0] << 16) | (px[1] << 8) | px[2]);
        if (colors.size >= 2 && opaqueCount >= 6) return true;
      }
    }
  }
  return opaqueCount >= 6 && colors.size >= 2;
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
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve(img);
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('SVG 战报图像解码失败'));
    };
    img.src = url;
  });
}

/** 将纯 SVG 字符串光栅化到 1200 × 1640 高清画布并编码为非空白 PNG Blob */
export async function renderSvgToPngBlob(svgMarkup: string, targetCanvas?: HTMLCanvasElement | null): Promise<Blob | null> {
  if (!svgMarkup || !svgMarkup.includes('<svg')) return null;
  if (typeof document === 'undefined' || typeof Image === 'undefined') return null;
  const canvas: HTMLCanvasElement = targetCanvas ?? document.createElement('canvas');
  canvas.width = V2_EXPORT_W;
  canvas.height = V2_EXPORT_H;
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  const img = await loadSvgImage(svgMarkup);
  ctx.clearRect(0, 0, V2_EXPORT_W, V2_EXPORT_H);
  ctx.drawImage(img, 0, 0, V2_EXPORT_W, V2_EXPORT_H);
  if (!isV2CanvasReady(canvas)) return null;
  const blob = await canvasToBlob(canvas);
  if (!blob || blob.size < V2_MIN_PNG_BYTES) return null;
  return blob;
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
  try {
    const payload: Blob | Promise<Blob> = preparedBlob ?? makeBlob().then((blob) => {
      if (!blob) throw new Error(ENCODE_ERR);
      return blob;
    });
    const item = new CItem({ 'image/png': payload as unknown as Blob });
    await navigator.clipboard.write([item]);
    return 'copied';
  } catch (err: unknown) {
    if (err instanceof Error && err.message === ENCODE_ERR) return 'failed';
    const name = err instanceof Error ? err.name : '';
    if (name === 'NotAllowedError' || name === 'SecurityError') return 'denied';
    if (name === 'NotSupportedError' || name === 'TypeError') return 'unsupported';
    return 'failed';
  }
}

/** 一键复制纯文本发群配文（兼容不支持 Clipboard API 的受限 WebView） */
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
  const ta = document.createElement('textarea');
  ta.value = clean;
  ta.setAttribute('readonly', 'true');
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand('copy');
  } catch {
    ok = false;
  } finally {
    document.body.removeChild(ta);
  }
  return ok;
}
