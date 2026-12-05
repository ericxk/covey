/* 专项页的一页简报：按持球方分块——在你手上 / 在负责人手上 / 在跑 / 进展，块里卡得越久越靠前。
 * 只从简报的数据（briefData.ts briefOf）和快照现算，不碰页面；页面在 ProjectBriefOne.tsx，单测在 scripts/brief-one.test.mjs。 */
import type { ChecklistItem, QuestionView, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { isDoing, itemName, type ActionView, type Brief, type OwnerRow } from './briefData';
import { ownerSince, ownerTopic } from './progressData';
import { openQuestionKeys, openQuestionMap, selectProjectStatus, selectTopicView } from './topicSelectors';
import type { Lane, ReportModel } from './reportData';

/** 在你手上的一件：要你做什么、从什么时候等起、按钮去哪 */
export interface YouRow {
  key: string;
  kind: 'item' | 'topic' | 'lead' | 'stopped';
  /** 动词开头的一句：要你做什么 */
  what: string;
  /** 灰字：在哪个动作、哪个话题 */
  where: string;
  since: number;
  /** 去那个话题说（条目只挂一个话题时）；没有就和负责人说 */
  topic?: SnapshotTopic;
  item?: ChecklistItem;
}
/** 在负责人手上的一件：负责人该闭环没闭环 */
export interface LeadRow {
  key: string;
  what: string;
  where: string;
  since: number;
}
/** 在跑的一个话题 */
export interface RunRow {
  topic: SnapshotTopic;
  /** 比自己平均慢很多（这一步已做的时间超过平均每步的 3 倍）：标黄、排前 */
  slow: boolean;
}
type Hold = 'you' | 'lead' | 'run' | 'idle' | 'done';
export interface OneBrief {
  you: YouRow[];
  lead: LeadRow[];
  run: RunRow[];
  /** 没做完的动作（等你、在做、待核对、将要做），做完的另放 */
  open: ActionView[];
  done: ActionView[];
  /** 头部那颗小标：球现在主要在谁手上 */
  hold: Hold;
  holdWords: string;
}

const lastOf = (ts: readonly SnapshotTopic[]): number => ts.reduce((m: number, t: SnapshotTopic) => Math.max(m, t.updated_at || 0), 0);

/** 一个话题是不是比自己平均慢很多：这一步已做的时间是此前平均每步的 3 倍以上，且超过 10 分钟 */
function slowTopic(t: SnapshotTopic): boolean {
  const s = t.progress?.slow_step;
  return !!s && !!s.usual && s.seconds >= 600 && s.seconds >= 3 * s.usual;
}

export function oneBrief(b: Brief, p: Pick<SnapshotProject, 'key' | 'status' | 'lead_topic_key'>, snap: Pick<SnapshotResponse, 'topics' | 'questions'>,
  now: number = Date.now() / 1000): OneBrief {
  const qBy: Map<string, QuestionView> = openQuestionMap(snap);
  const qKeys: Set<string> = openQuestionKeys(snap);
  const actName = (n: number): string => b.actions.find((v: ActionView) => v.n === n)?.action.title ?? '';
  const you: YouRow[] = [];
  for (const r of b.owner as OwnerRow[]) {
    if (r.kind === 'item' && r.item) {
      const it: ChecklistItem = r.item;
      you.push({ key: `i:${it.id}`, kind: 'item', what: r.text || itemName(it), where: r.n ? `动作「${actName(r.n)}」` : itemName(it),
        since: ownerSince(it), topic: ownerTopic(it, snap.topics), item: it });
    } else if (r.topic) {
      const q: QuestionView | undefined = qBy.get(r.topic.key);
      you.push({ key: `t:${r.topic.key}`, kind: 'topic', what: q?.questions[0]?.question ? `要你定：${q.questions[0].question}` : r.text || '有事等你定',
        where: r.n ? `动作「${actName(r.n)}」· T${r.topic.number}` : `T${r.topic.number}`, since: q?.asked_at ?? r.topic.updated_at, topic: r.topic });
    }
  }
  // 负责人自己在问你（问题卡）
  const lq: QuestionView | undefined = p.lead_topic_key ? qBy.get(p.lead_topic_key) : undefined;
  if (lq?.questions[0]) you.push({ key: `l:${lq.token}`, kind: 'lead', what: `要你定：${lq.questions[0].question}`, where: '负责人在问', since: lq.asked_at ?? 0 });
  // 停住了的话题：要你决定接着做还是放下。和看板、侧栏、要你处理一个口径（topicText.ts isStopped）：开着看板时只认看板上还挂着的
  // （board 是 stopped；看过 12 小时、点了「不管了」、负责人会被叫醒接手的成员都不算），没开看板时取三天内的。
  // 不能看话题自己的状态：一轮失败、中断过的话题状态一直是停住，几天前的会全被算成在你手上（用户 11-29 看到一个专项「等你 20」）。
  // 已经在等你（有题、在等你）的话题上面按等你收过了，不重复。
  const listed = new Set<string>(you.map((r: YouRow) => r.topic?.key ?? ''));
  for (const t of b.members) {
    if (!listed.has(t.key) && selectTopicView(t, { qKeys, now }).stopped) {
      you.push({ key: `s:${t.key}`, kind: 'stopped', what: '已停住，待决定继续或结束', where: `T${t.number} ${t.title}`, since: t.updated_at, topic: t });
    }
  }
  you.sort((x: YouRow, y: YouRow) => (x.since || Infinity) - (y.since || Infinity));

  const run: RunRow[] = b.members.filter(isDoing).map((t: SnapshotTopic) => ({ topic: t, slow: slowTopic(t) }))
    .sort((x: RunRow, y: RunRow) => Number(y.slow) - Number(x.slow) || (y.topic.number ?? 0) - (x.topic.number ?? 0));

  const lead: LeadRow[] = b.actions.filter((v: ActionView) => v.state === 'check').map((v: ActionView) => ({
    key: `c:${v.action.id}`, what: `「${v.action.title}」话题已结束，待负责人核对`, where: v.topics.length ? `最后是 T${v.topics[0].number}` : '',
    since: lastOf(v.topics) || v.action.at,
  }));
  const openActs: ActionView[] = b.actions.filter((v: ActionView) => v.state !== 'done');
  if (!you.length && !run.length && !lead.length && openActs.length && selectProjectStatus(p).canStop) {
    lead.push({ key: 'stall', what: '没有在做的话题，也未收尾', where: `还有 ${openActs.length} 个动作未做完`, since: lastOf(b.members) });
  }
  lead.sort((x: LeadRow, y: LeadRow) => x.since - y.since);

  const order: Record<string, number> = { owner: 0, check: 1, doing: 2, next: 3 };
  const open: ActionView[] = [...openActs].sort((x: ActionView, y: ActionView) => (order[x.state] ?? 9) - (order[y.state] ?? 9) || x.n - y.n);
  const done: ActionView[] = b.actions.filter((v: ActionView) => v.state === 'done');
  // 一个动作都还没有（刚建、没有成员的专项）不是“已做完”（T1253）
  const empty: boolean = !b.actions.length;
  const hold: Hold = you.length ? 'you' : lead.length ? 'lead' : run.length ? 'run' : open.length || empty ? 'idle' : 'done';
  const holdWords: string = hold === 'you' ? `等你 ${you.length}` : hold === 'lead' ? `待核对 ${lead.length}` : hold === 'run' ? `${run.length} 在做` : hold === 'idle' ? (empty ? '还没开始' : '空闲') : '已做完';
  return { you, lead, run, open, done, hold, holdWords };
}

/** “2 小时 59 分”“3 天 2 小时”：等了多久，到分钟 */
export function waited(sec: number): string {
  const s: number = Math.max(0, Math.round(sec));
  const d: number = Math.floor(s / 86400);
  const h: number = Math.floor((s % 86400) / 3600);
  const m: number = Math.floor((s % 3600) / 60);
  if (d) return h ? `${d} 天 ${h} 小时` : `${d} 天`;
  if (h) return m ? `${h} 小时 ${m} 分` : `${h} 小时`;
  return m ? `${m} 分` : '刚刚';
}

/** 自动那行里的条目编号（c3、c7）换成条目名：页面上不露编号 */
export const named = (text: string, items: readonly ChecklistItem[]): string =>
  text.replace(/\bc(\d+)\b/gu, (m: string) => {
    const it = items.find((x) => x.id === m);
    return it ? `「${itemName(it)}」` : m;
  });

/** 复盘条的数：找你几次（负责人代答几次）、返工几次、等你最久的三次 */
export interface Retro {
  asked: number;
  byLead: number;
  rework: number;
  longest: { sec: number; who: string }[];
}
export function retroOf(model: ReportModel | null): Retro | null {
  if (!model) return null;
  const waits: { sec: number; who: string }[] = model.lanes
    .flatMap((l: Lane) => l.waits.map((w) => ({ sec: w.e - w.s, who: l.lead ? '负责人' : `T${l.label.replace(/^T/u, '')}` })))
    .sort((x, y) => y.sec - x.sec)
    .slice(0, 3);
  return { asked: model.questions.length, byLead: model.leadAnswered, rework: model.reworks.length, longest: waits };
}

/** 负责人小面板“最近一句”的纯文本预览：去掉 Markdown 记号（**加粗**、`代码`、链接、标题、引用和列表开头），截断后落单的星号也去掉。
 *  不动连字符和下划线：路径、提交号、服务名（llm-queue-gateway）照原样 */
export function plainPreview(text: string): string {
  return (text || '')
    .replace(/```[\s\S]*?```/gu, ' ')
    .replace(/!\[([^\]]*)\]\([^)]*\)/gu, '$1')
    .replace(/\[([^\]]+)\]\([^)]*\)/gu, '$1')
    .replace(/\*\*(?=\S)([\s\S]+?)(?<=\S)\*\*/gu, '$1')
    .replace(/`([^`\n]+)`/gu, '$1')
    .replace(/^[ \t]{0,3}(?:#{1,6}[ \t]+|>[ \t]?|[-*+][ \t]+|\d+[.)][ \t]+)/gmu, '')
    .replace(/[*`]+/gu, '')
    .replace(/\s+/gu, ' ')
    .trim();
}
