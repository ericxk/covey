/* 专项简报基础状态与动作投影（供 ProjectsPage 简报卡、briefLines.ts 与跨视图一致性校验共用）。
 * 动作状态规则（与 Covey core/project_actions.py state 一致）：
 *   条目下一步在用户手上或有话题在等用户 → 等你；有话题在跑 → 在做；条目都满足 → 做完；
 *   条目没满足、话题都结束了 → 待核对；还没有话题 → 将要做。 */
import type { BriefAction, ChecklistItem, ProjectGap, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { STATES, type ToneKey } from './look.gen';
import { shortWhen, oneLineText } from './format';
import { byId, cut, isMet, ownerWaits, topicNow } from './progressData';
import {
  isBlockedChecklist,
  isDoneChecklist,
  isDroppedAction,
  isDroppedChecklist,
  openQuestionKeys,
  selectLatestIsFinal,
  selectTopicView,
} from './topicSelectors';

/* ---- 动作状态 ---- */
export type ActState = 'owner' | 'doing' | 'check' | 'done' | 'next';
/** 词用状态词表的说法（docs/ui.md：不用“已完成”“完成”）；待核对和将要做是简报自己的词 */
export const ACT_WORD: Record<ActState, string> = { owner: '等你', doing: '在做', check: '待核对', done: '做完', next: '将要做' };
/** 样式类后缀（brief.css 的 .pb-s-*） */
export const ACT_CLS: Record<ActState, string> = { owner: 'wait', doing: 'run', check: 'check', done: 'done', next: 'next' };
export const TONE_CLS: Record<ToneKey, string> = { waiting: 'wait', stopped: 'stop', stuck: 'wait', result: 'done', running: 'run', queued: 'run', done: 'done', cancelled: 'next', idle: 'next' };
/** 话题的状态词，和侧栏、专项列表同一套选择器口径 */
export const toneWordOf = (t: SnapshotTopic): string => selectTopicView(t).word;

/* ---- 一条检查表条目此刻的样子 ---- */
export type ItemKind = 'done' | 'wait' | 'stop' | 'next' | 'gone';
export const ITEM_WORD: Record<ItemKind, string> = { done: '已达成', wait: '等你', stop: '卡住', next: '未完成', gone: '不做了' };
export function itemKind(it: ChecklistItem): ItemKind {
  if (isDroppedChecklist(it)) return 'gone';
  if (isDoneChecklist(it)) return 'done';
  if (ownerWaits(it)) return 'wait';
  return isBlockedChecklist(it) ? 'stop' : 'next';
}

const NAME_CUT = /[：:，,（(；;。]/u;
const NAME_MAX = 16;
function shortCriterion(criterion: string): string {
  const s: string = (criterion || '').replace(/\s+/gu, ' ').trim();
  const at: number = s.search(NAME_CUT);
  const head: string = at > 0 ? s.slice(0, at).trim() : s;
  const chars: string[] = Array.from(head);
  return chars.length > NAME_MAX ? `${chars.slice(0, NAME_MAX - 1).join('')}…` : head;
}
export const itemTitled = (it: Pick<ChecklistItem, 'title'>): boolean => !!(it.title ?? '').trim();
export const itemName = (it: ChecklistItem): string => (itemTitled(it) ? (it.title as string).trim() : shortCriterion(it.criterion));

/* ---- 话题身上读出来的几样（忽略系统垫的占位阶段） ---- */
const PLACEHOLDER: readonly string[] = ['准备处理本轮请求', '检查任务要求与已有状态', '尚无记录'];
const clean = (s: string | undefined): string => (s ?? '').replace(/\s+/gu, ' ').trim();
export const phaseOf = (t: SnapshotTopic): string => {
  const p: string = clean(t.progress?.phase);
  return PLACEHOLDER.includes(p) ? '' : p;
};
export const nextStepOf = (t: SnapshotTopic): string => {
  const n: string = clean(t.progress?.next_step);
  return !n || PLACEHOLDER.includes(n) || n.startsWith('无') ? '' : n;
};
/** 话题此刻在等用户：统一走 topicSelectors（含 open 问题与检查点 requires_user） */
export const waitsOwner = (t: SnapshotTopic, asked: ReadonlySet<string>): boolean =>
  selectTopicView(t, { qKeys: asked }).waiting || !!clean(t.progress?.waiting);
/** 话题在跑（含可能卡住）或排着队，统一走 topicSelectors */
export const isDoing = (t: SnapshotTopic): boolean => {
  const v = selectTopicView(t);
  return v.doing || v.stuck;
};
/** 话题没结束：在跑、排队或在等用户 */
const isLive = (t: SnapshotTopic, asked: ReadonlySet<string>): boolean => isDoing(t) || waitsOwner(t, asked);
/** 第几步：在跑的带那一步的标题，别的只写第几步 */
export function stepLine(t: SnapshotTopic): string {
  const now = topicNow(t);
  if (!now.total) return '';
  const doing: string = isDoing(t) ? clean(t.running?.plan_doing) : '';
  return `第 ${now.done}/${now.total} 步${doing ? `「${cut(doing, 18)}」` : ''}`;
}
const BARE_LEAD = /^(?:结论|总结|小结|结果|摘要|概要|汇报|进展|说明|TL;?DR|Summary|Result|Conclusion)s?(?:\s*[:：]\s*|\s+)(?=\S)/iu;
const LAST_WORD = 120;
/** 最后结论：话题最新一轮是它自己答的、非运行中且非手动停止时那一句（≤LAST_WORD 字） */
export function lastWord(t: SnapshotTopic): string {
  if (!selectLatestIsFinal(t)) return '';
  const s: string = oneLineText(t.latest ?? '', Number.MAX_SAFE_INTEGER).replace(BARE_LEAD, '');
  return s.length > LAST_WORD ? `${s.slice(0, LAST_WORD)}…` : s;
}

/* ---- 一个专项的基础简报结构 ---- */
interface BriefCtx {
  items: Map<string, ChecklistItem>;
  rev: Map<string, string[]>;
  topics: Map<string, SnapshotTopic>;
  asked: ReadonlySet<string>;
  keyOf: (ref: string) => string;
}

export interface ActionView {
  action: BriefAction;
  n: number;
  state: ActState;
  items: ChecklistItem[];
  unmet: ChecklistItem[];
  met: number;
  topics: SnapshotTopic[];
  gaps: ProjectGap[];
  auto: string;
}

export interface OwnerRow {
  kind: 'item' | 'topic';
  n: number;
  item?: ChecklistItem;
  topic?: SnapshotTopic;
  text: string;
}

export interface Brief {
  has: boolean;
  background: string;
  goal: string;
  actions: ActionView[];
  counts: Record<ActState, number>;
  members: SnapshotTopic[];
  liveN: number;
  met: number;
  total: number;
  unmapped: SnapshotTopic[];
  owner: OwnerRow[];
  ctx: BriefCtx;
  deliver: Map<string, string[]>;
  byTopic: Map<string, ActionView[]>;
}

const numOf = (id: string): number => Number(id.slice(1)) || 0;
const uniq = <T>(list: readonly T[]): T[] => [...new Set(list)];

/** 一条的话题引用：topic 是主要的，topics 是参与的（去重） */
export const topicRefs = (it: Pick<ChecklistItem, 'topic' | 'topics'>): string[] => uniq([it.topic, ...(it.topics ?? [])].filter(Boolean));

function briefCtx(list: readonly ChecklistItem[] | undefined, snap: Pick<SnapshotResponse, 'topics' | 'questions'>): BriefCtx {
  const items = new Map<string, ChecklistItem>((list ?? []).map((it: ChecklistItem) => [it.id, it]));
  const rev = new Map<string, string[]>();
  for (const it of items.values()) {
    for (const n of it.needs) if (items.has(n) && n !== it.id) rev.set(n, [...(rev.get(n) ?? []), it.id]);
  }
  for (const [k, v] of rev) rev.set(k, v.sort(byId));
  const topics = new Map<string, SnapshotTopic>();
  const byNumber = new Map<number, string>();
  for (const t of snap.topics) {
    if (t.kind !== 'topic') continue;
    topics.set(t.key, t);
    if (t.number) byNumber.set(t.number, t.key);
  }
  const keyOf = (ref: string): string => {
    if (topics.has(ref)) return ref;
    const m: RegExpExecArray | null = /^[Tt]?(\d{1,6})$/u.exec(ref.trim());
    return (m && byNumber.get(Number(m[1]))) || ref;
  };
  return { items, rev, topics, asked: openQuestionKeys(snap), keyOf };
}

/** 动作的状态（规则见文件头） */
function actionState(its: readonly ChecklistItem[], ses: readonly SnapshotTopic[], asked: ReadonlySet<string>): ActState {
  if (its.some((it: ChecklistItem) => !isMet(it.state) && ownerWaits(it)) || ses.some((t: SnapshotTopic) => waitsOwner(t, asked))) return 'owner';
  if (ses.some(isDoing)) return 'doing';
  if (its.length && its.every((it: ChecklistItem) => isMet(it.state))) return 'done';
  return ses.length ? 'check' : 'next';
}

/** 程序写的一句：哪个话题在动，或最近哪个话题做了什么；哪几条没满足 */
export function autoLine(state: ActState, its: readonly ChecklistItem[], ses: readonly SnapshotTopic[], asked: ReadonlySet<string>, now: number): string {
  const byNew: SnapshotTopic[] = [...ses].sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at);
  const live: SnapshotTopic[] = byNew.filter((t: SnapshotTopic) => isLive(t, asked));
  const parts: string[] = live.map((t: SnapshotTopic) => {
    const now2 = topicNow(t);
    return `T${t.number} ${waitsOwner(t, asked) ? STATES.waiting.word : toneWordOf(t)}${now2.total ? ` 第 ${now2.done}/${now2.total} 步` : ''}`;
  });
  if (!live.length && byNew.length) parts.push(`最近 T${byNew[0].number} ${shortWhen(byNew[0].updated_at, now)} ${toneWordOf(byNew[0])}`);
  const unmet: ChecklistItem[] = its.filter((it: ChecklistItem) => !isMet(it.state));
  if (unmet.length) parts.push(`未完成 ${unmet.map((it: ChecklistItem) => `${it.id}${itemKind(it) === 'wait' ? '（等你）' : itemKind(it) === 'stop' ? '（卡住）' : ''}`).join('、')}`);
  else if (its.length) parts.push(`检查表 ${its.length} 项均已达成`);
  if (state === 'check') parts.push('话题已结束，待负责人核对');
  return parts.join(' · ');
}

export function briefOf(
  p: Pick<SnapshotProject, 'key' | 'goal' | 'checklist' | 'background' | 'actions' | 'gaps'>,
  snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  now: number,
): Brief {
  const ctx: BriefCtx = briefCtx(p.checklist, snap);
  const { items, asked } = ctx;
  const members: SnapshotTopic[] = snap.topics.filter((t: SnapshotTopic) => t.kind === 'topic' && t.project_key === p.key);
  const open: BriefAction[] = (p.actions ?? []).filter((a: BriefAction) => !isDroppedAction(a)).sort((a: BriefAction, b: BriefAction) => numOf(a.id) - numOf(b.id));
  const deliver = new Map<string, string[]>();
  for (const it of items.values()) {
    for (const r of topicRefs(it)) {
      const k: string = ctx.keyOf(r);
      deliver.set(k, uniq([...(deliver.get(k) ?? []), it.id]).sort(byId));
    }
  }
  const byTopic = new Map<string, ActionView[]>();
  const actions: ActionView[] = open.map((a: BriefAction): ActionView => {
    const its: ChecklistItem[] = a.items.map((c: string) => items.get(c)).filter((it): it is ChecklistItem => !!it);
    const keys: string[] = uniq(a.topics.map(ctx.keyOf));
    const ses: SnapshotTopic[] = keys
      .map((k: string) => ctx.topics.get(k))
      .filter((t): t is SnapshotTopic => !!t)
      .sort((x: SnapshotTopic, y: SnapshotTopic) => Number(!isLive(x, asked)) - Number(!isLive(y, asked)) || y.updated_at - x.updated_at);
    const state: ActState = actionState(its, ses, asked);
    const unmet: ChecklistItem[] = its.filter((it: ChecklistItem) => !isMet(it.state));
    const gaps: ProjectGap[] = (p.gaps ?? []).filter((g: ProjectGap) => keys.includes(ctx.keyOf(g.thread)));
    const v: ActionView = { action: a, n: numOf(a.id), state, items: its, unmet, met: its.length - unmet.length, topics: ses, gaps, auto: autoLine(state, its, ses, asked, now) };
    for (const k of keys) byTopic.set(k, [...(byTopic.get(k) ?? []), v]);
    return v;
  });
  const counts: Record<ActState, number> = { owner: 0, doing: 0, check: 0, done: 0, next: 0 };
  for (const v of actions) counts[v.state] += 1;
  const list: ChecklistItem[] = [...items.values()];
  const met: number = list.filter((it: ChecklistItem) => isMet(it.state)).length;
  const laneOf = (c: string): number => actions.find((v: ActionView) => v.action.items.includes(c))?.n ?? 0;
  const owner: OwnerRow[] = [
    ...list.filter((it: ChecklistItem) => !isMet(it.state) && ownerWaits(it)).map((it: ChecklistItem): OwnerRow => ({ kind: 'item', n: laneOf(it.id), item: it, text: it.gap })),
    ...members.filter((t: SnapshotTopic) => waitsOwner(t, asked)).map((t: SnapshotTopic): OwnerRow => ({ kind: 'topic', n: byTopic.get(t.key)?.[0]?.n ?? 0, topic: t, text: clean(t.progress?.waiting) })),
  ];
  return {
    has: !!p.background || actions.length > 0,
    background: p.background ?? '',
    goal: p.goal,
    actions,
    counts,
    members,
    liveN: members.filter(isDoing).length,
    met,
    total: list.length,
    unmapped: members.filter((t: SnapshotTopic) => !deliver.has(t.key)),
    owner,
    ctx,
    deliver,
    byTopic,
  };
}
