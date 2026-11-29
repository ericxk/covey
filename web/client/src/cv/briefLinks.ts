/* 简报里“话题和话题之间的联系”（T971，主人 11-29 选的：行内标因果 + 点话题看上下游 + 可切换的竖向脉络）。
 * 只从简报的数据（briefData.ts briefOf：检查表条目的 needs、反查的 rev、话题交付哪些条目 deliver、话题挂在哪些动作 byTopic）现算，
 * 不碰页面。页面上一律写条目名、动作名和 T 号，不露 c6、a1 这类编号。单测在 scripts/brief-one.test.mjs。 */
import type { ChecklistItem, SnapshotTopic } from '@shared/api.interface';
import { ACT_WORD, ITEM_WORD, edgeOn, itemKind, itemName, topicRefs, type ActState, type ActionView, type Brief, type GEdge, type ItemKind, type Trace } from './briefData';
import { byId, cut, isMet } from './progressData';

const uniq = <T>(list: readonly T[]): T[] => [...new Set(list)];

/** 一个条目的直接前置（检查表里有的、不是它自己） */
export const needsOf = (b: Brief, id: string): string[] => (b.ctx.items.get(id)?.needs ?? []).filter((n: string) => b.ctx.items.has(n) && n !== id);
/** 一个条目直接解锁的（谁的前置里有它） */
export const unlocksOf = (b: Brief, id: string): string[] => b.ctx.rev.get(id) ?? [];
const met = (b: Brief, id: string): boolean => isMet(b.ctx.items.get(id)?.state);
/** 「条目名」：界面上提到条目都用它，太长截断 */
export const quoteItem = (b: Brief, id: string, n = 14): string => {
  const it: ChecklistItem | undefined = b.ctx.items.get(id);
  return `「${cut(it ? itemName(it) : '另一项', n)}」`;
};

/** 从 start 一路走 next 能到的，不含 skip（成环不死循环） */
function closure(start: readonly string[], next: (c: string) => readonly string[], skip: ReadonlySet<string>): Set<string> {
  const seen = new Set<string>();
  const todo: string[] = [...start];
  while (todo.length) {
    const c = todo.pop() as string;
    for (const x of next(c)) {
      if (!seen.has(x) && !skip.has(x)) {
        seen.add(x);
        todo.push(x);
      }
    }
  }
  return seen;
}

/* ---- 行内的一句灰字：前置齐没齐、挡住后面几项 ---- */
/** 一组条目（一行对应的：一个条目、一个话题交付的、一个动作里的）和组外的先后关系，一句人话；没有先后关系的返回空串。
 *  doing：这一行已经在做了（在跑的话题），前置没齐时不说“完成后可开始”，说“前置还没满足”。
 *  这组都满足了不再说（做完的不用提醒解锁了谁）。 */
export function hintOf(b: Brief, ids: readonly string[], doing = false): string {
  const self = new Set<string>(ids.filter((id: string) => b.ctx.items.has(id)));
  if (!self.size || [...self].every((id: string) => met(b, id))) return '';
  const ups: string[] = uniq([...self].flatMap((id: string) => needsOf(b, id))).filter((x: string) => !self.has(x)).sort(byId);
  const downs: string[] = uniq([...self].flatMap((id: string) => unlocksOf(b, id))).filter((x: string) => !self.has(x)).sort(byId);
  const parts: string[] = [];
  if (ups.length) {
    const wait: string[] = ups.filter((x: string) => !met(b, x));
    const more: string = wait.length > 1 ? ` 等 ${wait.length} 项` : '';
    parts.push(!wait.length ? '前置已齐' : doing ? `前置${quoteItem(b, wait[0])}${more}还没满足` : `在等${quoteItem(b, wait[0])}${more}完成后可开始`);
  }
  const blocked: string[] = downs.filter((x: string) => !met(b, x));
  if (blocked.length) parts.push(blocked.length === 1 ? `做完将解锁${quoteItem(b, blocked[0])}` : `挡住后面 ${blocked.length} 项`);
  return parts.join(' · ');
}
/** 一个话题那一行的灰字：它交付的条目和别的条目的先后关系 */
export const topicHint = (b: Brief, key: string, doing = false): string => hintOf(b, b.deliver.get(key) ?? [], doing);
/** 一个动作那一行的灰字：动作里的条目和动作外的先后关系 */
export const actionHint = (b: Brief, v: ActionView): string => hintOf(b, v.action.items);

