/** 侧栏置顶「管家」节点的多话题治理纯函数：控制首屏展示上限（避免海量散话题顶穿下方活跃专项），
 *  保底展示当前打开的话题（不占默认名额），并支持有界就地展开与跳转全量虚拟列表页。 */
import type { SnapshotTopic } from '@shared/api.interface';
import { byNumberDesc } from './lib';

/** 管家节点默认展示的最多条数，保证下方活跃专项首屏可见 */
export const BUTLER_DEFAULT = 6;
/** 即使待处理/在做的散话题超过默认条数，首屏硬上限也不超过该值，余量显式提示 */
export const BUTLER_HOT_CAP = 8;
/** 每次点「展开更多」增加的条数 */
export const BUTLER_STEP = 10;
/** 侧栏内就地展开硬上限；超过后引导进入已虚拟化的 /topics?scope=butler */
export const BUTLER_MAX_INLINE = 20;

export interface ButlerTopicsSelection {
  shown: SnapshotTopic[];
  hiddenTotal: number;
  hiddenHot: number;
  canExpandMore: boolean;
  nextExpand: number;
  isExpanded: boolean;
}

/** 管家名下要紧话题排序：等你 > 停住了 > 在做，同档按 T 号倒序 */
export function sortLooseHot(
  topics: readonly SnapshotTopic[],
  waitingKeys: ReadonlySet<string>,
  stoppedKeys: ReadonlySet<string>,
): SnapshotTopic[] {
  const rank = (t: SnapshotTopic): number => (waitingKeys.has(t.key) ? 0 : stoppedKeys.has(t.key) ? 1 : 2);
  return [...topics].sort((a: SnapshotTopic, b: SnapshotTopic) => rank(a) - rank(b) || byNumberDesc(a, b));
}

/** 从已排好序的管家编号话题里挑出侧栏应画的片段与展开信息 */
export function selectButlerTopics(opts: {
  numbered: readonly SnapshotTopic[];
  hotKeys: ReadonlySet<string>;
  activeKey: string;
  expanded: number;
}): ButlerTopicsSelection {
  const { numbered, hotKeys, activeKey, expanded } = opts;
  const total: number = numbered.length;
  const hotTotal: number = numbered.reduce((n: number, t: SnapshotTopic) => n + (hotKeys.has(t.key) ? 1 : 0), 0);
  const baseLimit: number = Math.min(BUTLER_HOT_CAP, Math.max(BUTLER_DEFAULT, hotTotal));
  const limit: number = Math.min(
    total,
    expanded > 0 ? Math.min(BUTLER_MAX_INLINE, Math.max(baseLimit, expanded)) : baseLimit,
  );
  const shown: SnapshotTopic[] = numbered.slice(0, limit);
  if (activeKey && !shown.some((t: SnapshotTopic) => t.key === activeKey)) {
    const active: SnapshotTopic | undefined = numbered.find((t: SnapshotTopic) => t.key === activeKey);
    if (active) shown.push(active);
  }
  const shownKeys = new Set<string>(shown.map((t: SnapshotTopic) => t.key));
  const hiddenTotal: number = Math.max(0, total - shown.length);
  const hiddenHot: number = numbered.reduce(
    (n: number, t: SnapshotTopic) => n + (hotKeys.has(t.key) && !shownKeys.has(t.key) ? 1 : 0),
    0,
  );
  const canExpandMore: boolean = hiddenTotal > 0 && limit < BUTLER_MAX_INLINE;
  const nextExpand: number = Math.min(BUTLER_MAX_INLINE, limit + BUTLER_STEP);
  return {
    shown,
    hiddenTotal,
    hiddenHot,
    canExpandMore,
    nextExpand,
    isExpanded: expanded > 0 && limit > baseLimit,
  };
}
