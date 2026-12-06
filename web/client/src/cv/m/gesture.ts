/** 手机原语里的几处判断（纯函数，单测见 web/scripts/m-primitives.test.mjs）：底部弹层往下拖多少算关、横滑框两头要不要渐隐。 */

/** 往下拖过这么远就关（px） */
export const SHEET_CLOSE_DY = 96;
/** 拖得快（每毫秒超过这么多 px）、又拖过 SHEET_FLICK_DY 时也关：轻轻往下一甩 */
export const SHEET_FLICK_V = 0.5;
export const SHEET_FLICK_DY = 24;

/** 底部弹层松手时关不关：dy 是往下拖了多少（往上拖是负的，不关），ms 是按下到松手多久 */
export function sheetDragClose(dy: number, ms: number): boolean {
  if (dy <= 0) return false;
  if (dy >= SHEET_CLOSE_DY) return true;
  return dy >= SHEET_FLICK_DY && ms > 0 && dy / ms >= SHEET_FLICK_V;
}

/** 横滑框两头还有没有藏着的内容：有就在那一头画渐隐，提示还能滑（差 1px 以内算到头，分数像素和缩放会差一点） */
export function hscrollFade(scrollLeft: number, clientWidth: number, scrollWidth: number): { start: boolean; end: boolean } {
  if (scrollWidth <= clientWidth + 1) return { start: false, end: false };
  return { start: scrollLeft > 1, end: scrollLeft + clientWidth < scrollWidth - 1 };
}