/* ---- 上下游抽屉：上游前置 → 当前交付 → 下游解锁 ---- */
export type Focus = { topic: string } | { item: string };
export interface FlowItem {
  id: string;
  name: string;
  kind: ItemKind;
  /** 满足、没满足、等你、卡住、不做了 */
  word: string;
  /** 交付、参与它的话题（网页上找得到的） */
  topics: SnapshotTopic[];
  /** 还没满足时的缺口（负责人写的） */
  gap: string;
}
export interface Flow {
  /** 看的是哪个话题；看条目时空 */
  topic?: SnapshotTopic;
  /** 看的是哪个条目；看话题时空 */
  item?: FlowItem;
  /** 当前交付：话题交付的条目，或者条目自己 */
  self: FlowItem[];
  up: FlowItem[];
  /** 再往前还有几项（前置的前置） */
  upMore: number;
  down: FlowItem[];
  /** 再往后还有几项 */
  downMore: number;
  /** 挂在哪些动作上：动作名和状态词 */
  acts: { title: string; word: string; state: ActState }[];
}

export function flowItem(b: Brief, id: string): FlowItem {
  const it = b.ctx.items.get(id) as ChecklistItem;
  const kind: ItemKind = itemKind(it);
  const topics: SnapshotTopic[] = uniq(topicRefs(it).map(b.ctx.keyOf)).map((k: string) => b.ctx.topics.get(k)).filter((t): t is SnapshotTopic => !!t);
  return { id, name: itemName(it), kind, word: ITEM_WORD[kind], topics, gap: isMet(it.state) ? '' : (it.gap ?? '').trim() };
}

export function flowOf(b: Brief, focus: Focus): Flow {
  const isTopic: boolean = 'topic' in focus;
  const selfIds: string[] = isTopic ? (b.deliver.get((focus as { topic: string }).topic) ?? []).filter((c: string) => b.ctx.items.has(c))
    : b.ctx.items.has((focus as { item: string }).item) ? [(focus as { item: string }).item] : [];
  const self = new Set<string>(selfIds);
  const up: string[] = uniq(selfIds.flatMap((c: string) => needsOf(b, c))).filter((x: string) => !self.has(x)).sort(byId);
  const down: string[] = uniq(selfIds.flatMap((c: string) => unlocksOf(b, c))).filter((x: string) => !self.has(x)).sort(byId);
  const upAll: Set<string> = closure(selfIds, (c: string) => needsOf(b, c), self);
  const downAll: Set<string> = closure(selfIds, (c: string) => unlocksOf(b, c), self);
  const actViews: ActionView[] = isTopic
    ? uniq([...(b.byTopic.get((focus as { topic: string }).topic) ?? []), ...b.actions.filter((v: ActionView) => v.action.items.some((c: string) => self.has(c)))])
    : b.actions.filter((v: ActionView) => v.action.items.some((c: string) => self.has(c)));
  return {
    topic: isTopic ? b.ctx.topics.get((focus as { topic: string }).topic) : undefined,
    item: !isTopic && selfIds.length ? flowItem(b, selfIds[0]) : undefined,
    self: selfIds.sort(byId).map((c: string) => flowItem(b, c)),
    up: up.map((c: string) => flowItem(b, c)),
    upMore: Math.max(0, upAll.size - up.length),
    down: down.map((c: string) => flowItem(b, c)),
    downMore: Math.max(0, downAll.size - down.length),
    acts: actViews.sort((x: ActionView, y: ActionView) => x.n - y.n).map((v: ActionView) => ({ title: v.action.title, word: ACT_WORD[v.state], state: v.state })),
  };
}

