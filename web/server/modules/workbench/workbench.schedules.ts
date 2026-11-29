/* 数据约定 v48：周期任务。Covey 推来的 settings 条目 schedules（jsonb）理成页面要的形状，形状不对的字段当没有；
 * 发件 schedule_save、schedule_remove 的 payload 校验（能不能建、话题还在不在、最多几条由 Covey 定）。纯函数，单测在 scripts/schedules.test.mjs。 */
import {
  SCHEDULE_RUN_STATES,
  type ScheduleItem,
  type ScheduleLimits,
  type ScheduleRule,
  type ScheduleRun,
  type ScheduleRunState,
  type SchedulesData,
  type ScheduleTarget,
} from '@shared/api.interface';
import { SCHEDULE_LIMITS, ruleOf, ruleText } from '@shared/schedules';
import { obj, str } from './workbench.util';

const isObj = (v: unknown): boolean => !!v && typeof v === 'object' && !Array.isArray(v);
const seconds = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : 0);
const count = (v: unknown): number => (typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : 0);
const cut = (v: unknown, n: number): string => Array.from(str(v)).slice(0, n).join('');
const chars = (s: string): number => Array.from(s).length;

/** 周期任务的编号：8 位小写十六进制 */
export const SCHEDULE_ID_RE = /^[0-9a-f]{8}$/u;
/** 旧约定（T991 第一版）的交给谁：butler（管家）或话题 id；旧页面发来的照收、不转给 Covey */
export const TARGET_RE = /^(butler|[0-9a-f]{16,128})$/u;
/** 最多几条、每条最多带几次结果 */
const MAX = { items: 60, runs: 20 } as const;

function limitsOf(v: unknown): ScheduleLimits {
  const l: Record<string, unknown> = obj(v);
  const pick = (k: keyof ScheduleLimits): number => (count(l[k]) > 0 ? count(l[k]) : SCHEDULE_LIMITS[k]);
  return { title: pick('title'), prompt: pick('prompt'), count: pick('count'), hours_max: pick('hours_max') };
}

function targetOf(v: unknown): ScheduleTarget | null {
  if (!isObj(v)) return null;
  const t: Record<string, unknown> = obj(v);
  const key: string = str(t.key);
  if (!TARGET_RE.test(key)) return null;
  const out: ScheduleTarget = { key, label: cut(t.label, 60) || (key === 'butler' ? '管家' : '话题') };
  if (t.gone === true) out.gone = true;
  return out;
}

function runOf(v: unknown): ScheduleRun | null {
  if (!isObj(v)) return null;
  const r: Record<string, unknown> = obj(v);
  const state: string = str(r.state);
  // 这一版不认识的结果不画（不猜它是成了还是没成）
  if (!(SCHEDULE_RUN_STATES as readonly string[]).includes(state) || !seconds(r.at)) return null;
  return {
    at: seconds(r.at),
    fired_at: seconds(r.fired_at) || null,
    state: state as ScheduleRunState,
    why: cut(r.why, 200),
    late: r.late === true,
    missed: count(r.missed),
    topic_key: /^[0-9a-f]{16,128}$/u.test(str(r.topic_key)) ? str(r.topic_key) : '',
  };
}

function itemOf(v: unknown, hoursMax: number): ScheduleItem | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const id: string = str(d.id);
  const target: ScheduleTarget | null = targetOf(d.target);
  if (!SCHEDULE_ID_RE.test(id)) return null;
  const got: ScheduleRule | string = ruleOf(d.rule, hoursMax);
  const rule: ScheduleRule | null = typeof got === 'string' ? null : got;
  const enabled: boolean = d.enabled === true;
  return {
    id,
    title: cut(d.title, 40),
    prompt: cut(d.prompt, 4000),
    ...(target ? { target } : {}),
    rule,
    rule_text: cut(d.rule_text, 60) || (rule ? ruleText(rule) : ''),
    enabled,
    paused_why: cut(d.paused_why, 200),
    next_at: enabled && seconds(d.next_at) ? seconds(d.next_at) : null,
    running: d.running === true,
    created_at: seconds(d.created_at),
    updated_at: seconds(d.updated_at),
    created_by: cut(d.created_by, 20),
    runs: (Array.isArray(d.runs) ? d.runs : []).map(runOf).filter((r: ScheduleRun | null): r is ScheduleRun => r !== null).slice(0, MAX.runs),
  };
}

