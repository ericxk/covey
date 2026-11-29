/* 周期任务页（数据约定 v48）的纯函数：时刻怎么写、表单的草稿和校验、每一条和每一次结果写什么。规则的中文写法和下一次时刻
 * 在 shared/schedules.ts（和 Covey 一样算），这里只管页面上的字。单测在 scripts/schedules.test.mjs。 */
import type { ScheduleEvery, ScheduleItem, ScheduleLimits, ScheduleRule, ScheduleRun, SchedulesData, SchedulesResponse, ScheduleTarget, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { DAY_NAMES, SCHEDULE_LIMITS, ZONE_SECONDS, dayStart, nextAfter, ruleOf, ruleText, weekdayOf } from '@shared/schedules';
import { canDo } from './v34';

export { nextAfter, ruleOf, ruleText };

/** 表单里的四种规则和它们的叫法（下拉的先后） */
export const EVERY_WORDS: { value: ScheduleEvery; label: string }[] = [
  { value: 'workday', label: '工作日' },
  { value: 'day', label: '每天' },
  { value: 'week', label: '每周几' },
  { value: 'hours', label: '每隔几小时' },
];

/** 要做的事下面那一行：到点那一轮看不到现在的对话 */
export const PROMPT_HINT = '到点时看不到现在的对话，把背景写进去：为什么做、看哪里、做完怎么交给你。';

const two = (n: number): string => String(n).padStart(2, '0');
const chars = (s: string): number => Array.from(s).length;

/** 一个时刻怎么写（UTC+8）：今天 09:00、明天 09:00、昨天 09:00，其余 11-30 周一 09:00 */
export function whenWords(at: number, now: number): string {
  const local: Date = new Date((at + ZONE_SECONDS) * 1000);
  const clock = `${two(local.getUTCHours())}:${two(local.getUTCMinutes())}`;
  const days: number = Math.round((dayStart(at) - dayStart(now)) / 86400);
  if (days === 0) return `今天 ${clock}`;
  if (days === 1) return `明天 ${clock}`;
  if (days === -1) return `昨天 ${clock}`;
  return `${two(local.getUTCMonth() + 1)}-${two(local.getUTCDate())} 周${DAY_NAMES[weekdayOf(at) - 1]} ${clock}`;
}

/** 规则下面的实时预览：工作日 09:00 · 下一次 11-30 周一 09:00；规则不对是那句说哪里不对的话（bad 为真） */
export function previewLine(rule: ScheduleRule | string, now: number): { text: string; bad: boolean } {
  if (typeof rule === 'string') return { text: rule, bad: true };
  const next: number | null = nextAfter(rule, now);
  return { text: next === null ? ruleText(rule) : `${ruleText(rule)} · 下一次 ${whenWords(next, now)}`, bad: false };
}

/** 表单的草稿：规则拆成几个控件各自的值，换种类时别的种类填过的不丢 */
export interface Draft {
  target: string;
  title: string;
  prompt: string;
  every: ScheduleEvery;
  at: string;
  days: number[];
  hours: number;
  enabled: boolean;
}

/** 新建从这里起：交给能选的第一个（管家在时是管家；快照还没到是空串，表单用下拉的第一个补上，见 withTarget）、工作日 09:00；
 *  改一条从它现在的样子起 */
export function draftOf(item: ScheduleItem | null, targets: readonly ScheduleTarget[]): Draft {
  if (!item) {
    return { target: targets[0]?.key ?? '', title: '', prompt: '', every: 'workday', at: '09:00', days: [1], hours: 2, enabled: true };
  }
  const r: ScheduleRule | null = item.rule;
  return {
    target: item.target.key,
    title: item.title,
    prompt: item.prompt,
    every: r?.every ?? 'workday',
    at: r?.at ?? '09:00',
    days: r?.every === 'week' && r.days.length ? r.days : [1],
    hours: r?.every === 'hours' && r.hours ? r.hours : 2,
    enabled: item.enabled,
  };
}

/** 草稿还没选交给谁（新建时快照还没到）就用下拉现在显示的第一个 */
export const withTarget = (d: Draft, options: readonly { value: string }[]): Draft => (d.target ? d : { ...d, target: options[0]?.value ?? '' });

/** 草稿的规则（照 Covey 的认法）：认不了是一句说哪里不对的话 */
export const draftRule = (d: Draft, hoursMax: number = SCHEDULE_LIMITS.hours_max): ScheduleRule | string =>
  ruleOf({ every: d.every, at: d.at, ...(d.every === 'week' ? { days: d.days } : {}), ...(d.every === 'hours' ? { hours: d.hours } : {}) }, hoursMax);

/** 草稿还差什么（按表单从上到下），都齐了是空串 */
export function draftProblem(d: Draft, lim: ScheduleLimits = SCHEDULE_LIMITS): string {
  if (!d.target) return '选交给谁';
  const title: string = d.title.trim();
  if (!title) return '写一个标题';
  if (chars(title) > lim.title) return `标题最多 ${lim.title} 字`;
  const rule: ScheduleRule | string = draftRule(d, lim.hours_max);
  if (typeof rule === 'string') return rule;
  const prompt: string = d.prompt.trim();
  if (!prompt) return '写要做的事';
  if (chars(prompt) > lim.prompt) return `要做的事最多 ${lim.prompt} 字`;
  return '';
}

/** 发件 schedule_save 的 payload：新建带全部，改一条带 id 和表单上的几项（不带 enabled：开关单独点） */
export function savePayload(d: Draft, id?: string): Record<string, unknown> {
  const rule: ScheduleRule | string = draftRule(d);
  return {
    ...(id ? { id } : {}),
    title: d.title.trim(),
    prompt: d.prompt.trim(),
    target: d.target,
    rule: typeof rule === 'string' ? null : rule,
  };
}

/** 一条的第二行：开着写规则和下一次；停着写“已停用”，Covey 自己停的写原因 */
export function itemLine(item: ScheduleItem, now: number): string {
  if (!item.enabled) return item.paused_why ? `已停用 · ${item.paused_why}` : `已停用 · ${item.rule_text}`;
  return item.next_at ? `${item.rule_text} · 下一次 ${whenWords(item.next_at, now)}` : item.rule_text;
}

/** 开着的按下一次先后，停着的在后（最近改过的在前）；Covey 已经这样排，这里再排一次防旧推送 */
export function sortItems(items: readonly ScheduleItem[]): ScheduleItem[] {
  return [...items].sort((a: ScheduleItem, b: ScheduleItem) => {
    if (a.enabled !== b.enabled) return a.enabled ? -1 : 1;
    if (a.enabled) return (a.next_at ?? Infinity) - (b.next_at ?? Infinity);
    return b.updated_at - a.updated_at;
  });
}

/** “交给”最多列几个话题 */
export const TARGET_TOPICS = 40;
const TOPIC_KEY_RE = /^[0-9a-f]{16,128}$/u;

/** 话题在下拉里的写法：T12 标题（没有号的只写标题） */
export const topicLabel = (t: Pick<SnapshotTopic, 'number' | 'title'>): string =>
  [t.number ? `T${t.number}` : '', Array.from(t.title.trim()).slice(0, 30).join('')].filter(Boolean).join(' ') || '（没有标题的话题）';

/** “交给谁”能选的，页面从快照拼（Covey 不推）：管家在（快照有管家）时第一个是管家；再是普通话题（不是专项的、不是管家和负责人），
 *  更新时间新的在前，最多 TARGET_TOPICS 个 */
export function targetsOf(snap: Pick<SnapshotResponse, 'butler_key' | 'topics'> | null | undefined): ScheduleTarget[] {
  if (!snap) return [];
  const out: ScheduleTarget[] = snap.butler_key ? [{ key: 'butler', label: '管家' }] : [];
  const topics: SnapshotTopic[] = snap.topics
    .filter((t: SnapshotTopic) => t.kind === 'topic' && !t.project_key && TOPIC_KEY_RE.test(t.key))
    .sort((a: SnapshotTopic, b: SnapshotTopic) => b.updated_at - a.updated_at)
    .slice(0, TARGET_TOPICS);
  for (const t of topics) out.push({ key: t.key, label: topicLabel(t) });
  return out;
}

/** 表单的“交给”下拉：能选的（targetsOf）；改一条时它现在交给的不在里面（话题久没动、成了专项的、不在了）也列上，用 Covey 给的写法 */
export function targetOptions(targets: readonly ScheduleTarget[], item: ScheduleItem | null): { value: string; label: string }[] {
  const out: { value: string; label: string }[] = targets.map((t: ScheduleTarget) => ({ value: t.key, label: t.label }));
  if (item && !out.some((o) => o.value === item.target.key)) {
    out.push({ value: item.target.key, label: `${item.target.label}${item.target.gone ? '（不在了）' : ''}` });
  }
  return out;
}

export type RunTone = 'ok' | 'bad' | 'run' | 'faint';
/** 一次结果的字和颜色：做完了、没做成：原因、跳过：原因…；补跑和错过的次数写在后面 */
export function runWords(r: ScheduleRun, now: number): { when: string; text: string; tone: RunTone } {
  const why: string = r.why.trim();
  const base: { text: string; tone: RunTone } =
    r.state === 'done' ? { text: '做完了', tone: 'ok' }
    : r.state === 'running' ? { text: why ? `在做（${why}）` : '在做', tone: 'run' }
    : r.state === 'queued' ? { text: '排上了，还没开始', tone: 'run' }
    : r.state === 'stopped' ? { text: '已停止', tone: 'faint' }
    : r.state === 'skipped' ? { text: `跳过${why ? `：${why}` : ''}`, tone: 'faint' }
    : { text: `没做成${why ? `：${why}` : ''}`, tone: 'bad' };
  const notes: string[] = [];
  if (r.late) notes.push('补跑：那时 Covey 停着');
  if (r.missed > 0) notes.push(`之前还错过 ${r.missed} 次，只补了这一次`);
  return { when: whenWords(r.at, now), text: notes.length ? `${base.text}（${notes.join('，')}）` : base.text, tone: base.tone };
}

/** 一次结果“打开”去哪：管家的去大厅，话题的去话题页；没排出去是 null */
export const runHref = (r: ScheduleRun, butlerKey: string | null | undefined): string | null =>
  !r.topic_key ? null : r.topic_key === butlerKey ? '/butler' : `/topics/${r.topic_key}`;

/** 删之前问的那句 */
export const removeAsk = (item: Pick<ScheduleItem, 'title'>): string => `删除「${item.title}」？到点不再发起，删了找不回。`;

/** 侧栏画不画「周期任务」：Covey 认 schedule_save 操作就画；推了 {on: false}（关着）才不画。一条都没有时 Covey 不推这个条目，照画 */
export const schedulesOn = (ops: readonly string[] | null | undefined, r: SchedulesResponse | null | undefined): boolean =>
  canDo(ops, 'schedule_save') && r?.data?.on !== false;

/** 页面用的那份：Covey 没推过（一条都没有）当空列表，limits 用默认 */
export const dataOf = (r: SchedulesResponse | null | undefined): SchedulesData => r?.data ?? { on: true, limits: { ...SCHEDULE_LIMITS }, items: [] };

/** 还能不能新建：没到 Covey 说的条数上限 */
export const canAdd = (data: SchedulesData): boolean => data.items.length < data.limits.count;