/* ---- 竖向脉络：有先后关系的条目按深度从上往下一层一层排，没有先后关系的按动作归组放在下面 ---- */
export interface FlowLayer {
  /** 第几层（0 是最上面：没有前置的） */
  depth: number;
  ids: string[];
}
export interface FlowGroup {
  /** 动作名；没挂动作的是“没挂动作” */
  title: string;
  ids: string[];
}
export interface FlowMap {
  layers: FlowLayer[];
  edges: GEdge[];
  /** 没有先后关系的条目，按动作归组 */
  loose: FlowGroup[];
  /** 有没有先后关系：一条都没有时只按动作分组列，并说一句 */
  linked: boolean;
}

export function flowMap(b: Brief): FlowMap {
  const ids: string[] = [...b.ctx.items.keys()];
  const edges: GEdge[] = [];
  for (const c of ids) for (const n of needsOf(b, c)) edges.push({ from: n, to: c });
  const linked = new Set<string>(edges.flatMap((e: GEdge) => [e.from, e.to]));
  // 深度：最长的前置链。正在算的又被走到就是成环，当 0，不再往下走（同 briefData.ts graphOf）
  const depth = new Map<string, number>();
  const visiting = new Set<string>();
  const dep = (c: string): number => {
    const known: number | undefined = depth.get(c);
    if (known !== undefined) return known;
    if (visiting.has(c)) return 0;
    visiting.add(c);
    const d: number = Math.max(0, ...needsOf(b, c).map((n: string) => dep(n) + 1));
    visiting.delete(c);
    depth.set(c, d);
    return d;
  };
  // 同一层里按所在动作的先后、再按条目先后排；动作外的排后面
  const actOf = (c: string): number => b.actions.find((v: ActionView) => v.action.items.includes(c))?.n ?? Number.MAX_SAFE_INTEGER;
  const order = (x: string, y: string): number => actOf(x) - actOf(y) || byId(x, y);
  const byDepth = new Map<number, string[]>();
  for (const c of ids.filter((x: string) => linked.has(x))) {
    const d: number = dep(c);
    byDepth.set(d, [...(byDepth.get(d) ?? []), c]);
  }
  const layers: FlowLayer[] = [...byDepth.entries()].sort(([x], [y]) => x - y).map(([d, cs]) => ({ depth: d, ids: cs.sort(order) }));
  const rest: string[] = ids.filter((x: string) => !linked.has(x));
  const loose: FlowGroup[] = [];
  for (const v of b.actions) {
    const cs: string[] = rest.filter((c: string) => v.action.items.includes(c) && !loose.some((g: FlowGroup) => g.ids.includes(c))).sort(byId);
    if (cs.length) loose.push({ title: v.action.title, ids: cs });
  }
  const left: string[] = rest.filter((c: string) => !loose.some((g: FlowGroup) => g.ids.includes(c))).sort(byId);
  if (left.length) loose.push({ title: '没挂动作', ids: left });
  return { layers, edges, loose, linked: edges.length > 0 };
}

/** 选中（悬停或点选）一个条目时要亮的整条主线：它自己、一路往前的前置、一路往后被它解锁的 */
export function chainOf(b: Brief, id: string): Trace {
  const self = new Set<string>([id]);
  return {
    self,
    up: closure([id], (c: string) => needsOf(b, c), self),
    down: closure([id], (c: string) => unlocksOf(b, c), self),
    acts: [],
  };
}
/** 主线上的条目（亮着的） */
export const onChain = (t: Trace, id: string): boolean => t.self.has(id) || t.up.has(id) || t.down.has(id);
/** 主线上的连线（亮着的）：同任务图 edgeOn */
export const edgeOnChain = (t: Trace, e: GEdge): boolean => edgeOn(t, e);
