/**
 * 电脑话题页头里会被收进「⋯」的次要操作：宽度分档只写在 desktop-v3.css 的容器查询里一处，
 * 「⋯」打开时用 foldedIn 读页头上带 data-fold 的元素此刻画没画出来，两边不会对不上。
 */

/** 按先收起的在前：在飞书打开、在专项里看、置顶、上下文用量、进度与产物 */
export const HEAD_FOLDS = ['chat', 'proj', 'pin', 'sess', 'drawer'] as const;
export type HeadFold = (typeof HEAD_FOLDS)[number];

const isFold = (v: string | undefined): v is HeadFold => (HEAD_FOLDS as readonly string[]).includes(v ?? '');

/** 页头里此刻没画出来（被容器查询收起）的次要操作 */
export function foldedIn(box: ParentNode | null | undefined): ReadonlySet<HeadFold> {
  const out = new Set<HeadFold>();
  if (!box) return out;
  for (const el of Array.from(box.querySelectorAll<HTMLElement>('[data-fold]'))) {
    const key: string | undefined = el.dataset.fold;
    if (isFold(key) && el.getClientRects().length === 0) out.add(key);
  }
  return out;
}