/** settings 条目 schedules 的 data → 页面要的形状；不是对象就是 undefined（页面当一条都没有）；on 为 false 时只给空的。
 * 旧约定里的 targets 不认（“交给谁”的选项页面从快照拼） */
export function schedulesOf(v: unknown): SchedulesData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const limits: ScheduleLimits = limitsOf(d.limits);
  if (d.on !== true) return { on: false, limits, items: [] };
  const items: ScheduleItem[] = (Array.isArray(d.items) ? d.items : [])
    .map((x: unknown) => itemOf(x, limits.hours_max))
    .filter((x: ScheduleItem | null): x is ScheduleItem => x !== null)
    .slice(0, MAX.items);
  return { on: true, limits, items };
}

const SAVE_KEYS = ['id', 'title', 'prompt', 'target', 'rule', 'enabled'] as const;

/**
 * v48：发件 schedule_save：不带 topic_key、project_key。没有 id 是新建，title、prompt、rule 都要有（enabled 默认开）；不问交给谁
 * （到点由管家判断），旧页面带的 target 只核对格式、不转给 Covey；
 * 有 id 是改，只改带了的字段（只带 enabled 就是停用、启用）。给回去的 payload 是理过的：标题、要做的事去掉首尾空白，规则按 ruleOf 补齐
 */
export function scheduleSaveShape(
  payload: Record<string, unknown>,
  topicKey: string,
  projectKey: string,
): { payload: Record<string, unknown> } | { error: string } {
  if (topicKey || projectKey) return { error: 'schedule_save 不带 topic_key、project_key' };
  const extra: string | undefined = Object.keys(payload).find((k: string) => !(SAVE_KEYS as readonly string[]).includes(k));
  if (extra) return { error: `schedule_save 不认识 ${extra.slice(0, 20)}` };
  const out: Record<string, unknown> = {};
  const has = (k: string): boolean => payload[k] !== undefined;
  if (has('id')) {
    if (!SCHEDULE_ID_RE.test(str(payload.id))) return { error: 'schedule_save 的 id 不合法' };
    out.id = payload.id;
    if (!SAVE_KEYS.some((k: string) => k !== 'id' && k !== 'target' && has(k))) return { error: 'schedule_save 要改哪一项' };
  } else {
    const miss: string | undefined = ['title', 'prompt', 'rule'].find((k: string) => !has(k));
    if (miss) return { error: `新建周期任务要 ${miss}` };
  }
  if (has('title')) {
    if (typeof payload.title !== 'string') return { error: '标题要是文字' };
    const title: string = payload.title.trim();
    if (!title) return { error: '标题不能是空的' };
    if (chars(title) > SCHEDULE_LIMITS.title) return { error: `标题最多 ${SCHEDULE_LIMITS.title} 字` };
    out.title = title;
  }
  if (has('prompt')) {
    if (typeof payload.prompt !== 'string') return { error: '要做的事要是文字' };
    const prompt: string = payload.prompt.trim();
    if (!prompt) return { error: '要做的事不能是空的' };
    if (chars(prompt) > SCHEDULE_LIMITS.prompt) return { error: `要做的事最多 ${SCHEDULE_LIMITS.prompt} 字` };
    out.prompt = prompt;
  }
  if (has('target') && !TARGET_RE.test(str(payload.target))) return { error: '交给谁要是管家或一个话题' };
  if (has('rule')) {
    const rule: ScheduleRule | string = ruleOf(payload.rule);
    if (typeof rule === 'string') return { error: rule };
    out.rule = rule;
  }
  if (has('enabled')) {
    if (typeof payload.enabled !== 'boolean') return { error: 'enabled 要是布尔' };
    out.enabled = payload.enabled;
  }
  return { payload: out };
}

/** v48：发件 schedule_remove：不带 topic_key、project_key，payload 只有 id */
export function scheduleRemoveShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): { ok: true } | { error: string } {
  if (topicKey || projectKey) return { error: 'schedule_remove 不带 topic_key、project_key' };
  if (Object.keys(payload).some((k: string) => k !== 'id')) return { error: 'schedule_remove 只有 id' };
  if (!SCHEDULE_ID_RE.test(str(payload.id))) return { error: 'schedule_remove 要周期任务的 id' };
  return { ok: true };
}
