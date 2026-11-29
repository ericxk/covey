/** 取一张图的结果（TurnImages.tsx）。只有真过期才是 gone：Covey 推来 gone（消息之后 90 天），或网页回 410。
 *  网页上没有（404）是 missing，网络、文件存储这会儿取不到（503 等）是 failed：两种都写“没加载出来”、稍后自己再取，
 *  不再说成“已过期，网页上只留 90 天”（2026-11-30 主人反馈：刚发的图显示已过期，实际是文件存储取图超时）。单测 web/scripts/image-zoom.test.mjs */
export type Got = { url: string } | 'gone' | 'missing' | 'failed';

/** 没取到时过多久自己再取（毫秒），取完这几次还不行就等主人点“再试一次” */
export const RETRY_MS: readonly number[] = [2000, 6000, 20000];

/** 取图失败的 HTTP 状态 → 结果：410 过期，404 网页上没有，其余（网络断、503、5xx）这会儿取不到 */
export function gotOf(status: number | undefined): Got {
  if (status === 410) return 'gone';
  if (status === 404) return 'missing';
  return 'failed';
}

/** 没加载出来（missing、failed）：显示“没加载出来”，能再试 */
export const notLoaded = (g: Got | null): boolean => g === 'missing' || g === 'failed';

/** 这个结果要不要记住（整页共用一份）：取到的和真过期的记住；没有、取不到的不记，下次再取 */
export const keep = (g: Got): boolean => typeof g === 'object' || g === 'gone';
