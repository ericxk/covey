/**
 * 用量战报 v2 前端同源引擎（5 周期视图、统一脱敏、覆盖率标注、看点轮换与同图家族去重）：
 * - 读 latest.json.views（daily / daily_live / weekly_7d / rolling_30d / rolling_90d / all），兼容旧版 3 视图；
 * - 抽签算法与 covey/core/report_motifs.py 逐位对齐（UTF-8 FNV-1a32 + mulberry32、近 10 次避重 + 同系列避重）；
 * - 文案筛选、过头说法/AI 味词过滤与填数与 covey/core/report_copy.py 同口径；
 * - 入口 buildEffectiveV2View 统一执行隐藏姓名脱敏（署名、主战场 rows、stories/titles 及 battlefield values.rows）；
 * - 缺关键指标时把 m02/m03/m16/m23 及新专卡移出候选池，不再退回工时凑数。
 */
import { MAX_SIGNATURE_LEN, fixedHalfEven, sanitizeSignature } from './usageReportStyle';

export type UsageReportV2Period = 'daily' | 'weekly_7d' | 'rolling_30d' | 'rolling_90d' | 'all';
export type UsageReportV2ViewKey = 'daily' | 'daily_live' | 'weekly_7d' | 'rolling_30d' | 'rolling_90d' | 'all';
export type UsageReportV2CoverageLevel = 'full' | 'aux' | 'off';
export type V2CopyPeriod = 'daily' | '7d' | '30d' | '90d' | 'all';

export interface UsageReportV2Seal {
  shape: 'round' | 'square' | 'grid' | string;
  grid: readonly string[];
}

export interface UsageReportV2Owner {
  name: string;
  seed: string;
  hidden: boolean;
  seal: UsageReportV2Seal;
}

export interface UsageReportV2Tool {
  name: string;
  share: number;
}

export interface UsageReportV2BestDay {
  date: string;
  weekday: string;
  hours: number;
}

export interface UsageReportV2Nonstop {
  hours: number;
  from: string | null;
  to: string | null;
  ongoing: boolean;
}

export interface UsageReportV2NonstopRecord {
  hours: number;
  from: string | null;
  to: string | null;
}

export interface UsageReportV2Sleep {
  date: string;
  from: string;
  to: string;
  away_hours: number;
  ai_hours: number;
  done: number;
  topics: number;
}

export interface UsageReportV2PassStreak {
  current: number | null;
  best_in_period: number;
  record: number | null;
  record_at: string | null;
}

export interface UsageReportV2Delegation {
  lead_share: number;
  leads: number;
  dispatches: number;
  topics: number;
}

export interface UsageReportV2WowItem {
  this: number;
  last: number;
  change: number | null;
}

export interface UsageReportV2Wow {
  hours: UsageReportV2WowItem;
  created: UsageReportV2WowItem;
  inputs: UsageReportV2WowItem;
}

export interface UsageReportV2Tokens {
  input: number;
  cache_ratio: number | null;
  output: number;
  untracked: number;
}

export interface UsageReportV2Reply {
  count: number;
  median_s: number | null;
  p25_s: number | null;
  p75_s: number | null;
  within5_share: number | null;
  fastest_s: number | null;
  slowest_s: number | null;
}

export interface UsageReportV2Agree {
  picked: number;
  counted: number;
}

export interface UsageReportV2AnsweredBy {
  owner: number;
  butler: number;
  lead: number;
  auto: number;
}

export interface UsageReportV2Hands {
  commands: number;
  failed: number;
  edits: number;
  files: number;
  subagents: number;
  untracked: number;
}

export interface UsageReportV2Fiercest {
  commands: number;
  subagents: number;
  tokens: number | null;
}

export interface UsageReportV2BattlefieldRow {
  name: string;
  code: string;
  share: number;
}

export interface UsageReportV2HardestTopic {
  days: number;
  rounds: number;
  hours: number;
}

export interface UsageReportV2Battlefield {
  by: 'repo' | 'project' | string;
  rows: readonly UsageReportV2BattlefieldRow[];
  unassigned: number;
  count: number;
  hardest: UsageReportV2HardestTopic | null;
}

export interface UsageReportV2Record {
  key: string;
  value: number;
  previous: number;
  previous_date: string;
}

export interface UsageReportV2NearRecord {
  key: string;
  value: number;
  record: number;
  record_date: string;
}

export interface UsageReportV2Book {
  rounds: number;
  days: number;
  hours: number;
  since: string;
  until: string;
}

export interface UsageReportV2ModelSwap {
  date: string;
  from: string;
  to: string;
}

export interface UsageReportV2ModelShifts {
  lead_days: Readonly<Record<string, number>>;
  swaps: readonly UsageReportV2ModelSwap[];
  alternation: { since: string; until: string; swaps: readonly UsageReportV2ModelSwap[] } | null;
  current: { name: string; since: string; days: number } | null;
  first_seen: readonly { name: string; date: string }[];
  week_shift: {
    name: string;
    from: { since: string; until: string; share: number };
    to: { since: string; until: string; share: number };
  } | null;
}

export interface UsageReportV2Milestone {
  key: 'created' | 'hours' | 'tokens' | string;
  value: number;
  date: string;
}

export interface UsageReportV2NextMilestone {
  key: 'created' | 'hours' | 'tokens' | string;
  value: number;
  left: number;
}

export interface UsageReportV2FirstDay {
  date: string;
  created: number;
  hours: number;
  models: readonly string[];
}

export interface UsageReportV2RecordWallItem {
  key: string;
  value: number;
  date: string;
  since?: string;
  until?: string;
}

export interface UsageReportV2CoverageItem {
  share: number | null;
  since: string | null;
  level: UsageReportV2CoverageLevel;
}

export interface UsageReportV2StoryText {
  title: string;
  sub: string;
}

export interface UsageReportV2Story {
  key: string;
  family: string;
  shape: string;
  role: 'main' | 'aux';
  score: number;
  since: string | null;
  values: Record<string, unknown>;
  text: UsageReportV2StoryText;
  anon: UsageReportV2StoryText;
}

export interface UsageReportV2Title {
  key: string;
  name: string;
  family: string;
  ratio: number;
  text: string;
  anon: string;
}

export interface UsageReportV2Metrics {
  hours: number;
  workdays: number;
  peak: number;
  peak_at: string;
  night_hours: number;
  night_days: number;
  created: number;
  done: number;
  stopped: number;
  settled: number;
  pass_rate: number | null;
  questions: number;
  ask_every: number | null;
  tools: readonly UsageReportV2Tool[];
  top_tool: UsageReportV2Tool | null;
  streak: number;
  days: number;
  active_days: number;
  best_day: UsageReportV2BestDay;
  weekend_hours: number;
  hot_hour: number | null;
  // v2.2 扩展看点字段（可选，缺字段时模板自动回退 v2.1）
  busy_hours?: number;
  parallel_avg?: number | null;
  over10_hours?: number;
  topics_active?: number;
  nonstop?: UsageReportV2Nonstop | null;
  nonstop_record?: UsageReportV2NonstopRecord | null;
  owner_inputs?: number;
  minutes_per_input?: number | null;
  rounds_per_input?: number | null;
  sleep?: UsageReportV2Sleep | null;
  sleeps?: readonly UsageReportV2Sleep[];
  last_word_at?: string | null;
  night_share?: number | null;
  weekday_avg?: number | null;
  weekend_avg?: number | null;
  pass_streak?: UsageReportV2PassStreak | null;
  delegation?: UsageReportV2Delegation | null;
  wow?: UsageReportV2Wow | null;
  deep_think_share?: number;
  models_by_hours?: readonly UsageReportV2Tool[];
  tokens?: UsageReportV2Tokens | null;
  reply?: UsageReportV2Reply | null;
  agree?: UsageReportV2Agree | null;
  answered_by?: UsageReportV2AnsweredBy | null;
  hands?: UsageReportV2Hands | null;
  fiercest?: UsageReportV2Fiercest | null;
  battlefield?: UsageReportV2Battlefield | null;
  records?: readonly UsageReportV2Record[];
  near_records?: readonly UsageReportV2NearRecord[];
  // 5 周期长窗新增字段
  book?: UsageReportV2Book | null;
  model_shifts?: UsageReportV2ModelShifts | null;
  milestones?: readonly UsageReportV2Milestone[];
  next_milestones?: readonly UsageReportV2NextMilestone[];
  first_day?: UsageReportV2FirstDay | null;
  record_wall?: readonly UsageReportV2RecordWallItem[];
}

export interface UsageReportV2DayPoint {
  date: string;
  weekday: string;
  hours: number;
  done: number;
  created?: number;
  night: number;
  peak: number;
  weekend: boolean;
  inputs?: number;
}

export interface UsageReportV2WeekPoint {
  since: string;
  until: string;
  days: number;
  hours: number;
  created: number;
  done: number;
  night: number;
  peak: number;
  inputs: number;
}

export interface UsageReportV2ModelSeries {
  names: readonly string[];
  days: readonly { date: string; rounds: Readonly<Record<string, number>> | null; other: number | null; lead: string | null }[];
  weeks: readonly { since: string; until: string; rounds: Readonly<Record<string, number>> | null; other: number | null; lead: string | null }[];
}

export interface UsageReportV2Series {
  hourly: readonly number[];
  days: readonly UsageReportV2DayPoint[];
  matrix: readonly (readonly number[])[];
  weeks?: readonly UsageReportV2WeekPoint[];
  models?: UsageReportV2ModelSeries;
}

export interface UsageReportV2Draw {
  seed: number;
  nonce: number;
  motif: string;
  name: string;
  series: string;
  series_name: string;
  variant: number;
}

export interface UsageReportV2PosterCopy {
  id: string;
  title: string;
  sub: string;
  story?: string | null;
  family?: string;
  prints?: readonly string[];
}

export interface UsageReportV2CaptionCopy {
  id: string;
  voice: string;
  text: string;
}

export interface UsageReportV2Quip {
  text: string;
  at: number;
}

export interface UsageReportV2Copy {
  poster: UsageReportV2PosterCopy | null;
  caption: UsageReportV2CaptionCopy | null;
  quip: UsageReportV2Quip | null;
}

export interface UsageReportV2View {
  v: number;
  period: UsageReportV2Period;
  mode: 'complete' | 'live';
  fallback: string;
  date_key: string;
  since: string;
  until: string;
  partial: boolean;
  cutoff: string;
  label: string;
  footnote: string;
  generated_at: number;
  span_days?: number | null;
  actual_days?: number;
  first_date?: string | null;
  coverage?: Readonly<Record<string, UsageReportV2CoverageItem>>;
  stories?: readonly UsageReportV2Story[];
  story?: string | null;
  titles?: readonly UsageReportV2Title[];
  owner: UsageReportV2Owner;
  metrics: UsageReportV2Metrics;
  hidden: readonly string[];
  no_interrupt: boolean;
  series: UsageReportV2Series;
  draw: UsageReportV2Draw;
  copy: UsageReportV2Copy;
}

export interface UsageReportV2Views {
  daily: UsageReportV2View;
  daily_live: UsageReportV2View;
  weekly_7d: UsageReportV2View;
  rolling_30d?: UsageReportV2View;
  rolling_90d?: UsageReportV2View;
  all?: UsageReportV2View;
}

export interface MotifCatalogSeries {
  id: string;
  name: string;
}

export interface MotifCatalogEntry {
  id: string;
  series: string;
  name: string;
  summary: string;
  retired?: boolean;
  weights: Partial<Record<UsageReportV2Period, number>> & { daily: number; weekly_7d: number };
  variants: number;
  requires?: readonly string[];
  minDays?: number;
  stories?: readonly string[];
  hero_families?: readonly string[];
}

export interface MotifCatalogData {
  version: number;
  series: readonly MotifCatalogSeries[];
  motifs: readonly MotifCatalogEntry[];
}

export type CopyCondOp = '==' | '>=' | '>' | '<' | '<=';
export type CopyCond = readonly [string, CopyCondOp, number];

export interface V2PosterTemplate {
  id: string;
  period: V2CopyPeriod;
  angle?: string;
  story?: string;
  family?: string;
  prints?: readonly string[];
  when: readonly CopyCond[];
  title: string;
  sub: string;
}

export interface V2ShareCaption {
  id: string;
  period: V2CopyPeriod;
  voice: string;
  story?: string;
  family?: string;
  when: readonly CopyCond[];
  text: string;
}

export interface V2CopyBankData {
  version: number;
  voices: readonly string[];
  anti_repeat_window_days: number;
  poster_templates: readonly V2PosterTemplate[];
  share_captions: readonly V2ShareCaption[];
}

export interface V2InitialSelection {
  tab: UsageReportV2Period;
  live: boolean;
}

export interface V2LocalReroll {
  draw: UsageReportV2Draw;
  poster: UsageReportV2PosterCopy | null;
  story: string | null;
  recent: string[];
}

export interface UsageReportV2StoryChip {
  key: string;
  label: string;
}

export const TITLES_STORY_KEY = 'titles';

export const RECENT_MOTIF_LIMIT = 10;
export const MAX_CUSTOM_NAME_LEN = MAX_SIGNATURE_LEN;
export const CUSTOM_NAME_STORAGE_KEY = 'covey.usageReportV2.customName';
export const V2_PERIOD_ORDER: readonly UsageReportV2Period[] = ['daily', 'weekly_7d', 'rolling_30d', 'rolling_90d', 'all'];
const RECENT_STORAGE_KEY = 'covey.usageReportV2.recentMotifs';
const OTHER_ENGINE = '其他引擎';
const OTHER_MODEL = '其他模型';
const DUAL_SHARE = 0.3;
const NIGHT_HOURS = 7;
const NOON = 12;
const PERIOD_OF: Record<V2CopyPeriod, UsageReportV2Period> = {
  daily: 'daily',
  '7d': 'weekly_7d',
  '30d': 'rolling_30d',
  '90d': 'rolling_90d',
  all: 'all',
};
const VALID_PERIODS = new Set<string>(V2_PERIOD_ORDER);
const PLACEHOLDER_RE = /\{(\w+)\}/gu;
const DAY_WORD_RE = /今天|今日|昨天|昨日|昨晚/gu;
const DAY_WORDS: Record<'today' | 'yesterday' | 'earlier', Record<string, string>> = {
  today: { 昨天: '今天', 昨日: '今日' },
  yesterday: { 今天: '昨天', 今日: '昨日', 昨晚: '前一晚' },
  earlier: { 今天: '那天', 今日: '当日', 昨天: '那天', 昨日: '当日', 昨晚: '前一晚' },
};
// 与 covey/core/report_copy.py 的 OVERCLAIM / RELEASED / STALE 逐项对齐
const OVERCLAIM_RE = /省[出下了]|多赚|攒出|白捡|一个人干|顶了?\s*(?:\{workdays\}|[\d.]+)|完成率|干干净净|[没不零]返工|全收尾|一次过|准点|睡|没熬|熬夜|醒来|睁眼|无人值守|没人盯|整夜|通宵|没停过|收成[品果]|休假|请假|度假/gu;
const RELEASED_BY_STORY: Readonly<Record<string, RegExp>> = {
  nonstop: /^没停过$/u,
};
const STALE_RE = /赋能|助力|见证|征程|旅程|陪伴|硬核|狂飙|燃爆|炸裂|封神|王者|之王|天花板|一骑绝尘|拉满|满满|妥妥|默默|兢兢业业|不辞辛劳|生产力怪兽|稀有度|百分位|大神|打败了|击败了|超过了?\s*[\d.]+\s*%\s*的(?:用户|人)/u;

function isRecord(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

function isV2View(v: unknown): v is UsageReportV2View {
  return isRecord(v)
    && v.v === 2
    && typeof v.period === 'string'
    && VALID_PERIODS.has(v.period)
    && isRecord(v.metrics)
    && isRecord(v.owner)
    && isRecord(v.series)
    && isRecord(v.draw)
    && isRecord(v.copy);
}

/** 从 GET /api/usage/report 返回对象中提取 v2 视图（5 周期 6 视图，向后兼容旧 3 视图） */
export function extractV2Views(raw: unknown): UsageReportV2Views | null {
  if (!isRecord(raw) || !isRecord(raw.views)) return null;
  const { daily, daily_live, weekly_7d, rolling_30d, rolling_90d, all } = raw.views;
  if (!isV2View(daily) || !isV2View(daily_live) || !isV2View(weekly_7d)) return null;
  const out: UsageReportV2Views = { daily, daily_live, weekly_7d };
  if (isV2View(rolling_30d)) out.rolling_30d = rolling_30d;
  if (isV2View(rolling_90d)) out.rolling_90d = rolling_90d;
  if (isV2View(all)) out.all = all;
  return out;
}

/** 当前后端实际返回的可用周期列表（按 5 档顺序） */
export function availableV2Periods(views: UsageReportV2Views): UsageReportV2Period[] {
  const out: UsageReportV2Period[] = ['daily', 'weekly_7d'];
  if (views.rolling_30d) out.push('rolling_30d');
  if (views.rolling_90d) out.push('rolling_90d');
  if (views.all) out.push('all');
  return out;
}

/** 首次打开默认落点：有工时优先展示日报收版，否则顺延今日实时、7 天、30 天、90 天、全部 */
export function pickInitialV2Selection(views: UsageReportV2Views): V2InitialSelection {
  if (views.daily.metrics.hours > 0) return { tab: 'daily', live: false };
  if (views.daily_live.metrics.hours > 0) return { tab: 'daily', live: true };
  if (views.weekly_7d.metrics.hours > 0) return { tab: 'weekly_7d', live: false };
  if (views.rolling_30d && views.rolling_30d.metrics.hours > 0) return { tab: 'rolling_30d', live: false };
  if (views.rolling_90d && views.rolling_90d.metrics.hours > 0) return { tab: 'rolling_90d', live: false };
  if (views.all && views.all.metrics.hours > 0) return { tab: 'all', live: false };
  return { tab: 'daily', live: false };
}

export function activeViewKey(tab: UsageReportV2Period, live: boolean): UsageReportV2ViewKey {
  if (tab === 'daily') return live ? 'daily_live' : 'daily';
  return tab;
}

export function viewForKey(views: UsageReportV2Views, key: UsageReportV2ViewKey): UsageReportV2View | null {
  return views[key] ?? null;
}

/** 32 位 FNV-1a（UTF-8 字节），与 core/report_motifs.py 和 registry.js 逐位一致 */
export function fnv1a32(text: string): number {
  let h = 0x811c9dc5;
  for (const b of new TextEncoder().encode(String(text))) {
    h = Math.imul(h ^ b, 0x01000193) >>> 0;
  }
  return h >>> 0;
}

export function v2Seed(ownerSeed: string, period: string, dateKey: string, nonce: number | string): number {
  return fnv1a32(`${ownerSeed}|${period}|${dateKey}|${nonce}`);
}

/** mulberry32 伪随机数流，与 core/report_motifs.py 逐位一致 */
export function mulberry32(value: number): () => number {
  let a = value >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), a | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function fmtOne(value: number): string {
  return fixedHalfEven(value, 1).replace(/\.0$/u, '');
}

function fmtPercent(value: number): string {
  return `${fixedHalfEven(value * 100, 1).replace(/\.0$/u, '')}%`;
}

function fmtCount(value: number): string {
  return String(Math.trunc(Number(value) || 0)).replace(/\B(?=(\d{3})+(?!\d))/gu, ',');
}

function fmtBig(value: number): string {
  const num = Number(value || 0);
  if (num >= 1e8) {
    const body = fixedHalfEven(num / 1e8, 1).replace(/\.0$/u, '');
    const [intPart, fracPart] = body.split('.');
    const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/gu, ',');
    return `${fracPart ? `${grouped}.${fracPart}` : grouped} 亿`;
  }
  if (num >= 1e4) {
    const body = fixedHalfEven(num / 1e4, 1).replace(/\.0$/u, '');
    const [intPart, fracPart] = body.split('.');
    const grouped = intPart.replace(/\B(?=(\d{3})+(?!\d))/gu, ',');
    return `${fracPart ? `${grouped}.${fracPart}` : grouped} 万`;
  }
  return fmtCount(num);
}

function dottedDate(iso: string): string {
  return iso.slice(5).replace('-', '.');
}

export function spacedChinese(text: string): string {
  return text
    .replace(/([\u4e00-\u9fff]) +([\u4e00-\u9fff])/gu, '$1$2')
    .replace(/([\u4e00-\u9fff])([0-9A-Za-z])/gu, '$1 $2')
    .replace(/([0-9A-Za-z%])([\u4e00-\u9fff])/gu, '$1 $2');
}

function stripTopicIds(raw: string): string {
  return raw
    .replace(/T\d{2,}/gu, '')
    .replace(/([._/-])\1+/gu, '$1')
    .replace(/^[\s._/-]+|[\s._/-]+$/gu, '')
    .replace(/\s{2,}/gu, ' ')
    .trim();
}

/** aux 覆盖率起始日标注：仅当 since 非空时返回「自 MM.DD 起」，since 为 null/空串时返回空串 */
export function formatCoverageSince(since: string | null | undefined): string {
  const raw = typeof since === 'string' ? since.trim() : '';
  if (!raw) return '';
  const match = /^\d{4}-(\d{2})-(\d{2})$/u.exec(raw);
  const d = match ? `${match[1]}.${match[2]}` : (/^\d{2}[.-]\d{2}$/u.test(raw) ? raw.replace('-', '.') : '');
  return d ? `自 ${d} 起` : '';
}

export function coverageAuxNote(view: UsageReportV2View, key: string): string {
  const cov = view.coverage && Object.prototype.hasOwnProperty.call(view.coverage, key) ? view.coverage[key] : undefined;
  if (!cov || cov.level !== 'aux') return '';
  return formatCoverageSince(cov.since);
}

export function storyAuxNote(story: UsageReportV2Story | null | undefined): string {
  if (!story || story.role !== 'aux') return '';
  return formatCoverageSince(story.since);
}

/** 工坊顶栏周期说明：90 天不满 90 天时确保显式标出「有记录的 N 天」，不与 label 重复 */
export function formatPeriodMetaLine(view: UsageReportV2View): string {
  let label = view.label;
  const actual = view.actual_days ?? view.metrics.days;
  if (
    view.period === 'rolling_90d'
    && actual > 0
    && actual < 90
    && !label.includes('有记录的')
  ) {
    label = `近 90 天 · 有记录的 ${actual} 天 · ${dottedDate(view.since)}–${dottedDate(view.until)}${view.partial ? '*' : ''}`;
  }
  const foot = view.footnote ? view.footnote.replace(/^\*\s*/u, '') : '';
  return foot ? `${label} · ${foot}` : label;
}

function dayStampOf(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number);
  return Math.floor(Date.UTC(y || 1970, (m || 1) - 1, d || 1) / 86_400_000);
}

/** 推算日报相对生成时刻的日期称呼（today / yesterday / earlier），多日周期返回空串 */
export function dayRelationOf(view: UsageReportV2View): '' | 'today' | 'yesterday' | 'earlier' {
  if (view.period !== 'daily') return '';
  if (view.mode === 'live') return 'today';
  const gen = new Date(view.generated_at * 1000);
  const todayIso = `${gen.getFullYear()}-${String(gen.getMonth() + 1).padStart(2, '0')}-${String(gen.getDate()).padStart(2, '0')}`;
  const diff = dayStampOf(todayIso) - dayStampOf(view.until);
  if (diff <= 0) return 'today';
  if (diff === 1) return 'yesterday';
  return 'earlier';
}

export interface V2FactsAndWords {
  facts: Record<string, number | null>;
  words: Record<string, string | null>;
}

/** 与 covey/core/report_copy.py facts_words 完全对齐（覆盖 5 周期与全部 v2.2/v2.3 指标） */
export function factsWordsV2(view: UsageReportV2View): V2FactsAndWords {
  const m = view.metrics;
  const hourly = Array.isArray(view.series.hourly) ? view.series.hourly : [];
  const hidden = new Set(Array.isArray(view.hidden) ? view.hidden : []);
  const later = <T,>(key: string, value: T | null | undefined): T | null => (
    hidden.has(key) || value === undefined || value === null ? null : value
  );
  const tools = Array.isArray(m.tools) ? m.tools : [];
  const total = hourly.reduce((acc, v) => acc + v, 0);
  const dual = tools.length > 1
    && tools[1].share >= DUAL_SHARE
    && tools[0].name !== OTHER_ENGINE
    && tools[1].name !== OTHER_ENGINE;
  const weekly = view.period === 'weekly_7d';
  const nightCover = hourly.slice(0, NIGHT_HOURS).filter((h) => h > 0).length;
  const beforeNoonSum = hourly.slice(NIGHT_HOURS, NOON).reduce((acc, v) => acc + v, 0);

  const nonstop = later('nonstop', m.nonstop);
  const lead = later('delegation', m.delegation);
  const hands = later('hands', m.hands);
  const passStreak = later('pass_streak', m.pass_streak);
  const wow = later('wow', m.wow);
  const tokens = later('tokens', m.tokens);
  const night = later('sleep', m.sleep);
  const shelf = later('book', m.book);
  const field = later('battlefield', m.battlefield);
  const deep = later('deep_think_share', m.deep_think_share);
  const minutes = hidden.has('leverage') ? null : later('minutes_per_input', m.minutes_per_input);
  const models = (later('models_by_hours', m.models_by_hours) ?? []).filter((row) => row.name !== OTHER_MODEL);
  const cache = tokens ? tokens.cache_ratio : null;
  const topField = field && field.rows.length > 0 ? field.rows[0] : null;
  const parallelAvg = later('parallel_avg', m.parallel_avg);
  const records = later('records', m.records);

  const facts: Record<string, number | null> = {
    hours: m.hours,
    workdays: m.workdays,
    night_hours: m.night_hours,
    peak: m.peak,
    done: m.done,
    autonomy: m.ask_every,
    streak: m.streak,
    pass_num: m.pass_rate === null ? null : m.pass_rate * 100,
    best_hours: m.best_day ? m.best_day.hours : null,
    dual_engine: dual ? 1 : 0,
    questions: m.questions,
    weekend_hours: m.weekend_hours,
    night_days: m.night_days,
    active_days: m.active_days,
    days: m.days,
    hot_hour: m.hot_hour,
    night_cover: nightCover,
    before_noon: total > 0 ? beforeNoonSum / total : null,
    created: m.created,
    nonstop_hours: nonstop ? nonstop.hours : null,
    inputs: minutes !== null && m.owner_inputs !== undefined ? m.owner_inputs : null,
    minutes_per_input: minutes,
    lead_share: lead ? lead.lead_share * 100 : null,
    commands: hands ? hands.commands : null,
    parallel_avg: parallelAvg,
    pass_best: passStreak ? passStreak.best_in_period : null,
    wow_hours: wow && wow.hours.change !== null ? wow.hours.change * 100 : null,
    cache_ratio: cache === null ? null : cache * 100,
    deep_share: deep === null ? null : deep * 100,
    sleep_ai_hours: night ? night.ai_hours : null,
    book_days: shelf ? shelf.days : null,
    field_share: topField ? topField.share * 100 : null,
    record_count: records ? records.length : 0,
  };

  const hot = m.hot_hour;
  const words: Record<string, string | null> = {
    hours: fmtOne(m.hours),
    workdays: fmtOne(m.workdays),
    done: m.done ? String(m.done) : null,
    settled: m.settled ? String(m.settled) : null,
    days: String(m.days),
    night_hours: hidden.has('night_hours') ? null : fmtOne(m.night_hours),
    peak: hidden.has('peak') ? null : String(m.peak),
    peak_at: hidden.has('peak') ? null : m.peak_at,
    pass_rate: hidden.has('pass_rate') || m.pass_rate === null ? null : fmtPercent(m.pass_rate),
    streak: hidden.has('streak') ? null : String(m.streak),
    autonomy: hidden.has('ask_every') || m.ask_every === null
      ? null
      : (m.ask_every >= 10 ? fixedHalfEven(m.ask_every, 0) : fmtOne(m.ask_every)),
    top_engine: hidden.has('top_tool') || !m.top_tool ? null : m.top_tool.name,
    engine_summary: dual
      ? tools.slice(0, 2).map((t) => `${t.name} 占 ${fmtPercent(t.share)}`).join('、')
      : null,
    best_day: view.period === 'daily' || !m.best_day ? null : (weekly ? m.best_day.weekday : dottedDate(m.best_day.date)),
    best_hours: view.period === 'daily' || !m.best_day ? null : fmtOne(m.best_day.hours),
    hot_window: hot === null ? null : `${String(hot).padStart(2, '0')}:00–${String(hot + 1).padStart(2, '0')}:00`,
    weekend_hours: fmtOne(m.weekend_hours),
    night_days: String(m.night_days),
    avg_day_hours: fmtOne(m.hours / Math.max(1, m.days)),
    date_short: dottedDate(view.until),
    range_short: `${dottedDate(view.since)}–${dottedDate(view.until)}`,
    created: m.created ? fmtCount(m.created) : null,
    nonstop: nonstop ? fmtOne(nonstop.hours) : null,
    nonstop_from: nonstop && nonstop.from && view.period === 'daily'
      ? (nonstop.from.length > 6 ? nonstop.from.slice(6) : nonstop.from)
      : null,
    inputs: minutes === null || m.owner_inputs === undefined ? null : fmtCount(m.owner_inputs),
    minutes_per_input: minutes === null ? null : fixedHalfEven(minutes, 0),
    lead_share: lead ? fmtPercent(lead.lead_share) : null,
    commands: hands ? fmtCount(hands.commands) : null,
    failed: hands && hands.failed ? fmtCount(hands.failed) : null,
    files: hands && hands.files ? fmtCount(hands.files) : null,
    parallel_avg: parallelAvg === null ? null : fmtOne(parallelAvg),
    pass_best: passStreak && passStreak.best_in_period ? fmtCount(passStreak.best_in_period) : null,
    pass_record: passStreak && passStreak.record ? fmtCount(passStreak.record) : null,
    wow_hours: facts.wow_hours === null || !wow || wow.hours.change === null ? null : fmtPercent(Math.abs(wow.hours.change)),
    tokens: tokens && tokens.input ? fmtBig(tokens.input) : null,
    cache_ratio: cache === null ? null : fmtPercent(cache),
    deep_share: deep === null ? null : fmtPercent(deep),
    sleep_from: night ? night.from : null,
    sleep_to: night ? night.to : null,
    sleep_ai_hours: night ? fmtOne(night.ai_hours) : null,
    away_hours: night ? fmtOne(night.away_hours) : null,
    book_days: shelf ? String(shelf.days) : null,
    book_rounds: shelf ? fmtCount(shelf.rounds) : null,
    field_share: topField ? fmtPercent(topField.share) : null,
    field_count: field ? String(field.count) : null,
    top_model: models.length > 0 ? models[0].name : null,
  };
  return { facts, words };
}

/** 检查一句文案是否命中过头说法（按看点放行）或 AI 味禁词，返回命中的词或空串 */
export function flaggedCopyV2(
  text: string,
  story?: string | null,
  words?: Record<string, string | null>,
): string {
  const free = story && words && words[story] != null ? RELEASED_BY_STORY[story] : undefined;
  OVERCLAIM_RE.lastIndex = 0;
  for (const m of text.matchAll(OVERCLAIM_RE)) {
    if (!free || !free.test(m[0])) return m[0];
  }
  const stale = STALE_RE.exec(text);
  return stale ? stale[0] : '';
}

function entryFlaggedV2(
  texts: readonly string[],
  story: string | undefined,
  words: Record<string, string | null>,
): string {
  for (const t of texts) {
    const hit = flaggedCopyV2(t, story, words);
    if (hit) return hit;
  }
  return '';
}

/** 反推文案或模板提及的指标家族（与 registry.js kit.inferFamilies 规则完全同步） */
export function inferCopyFamilies(raw: string): Set<string> {
  const s = String(raw ?? '');
  const fams = new Set<string>();
  if (!s) return fams;
  const isNight = /(?:凌晨|0\s*[–—-到]\s*7\s*点|夜班|交班|交完班|接班|离席时段|这段空档|两句话之间隔了|说完最后一句|再开口|中间\s*(?:\{away_hours\}|[0-9.]+)\s*小时)/u.test(s);
  const isContinuous = /(?:连转|连着转|连着跑|不停机|没停过|连跑|连着\s*(?:\{streak\}|[0-9,]+)\s*天|天天有活|天天在出活|天里\s*[0-9,]+\s*天有活|不断更)/u.test(s);
  if (isNight) fams.add('night');
  if (isContinuous) fams.add('continuous');
  if (/(?:亲口|每(?:说\s*1\s*)?句|换来(?:约)?\s*(?:\{minutes_per_input\}|[0-9.]+)\s*分钟|分钟\s*\/\s*句|负责人派|甩手掌柜|话少活多|说了\s*(?:\{inputs\}|[0-9,]+)\s*句话)/u.test(s)) {
    fams.add('leverage');
  }
  if (/(?:条命令|个文件|施工工序|子\s*Agent|协作帮手)/u.test(s)) fams.add('hands');
  if (/(?:同时|并行|条线并着推|同屏干活|路齐发|路同飞|一心多用|开着\s*(?:\{parallel_avg\}|[0-9.]+)\s*个)/u.test(s)) fams.add('parallel');
  if (/(?:一次跑通|连着\s*(?:\{pass_best\}|\{pass_record\}|[0-9,]+)\s*轮)/u.test(s)) fams.add('pass');
  if (/(?:[Tt]oken|缓存|谷电|新开\s*(?:\{created\}|[0-9,]+)\s*轮|开了\s*(?:\{created\}|[0-9,]+)\s*轮)/u.test(s)) fams.add('scale');
  if (/(?:问题卡|打扰|答完|推荐的|信得过|回得快|轮才问)/u.test(s)) fams.add('ask');
  if (/(?:单行本|一个话题追了|连载)/u.test(s)) fams.add('book');
  if (/(?:纪录|新纪录)/u.test(s)) fams.add('record');
  if (/(?:比上一个|较前\s*\d+\s*天|较上周)/u.test(s)) fams.add('change');
  if (/(?:跨过第|跑满\s*[0-9,]+|还差\s*[0-9,]+)/u.test(s)) fams.add('milestone');
  if (/(?:第\s*(?:\{days\}|[0-9,]+)\s*天|从第一条记录走到现在)/u.test(s)) fams.add('career');
  if (/(?:(?:碰了|走过)\s*(?:\{field_count\}|[0-9,]+)\s*个(?:仓库|专项|地方)|主战场|钉子户|满地跑|留在主线上|落在主线上|在主线上)/u.test(s)) fams.add('field');
  if (/(?:换了两回第一|一直排第一|主力(?:工具|引擎|模型|换成了|是|搭档|交给)|最顺手的是?|用得最多的是?|最常搭档|双引擎|高思考档|思考档)/u.test(s)) fams.add('model');
  const stripped = s
    .replace(/(?:凌晨|0\s*[–—-到]\s*7\s*点)[^，。；]*?(?:\{night_hours\}|[0-9.]+)\s*小时/gu, '')
    .replace(/(?:中间|离席|间隔|隔了|空档|连着?转了?|连着?跑了?|不停机|历史最长(?:是)?)[^，。；]*?(?:\{away_hours\}|\{nonstop\}|[0-9.]+)\s*小时/gu, '')
    .replace(/[0-9.]+\s*小时(?:，还在转|的夜班)/gu, '')
    .replace(/(?:\{hours\}|\{best_hours\}|\{weekend_hours\})/gu, ' 1 小时 ');
  const explicitTotal = /(?:工作日|\{workdays\}|(?:全天|全周|全期|单日|累计|合计|总计|平均一天)[^，。；]*?[0-9.]+\s*小时)/u.test(stripped);
  if (explicitTotal || (!isNight && !isContinuous && /[0-9.]+\s*小时/u.test(stripped))) {
    fams.add('hours');
  }
  return fams;
}

export function posterTemplateFamilies(
  entry: { id?: string; family?: string; prints?: readonly string[]; title: string; sub: string },
  bank?: V2CopyBankData,
): Set<string> {
  const out = new Set<string>();
  if (entry.family) out.add(entry.family);
  if (Array.isArray(entry.prints)) {
    for (const f of entry.prints) if (f) out.add(f);
  }
  // 服务端只下发 {id, title, sub} 时，按 id 查文案库补齐声明的 family 与 prints
  if (bank && entry.id) {
    const meta = bank.poster_templates.find((p) => p.id === entry.id);
    if (meta) {
      if (meta.family) out.add(meta.family);
      if (Array.isArray(meta.prints)) {
        for (const f of meta.prints) if (f) out.add(f);
      }
    }
  }
  for (const f of inferCopyFamilies(`${entry.title || ''} ${entry.sub || ''}`)) out.add(f);
  return out;
}

function hasFamilyOverlap(a: ReadonlySet<string>, exclude: ReadonlySet<string>): boolean {
  if (exclude.size === 0) return false;
  for (const f of a) if (exclude.has(f)) return true;
  return false;
}

function compareCond(left: number, op: CopyCondOp, right: number): boolean {
  if (op === '==') return left === right;
  if (op === '>=') return left >= right;
  if (op === '>') return left > right;
  if (op === '<') return left < right;
  return left <= right;
}

function isFallbackEntry(entry: { when: readonly CopyCond[] }): boolean {
  return entry.when.length === 1 && entry.when[0][0] === 'hours' && entry.when[0][1] === '>=' && entry.when[0][2] < 1;
}

function entryFits(
  entry: { period: V2CopyPeriod; when: readonly CopyCond[]; story?: string },
  texts: readonly string[],
  period: UsageReportV2Period,
  facts: Record<string, number | null>,
  words: Record<string, string | null>,
  story?: string | null,
): boolean {
  if (PERIOD_OF[entry.period] !== period) return false;
  if (entry.story && entry.story !== story) return false;
  for (const [field, op, target] of entry.when) {
    if (!Object.prototype.hasOwnProperty.call(facts, field)) return false;
    const val = facts[field];
    if (val === null || !compareCond(val, op, target)) return false;
  }
  for (const tpl of texts) {
    for (const match of tpl.matchAll(PLACEHOLDER_RE)) {
      const key = match[1];
      if (!Object.prototype.hasOwnProperty.call(words, key) || words[key] === null) return false;
    }
  }
  if (entryFlaggedV2(texts, entry.story, words)) return false;
  return true;
}

export function fillCopyV2(
  template: string,
  words: Record<string, string | null>,
  relation: '' | 'today' | 'yesterday' | 'earlier' = '',
): string {
  let out = template;
  if (relation) {
    const table = DAY_WORDS[relation];
    out = out.replace(DAY_WORD_RE, (hit) => table[hit] ?? hit);
  }
  out = out.replace(PLACEHOLDER_RE, (_, key: string) => {
    const val = Object.prototype.hasOwnProperty.call(words, key) ? words[key] : null;
    return val ?? '';
  });
  return spacedChinese(out);
}

/** 选出当前这一期可用且已填数的全部图上短句（支持按看点筛选与同图家族避重） */
export function eligiblePosterLines(
  view: UsageReportV2View,
  bank: V2CopyBankData,
  opts?: { story?: string | null; excludeFamilies?: readonly string[] },
): UsageReportV2PosterCopy[] {
  const { facts, words } = factsWordsV2(view);
  const rel = dayRelationOf(view);
  const activeStoryKey = opts?.story !== undefined ? opts.story : (view.story ?? null);
  const excludeSet = new Set(opts?.excludeFamilies ?? []);
  const matched = bank.poster_templates
    .filter((entry) => entryFits(entry, [entry.title, entry.sub], view.period, facts, words, activeStoryKey))
    .sort((a, b) => a.id.localeCompare(b.id));
  const nonFallback = matched.filter((entry) => !isFallbackEntry(entry));
  const basePool = nonFallback.length > 0 ? nonFallback : matched;
  const filled = basePool.map((entry) => {
    const title = fillCopyV2(entry.title, words, rel);
    const sub = fillCopyV2(entry.sub, words, rel);
    const fams = [...posterTemplateFamilies({ ...entry, title, sub })];
    return {
      id: entry.id,
      title,
      sub,
      ...(entry.story ? { story: entry.story } : {}),
      ...(entry.family ? { family: entry.family } : {}),
      prints: fams,
    };
  });
  if (excludeSet.size === 0) return filled;
  const deduped = filled.filter((p) => !hasFamilyOverlap(new Set(p.prints ?? []), excludeSet));
  return deduped.length > 0 ? deduped : filled;
}

function hasMetricKey(view: UsageReportV2View, key: string, hidden: ReadonlySet<string>): boolean {
  if (hidden.has(key)) return false;
  const cov = view.coverage && Object.prototype.hasOwnProperty.call(view.coverage, key) ? view.coverage[key] : undefined;
  return !(cov && cov.level === 'off');
}

/** 判断某套母题在当前这一期是否具备必要指标（已收起、缺必需指标或不满 minDays 时移出候选池，绝不退回工时） */
export function isMotifEligible(motif: MotifCatalogEntry, view: UsageReportV2View): boolean {
  if (motif.retired) return false;
  const w = motif.weights[view.period] ?? motif.weights.weekly_7d ?? 1;
  if (w <= 0) return false;
  const m = view.metrics;
  const daysArr = Array.isArray(view.series.days) ? view.series.days : [];
  if ((motif.minDays ?? 0) > 1) {
    if (view.period === 'daily' || Number(m.days ?? 0) < (motif.minDays ?? 0) || daysArr.length < (motif.minDays ?? 0)) {
      return false;
    }
  }
  const reqs = motif.requires ?? [];
  if (reqs.length === 0) return true;
  const hidden = new Set(view.hidden ?? []);
  for (const req of reqs) {
    if (!hasMetricKey(view, req, hidden)) return false;
    if (req === 'leverage') {
      if (!(Number(m.owner_inputs ?? 0) >= 3 && Number(m.minutes_per_input ?? 0) > 0)) return false;
    } else if (req === 'nonstop') {
      const floor = view.period === 'daily' ? 6 : 12;
      if (!(m.nonstop && Number(m.nonstop.hours ?? 0) >= floor)) return false;
    } else if (req === 'hands') {
      if (!(m.hands && Number(m.hands.commands ?? 0) > 0)) return false;
    } else if (req === 'tokens') {
      if (!(m.tokens && Number(m.tokens.input ?? 0) > 0)) return false;
    } else if (req === 'book') {
      if (!(m.book && Number(m.book.days ?? 0) >= 2 && Number(m.book.rounds ?? 0) > 0)) return false;
    } else if (req === 'sleep') {
      const hasOne = Boolean(m.sleep && Number(m.sleep.ai_hours ?? 0) > 0);
      const hasMany = Array.isArray(m.sleeps) && m.sleeps.some((s) => Number(s?.ai_hours ?? 0) > 0);
      if (!hasOne && !hasMany) return false;
    } else if (req === 'multi_day') {
      if (view.period === 'daily' || Number(m.days ?? 0) < 2 || daysArr.length < 2) return false;
    } else if (req === 'model_shifts') {
      const ms = m.model_shifts;
      const mDays = view.series.models?.days;
      const hasStory = Boolean(ms && ((Array.isArray(ms.swaps) && ms.swaps.length > 0) || ms.week_shift || ms.current));
      if (!hasStory || !Array.isArray(mDays) || mDays.length < 2) return false;
    } else if (req === 'milestones') {
      if (!Array.isArray(m.milestones) || m.milestones.length === 0) return false;
    } else if (req === 'record_board') {
      const hasWall = hasMetricKey(view, 'record_wall', hidden) && Array.isArray(m.record_wall) && m.record_wall.length > 0;
      const hasRec = hasMetricKey(view, 'records', hidden) && Array.isArray(m.records) && m.records.length > 0;
      const hasNear = hasMetricKey(view, 'near_records', hidden) && Array.isArray(m.near_records) && m.near_records.length > 0;
      if (!hasWall && !hasRec && !hasNear) return false;
    } else if (req === 'first_day') {
      if (!(m.first_day && m.first_day.date)) return false;
    } else if (req === 'checkup') {
      if (Number(m.done ?? 0) < 10 && Number(m.created ?? 0) < 10) return false;
      const hasAgree = hasMetricKey(view, 'agree', hidden) && Boolean(m.agree && Number(m.agree.counted ?? 0) >= 3);
      const psVal = m.pass_streak
        ? Number((view.period === 'all' ? m.pass_streak.record : m.pass_streak.best_in_period) || 0)
        : 0;
      const hasPass = hasMetricKey(view, 'pass_streak', hidden) && psVal >= 10;
      const hasSleep = hasMetricKey(view, 'sleep', hidden) && Boolean(m.sleep && Number(m.sleep.ai_hours ?? 0) >= 1);
      if (!hasAgree && !hasPass && !hasSleep) return false;
      let rows = (hasAgree ? 1 : 0) + (hasPass ? 1 : 0) + (hasSleep ? 1 : 0);
      if (hasMetricKey(view, 'reply', hidden) && m.reply && Number(m.reply.count ?? 0) >= 3) rows += 1;
      if (hasMetricKey(view, 'night_hours', hidden) && Number(m.night_hours ?? 0) > 0) rows += 1;
      if (hasMetricKey(view, 'deep_think_share', hidden) && Number(m.deep_think_share ?? 0) > 0) rows += 1;
      if (hasMetricKey(view, 'leverage', hidden) && Number(m.owner_inputs ?? 0) >= 3 && Number(m.minutes_per_input ?? 0) > 0) rows += 1;
      if (rows < 3) return false;
    } else if (req === 'titles') {
      if (!Array.isArray(view.titles) || view.titles.length === 0) return false;
    } else if (req === 'ticker') {
      const hasWow = hasMetricKey(view, 'wow', hidden) && Boolean(m.wow && m.wow.hours && m.wow.hours.change != null);
      const hasTok = hasMetricKey(view, 'tokens', hidden) && Boolean(m.tokens && Number(m.tokens.input ?? 0) > 0);
      if (!hasWow && !hasTok) return false;
    }
  }
  return true;
}

/** 这一期真正可进入抽签候选池的母题集合（兜底也避开已收起母题） */
export function eligibleMotifsForView(view: UsageReportV2View, catalog: MotifCatalogData): MotifCatalogEntry[] {
  const active = catalog.motifs.filter((m) => !m.retired);
  const ok = active.filter((m) => isMotifEligible(m, view));
  return ok.length > 0 ? ok : (active.length > 0 ? active : [...catalog.motifs]);
}

const RECORE_MOTIF_IDS = new Set([
  'm01', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14',
  'm21', 'm25', 'm26', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32',
]);
const STORY_KEY_FAMILY: Readonly<Record<string, string>> = {
  records: 'record', near_records: 'record', record_wall: 'record',
  sleep: 'night', nonstop: 'continuous', streak: 'continuous',
  leverage: 'leverage', delegation: 'leverage', wow: 'change',
  pass_streak: 'pass', book: 'book', battlefield: 'field',
  agree: 'ask', reply: 'ask', tokens: 'scale', hands: 'hands',
  fiercest: 'hands', peak: 'parallel', models: 'model', model_shifts: 'model',
  milestone: 'milestone', career: 'career', rhythm: 'hours',
};

/** 严格对齐 registry.js 的 storyHero 有效条件，确保缺指标时不虚报换核看点家族 */
function storyHeroFamily(view: UsageReportV2View, story: string | null): string | null {
  if (!story || story === 'hours') return null;
  const m = view.metrics;
  const hidden = new Set(view.hidden ?? []);
  const ok = (k: string): boolean => hasMetricKey(view, k, hidden);
  switch (story) {
    case 'records': return ok('records') && Array.isArray(m.records) && m.records.length > 0 ? 'record' : null;
    case 'near_records': return ok('near_records') && Array.isArray(m.near_records) && m.near_records.length > 0 ? 'record' : null;
    case 'sleep': return ok('sleep') && Boolean(m.sleep && Number(m.sleep.ai_hours ?? 0) > 0) ? 'night' : null;
    case 'nonstop': return ok('nonstop') && Boolean(m.nonstop && Number(m.nonstop.hours ?? 0) > 0) ? 'continuous' : null;
    case 'leverage': return ok('leverage') && Number(m.owner_inputs ?? 0) >= 3 && Number(m.minutes_per_input ?? 0) > 0 ? 'leverage' : null;
    case 'delegation': return ok('delegation') && Boolean(m.delegation && Number(m.delegation.lead_share ?? 0) > 0) ? 'leverage' : null;
    case 'wow': return ok('wow') && Boolean(m.wow?.hours && m.wow.hours.change != null) ? 'change' : null;
    case 'pass_streak': {
      if (!ok('pass_streak') || !m.pass_streak) return null;
      const val = Number((view.period === 'all' ? m.pass_streak.record : m.pass_streak.best_in_period) || 0);
      return val > 0 ? 'pass' : null;
    }
    case 'book': return ok('book') && Boolean(m.book && Number(m.book.rounds ?? 0) > 0) ? 'book' : null;
    case 'battlefield': return ok('battlefield') && Boolean(m.battlefield?.rows?.some((r) => Number(r?.share ?? 0) > 0)) ? 'field' : null;
    case 'agree': return ok('agree') && Boolean(m.agree && Number(m.agree.counted ?? 0) > 0) ? 'ask' : null;
    case 'reply': return ok('reply') && m.reply?.within5_share != null ? 'ask' : null;
    case 'tokens': return ok('tokens') && Boolean(m.tokens && Number(m.tokens.input ?? 0) > 0) ? 'scale' : null;
    case 'hands': return ok('hands') && Boolean(m.hands && Number(m.hands.commands ?? 0) > 0) ? 'hands' : null;
    case 'fiercest': return ok('fiercest') && Boolean(m.fiercest && Number(m.fiercest.commands ?? 0) > 0) ? 'hands' : null;
    case 'peak': return ok('peak') && Number(m.peak ?? 0) > 0 ? 'parallel' : null;
    case 'streak': return Number(m.active_days ?? 0) > 0 ? 'continuous' : null;
    case 'models': return ok('models_by_hours') && Boolean(m.models_by_hours?.some((r) => r?.name && r.name !== '其他模型')) ? 'model' : null;
    case 'model_shifts': {
      const ms = m.model_shifts;
      if (!ok('model_shifts') || !ms) return null;
      const hasAlt = Boolean(ms.alternation && Array.isArray(ms.alternation.swaps) && ms.alternation.swaps.length >= 2);
      return hasAlt || Boolean(ms.current) || Boolean(ms.week_shift) ? 'model' : null;
    }
    case 'milestone': return ok('milestones') && Array.isArray(m.milestones) && m.milestones.length > 0 ? 'milestone' : null;
    case 'career': return ok('first_day') && Boolean(m.first_day) ? 'career' : null;
    case 'record_wall': return ok('record_wall') && Array.isArray(m.record_wall) && m.record_wall.length > 0 ? 'record' : null;
    case 'rhythm': return m.best_day && Number(m.best_day.hours ?? 0) > 0 ? 'hours' : null;
    default: return null;
  }
}

/** 与 registry.js 的 resolveHeroFamilies 逐分支同口径，供同图标题短句去重使用，确保网页与飞书出图零分叉（跨张避重见 rerollPrimaryFamilies） */
export function effectiveHeroFamilies(
  motif: MotifCatalogEntry,
  view: UsageReportV2View,
  story: string | null,
): string[] {
  const m = view.metrics;
  const hidden = new Set(view.hidden ?? []);
  const ok = (k: string): boolean => hasMetricKey(view, k, hidden);
  if (motif.id === 'm02' && !(ok('leverage') && Number(m.owner_inputs ?? 0) >= 3 && Number(m.minutes_per_input ?? 0) > 0)) return ['hours'];
  if (motif.id === 'm03' && !(ok('nonstop') && m.nonstop && Number(m.nonstop.hours ?? 0) >= (view.period === 'daily' ? 6 : 12))) return ['hours'];
  if (motif.id === 'm16' && !(ok('hands') && m.hands && Number(m.hands.commands ?? 0) > 0)) return ['pass', 'hours'];
  if (motif.id === 'm23' && !(ok('tokens') && m.tokens && Number(m.tokens.input ?? 0) > 0)) return ['hours'];
  if (motif.id === 'm44' && !(ok('wow') && m.wow?.hours && m.wow.hours.change != null)) return ['scale'];
  if (motif.id === 'm43') {
    const fams = (view.titles ?? []).map((t) => t?.family).filter((f): f is string => Boolean(f));
    return [...new Set(fams)];
  }
  const base = [...(motif.hero_families ?? [])];
  if (motif.id === 'm18') {
    const matched = storyHeroFamily(view, story);
    if (matched) return [matched];
    return m.done > 0 ? ['pass'] : ['hours'];
  }
  if (RECORE_MOTIF_IDS.has(motif.id)) {
    const matched = storyHeroFamily(view, story);
    if (matched && !base.includes(matched)) base.push(matched);
  }
  return base;
}

/**
 * 跨张「换一张」避重用的核心主家族（区别于同图标题去重用的全量 effectiveHeroFamilies）：
 * - 换核旧图（21 套 RECORE 与 m18）在有效看点下主推当前 storyHero 家族，避免附带的兜底 hours 误杀；
 * - 多家族专卡（m23/m40/m41/m44）与多称号球员卡（m43）优先对焦当前看点家族，未命中时取首主家族，
 *   避免次家族把匹配当前看点的专卡挡死在候选池外。
 */
function rerollPrimaryFamilies(
  motif: MotifCatalogEntry,
  view: UsageReportV2View,
  story: string | null,
  storyFamilyOf: (key: string) => string | null,
): string[] {
  const full = effectiveHeroFamilies(motif, view, story);
  if (RECORE_MOTIF_IDS.has(motif.id) || motif.id === 'm18') {
    const heroFam = storyHeroFamily(view, story);
    if (heroFam) return [heroFam];
    return full;
  }
  if (full.length <= 1) return full;
  const storyFam = story ? storyFamilyOf(story) : null;
  if (storyFam && full.includes(storyFam)) return [storyFam];
  return [full[0]];
}

const STORY_CHIP_LABELS: Readonly<Record<string, string>> = {
  records: '刷新纪录',
  near_records: '逼近纪录',
  record_wall: '纪录墙',
  career: '生涯总账',
  sleep: '睡后干活',
  nonstop: '连续运转',
  model_shifts: '模型换班',
  milestone: '累计里程碑',
  leverage: '人机杠杆',
  wow: '环比变化',
  book: '话题连载',
  pass_streak: '连续跑通',
  delegation: '负责人派活',
  fiercest: '最猛单轮',
  battlefield: '主战场',
  streak: '连续打卡',
  agree: '推荐采纳',
  tokens: 'Token 规模',
  hands: '动手执行',
  peak: '并发峰值',
  rhythm: '最忙一天',
  models: '主力模型',
  reply: '答复速度',
  hours: '累计工时',
  [TITLES_STORY_KEY]: '个人称号',
};

/** 这一期可轮换的主角看点顺序（除兜底外排除工时） */
export function leadStoriesOf(view: UsageReportV2View): string[] {
  const list = Array.isArray(view.stories) ? view.stories : [];
  const main = list.filter((s) => s && s.role === 'main').map((s) => s.key);
  const nonHours = main.filter((key) => key !== 'hours');
  return nonHours.length > 0 ? nonHours : main;
}

/** 将看点内部 key 转为简洁日常中文短签；未登记 key 一律回退中文通用名，不露英文键 */
export function storyChipLabel(key: string): string {
  return Object.prototype.hasOwnProperty.call(STORY_CHIP_LABELS, key)
    ? STORY_CHIP_LABELS[key]
    : '本期看点';
}

/** 当前周期可供用户直点的自选看点小签列表（按主角顺序排列，有实测称号且球员卡合格时附带「个人称号」） */
export function storyChipsOf(
  view: UsageReportV2View,
  catalog: MotifCatalogData,
  pinnedStory?: string | null,
): UsageReportV2StoryChip[] {
  const keys = [...leadStoriesOf(view)];
  if (
    pinnedStory
    && pinnedStory !== TITLES_STORY_KEY
    && !keys.includes(pinnedStory)
    && Array.isArray(view.stories)
    && view.stories.some((s) => s && s.key === pinnedStory)
  ) {
    keys.push(pinnedStory);
  }
  const hasTitles = Array.isArray(view.titles) && view.titles.some((t) => Boolean(t?.name));
  const titlesEligible = hasTitles && catalog.motifs.some(
    (m) => !m.retired && m.requires?.includes('titles') && isMotifEligible(m, view),
  );
  if (titlesEligible && !keys.includes(TITLES_STORY_KEY)) {
    keys.push(TITLES_STORY_KEY);
  }
  return keys.map((key) => ({ key, label: storyChipLabel(key) }));
}

/** 当前选中看点在「本张看点」区展示的标题（匿名态随 buildEffectiveV2View 自动使用脱敏文案） */
export function activeStoryHeadlineOf(view: UsageReportV2View): string {
  const key = view.story ?? null;
  if (!key) return '';
  if (key === TITLES_STORY_KEY) {
    const mainTitle = Array.isArray(view.titles) ? view.titles.find((t) => Boolean(t?.name)) : undefined;
    if (!mainTitle) return '';
    return mainTitle.text ? `${mainTitle.name} · ${mainTitle.text}` : mainTitle.name;
  }
  const story = Array.isArray(view.stories) ? view.stories.find((s) => s && s.key === key) : undefined;
  return story?.text?.title ?? '';
}

/** 按自定义名字稳定生成 5×5 左右对称私章格子（与 covey/app/panels/report_view.py seal_of 同结构） */
export function sealGridForName(name: string): string[] {
  const hash = fnv1a32(`custom-seal|${name}`);
  const bits = (hash & 0x7fff) === 0 ? 0x2b5a : hash;
  const grid: string[] = [];
  for (let row = 0; row < 5; row += 1) {
    let half = '';
    for (let col = 0; col < 3; col += 1) {
      half += String((bits >> (row * 3 + col)) & 1);
    }
    grid.push(`${half}${half[1]}${half[0]}`);
  }
  return grid;
}

export function loadCustomOwnerName(): string {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return '';
    return sanitizeSignature(window.localStorage.getItem(CUSTOM_NAME_STORAGE_KEY));
  } catch {
    return '';
  }
}

export function saveCustomOwnerName(raw: string): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    const clean = sanitizeSignature(raw);
    if (clean) window.localStorage.setItem(CUSTOM_NAME_STORAGE_KEY, clean);
    else window.localStorage.removeItem(CUSTOM_NAME_STORAGE_KEY);
  } catch {
    // 无痕浏览或受限 WebView 下忽略本地持久化失败，页面内实时生效不受影响
  }
}

export function pushRecentMotif(recent: readonly string[], motifId: string, limit = RECENT_MOTIF_LIMIT): string[] {
  const cleaned = recent.filter((id) => id !== motifId);
  cleaned.push(motifId);
  return cleaned.slice(-limit);
}

export function loadRecentMotifs(): string[] {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return [];
    const raw = window.localStorage.getItem(RECENT_STORAGE_KEY);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter((x): x is string => typeof x === 'string' && /^m\d{2}$/u.test(x)).slice(-RECENT_MOTIF_LIMIT);
  } catch {
    return [];
  }
}

export function saveRecentMotifs(recent: readonly string[]): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    window.localStorage.setItem(RECENT_STORAGE_KEY, JSON.stringify(recent.slice(-RECENT_MOTIF_LIMIT)));
  } catch {
    // 无痕浏览或受限 WebView 下忽略本地持久化失败，内存避重照常生效
  }
}

function pickWeightedMotif(
  candidates: readonly MotifCatalogEntry[],
  period: UsageReportV2Period,
  rnd: () => number,
): MotifCatalogEntry {
  const weightOf = (m: MotifCatalogEntry): number => m.weights[period] ?? m.weights.weekly_7d ?? 1;
  const totalW = candidates.reduce((acc, m) => acc + weightOf(m), 0);
  let left = rnd() * totalW;
  let chosen = candidates[candidates.length - 1];
  for (const m of candidates) {
    left -= weightOf(m);
    if (left < 0) {
      chosen = m;
      break;
    }
  }
  return chosen;
}

function pickPosterForMotif(
  view: UsageReportV2View,
  motif: MotifCatalogEntry,
  story: string | null,
  currentPosterId: string | null,
  bank: V2CopyBankData,
  rnd: () => number,
): UsageReportV2PosterCopy | null {
  const exclude = effectiveHeroFamilies(motif, view, story);
  const posters = eligiblePosterLines(view, bank, { story, excludeFamilies: exclude });
  if (posters.length === 0) return view.copy.poster;
  const storyFirst = story ? posters.filter((p) => p.story === story) : [];
  const base = storyFirst.length > 0 ? storyFirst : posters;
  const other = base.filter((p) => p.id !== currentPosterId);
  const pool = other.length > 0 ? other : posters.filter((p) => p.id !== currentPosterId);
  const finalPool = pool.length > 0 ? pool : base;
  return finalPool[Math.min(Math.floor(rnd() * finalPool.length), finalPool.length - 1)];
}

/**
 * 解析首屏底稿：若后端抽中的母题对本期缺关键指标（如 hands 为 off 时抽到 m16），
 * 用同一颗确定性种子改挑本期合格母题；若已合格则原样沿用服务端抽签，同时确保标题不与主体撞家族。
 */
export function resolveInitialV2Card(
  view: UsageReportV2View,
  catalog: MotifCatalogData,
  bank: V2CopyBankData,
): { draw: UsageReportV2Draw; poster: UsageReportV2PosterCopy | null; story: string | null } {
  const leads = leadStoriesOf(view);
  const curEntry = catalog.motifs.find((m) => m.id === view.draw.motif);
  let story = view.story ?? leads[0] ?? null;
  // 仅对固定单一看点专卡（非看点换核旧图）才对齐右栏「本张看点」；
  // 22 套换核旧图（含 m18）直接跟随后端 view.story，保证网页首屏与飞书 /report 主数 100% 同源一致
  const isDynamicRecore = Boolean(curEntry && (RECORE_MOTIF_IDS.has(curEntry.id) || curEntry.id === 'm18'));
  if (!isDynamicRecore && curEntry && isMotifEligible(curEntry, view) && curEntry.stories?.length && (!story || !curEntry.stories.includes(story))) {
    const matchedLead = leads.find((k) => curEntry.stories!.includes(k));
    const matchedAny = matchedLead
      ?? (Array.isArray(view.stories) ? view.stories.find((s) => s && curEntry.stories!.includes(s.key))?.key : undefined);
    if (matchedAny) story = matchedAny;
  }
  let draw = view.draw;
  let chosen = curEntry;
  if (!curEntry || !isMotifEligible(curEntry, view)) {
    const eligible = eligibleMotifsForView(view, catalog);
    const storyMatched = story ? eligible.filter((m) => m.stories?.includes(story)) : [];
    const pool = storyMatched.length > 0 ? storyMatched : eligible;
    const rnd = mulberry32(view.draw.seed || v2Seed(view.owner.seed, view.period, view.date_key, view.draw.nonce));
    chosen = pickWeightedMotif(pool, view.period, rnd);
    const variant = Math.min(Math.floor(rnd() * chosen.variants), Math.max(0, chosen.variants - 1));
    const seriesName = catalog.series.find((s) => s.id === chosen?.series)?.name ?? '';
    draw = {
      ...view.draw,
      motif: chosen.id,
      name: chosen.name,
      series: chosen.series,
      series_name: seriesName,
      variant,
    };
  }
  const heroSet = new Set(chosen ? effectiveHeroFamilies(chosen, view, story) : []);
  let poster = view.copy.poster;
  const storyChanged = story !== (view.story ?? leads[0] ?? null);
  const needRepick = !poster
    || (heroSet.size > 0 && hasFamilyOverlap(posterTemplateFamilies(poster, bank), heroSet))
    || (storyChanged && chosen != null);
  if (needRepick && chosen) {
    const rnd = mulberry32(draw.seed || 1);
    const excludeId = poster && heroSet.size > 0 && hasFamilyOverlap(posterTemplateFamilies(poster, bank), heroSet)
      ? poster.id
      : null;
    const picked = pickPosterForMotif(view, chosen, story, excludeId, bank, rnd);
    if (picked) poster = picked;
  }
  return { draw, poster, story };
}

/**
 * 将本期主角看点排成全可达的循环轮换序列：
 * 保留首看点在首位，尽量把同非工时家族看点错开而不跳过任何看点，
 * 避免紧挨同家族看点被永久跳过，也避免长周期轮换分布偏斜。
 */
function orderStoriesForReroll(
  leads: readonly string[],
  familyOf: (key: string) => string | null,
): string[] {
  if (leads.length <= 2) return [...leads];
  const sameNonHours = (a: string, b: string): boolean => {
    const fa = familyOf(a);
    const fb = familyOf(b);
    return Boolean(fa && fb && fa !== 'hours' && fa === fb);
  };
  const countCollisions = (arr: readonly string[]): number => {
    let n = 0;
    for (let i = 0; i < arr.length; i += 1) {
      if (sameNonHours(arr[i], arr[(i + 1) % arr.length])) n += 1;
    }
    return n;
  };

  const out: string[] = [leads[0]];
  const rest = leads.slice(1);
  while (rest.length > 0) {
    const prev = out[out.length - 1];
    const pickIdx = rest.findIndex((k) => !sameNonHours(prev, k));
    out.push(rest.splice(pickIdx >= 0 ? pickIdx : 0, 1)[0]);
  }

  for (let pass = 0; pass < out.length; pass += 1) {
    const curCols = countCollisions(out);
    if (curCols === 0) break;
    let improved = false;
    for (let i = out.length - 1; i >= 1 && !improved; i -= 1) {
      const collidesHere = sameNonHours(out[i - 1], out[i])
        || sameNonHours(out[i], out[(i + 1) % out.length]);
      if (!collidesHere) continue;
      const item = out[i];
      const without = [...out.slice(0, i), ...out.slice(i + 1)];
      for (let pos = 1; pos <= without.length; pos += 1) {
        if (pos === i) continue;
        const cand = [...without.slice(0, pos), item, ...without.slice(pos)];
        if (countCollisions(cand) < curCols) {
          out.splice(0, out.length, ...cand);
          improved = true;
          break;
        }
      }
    }
    if (!improved) break;
  }
  return out;
}

/**
 * 网页端即时「换一张」：
 * - 按本期看点列表（stories 主角）全可达错位循环轮换，所有主角看点均能轮到且尽量避免相邻撞家族；
 * - 先把缺指标母题（m02/m03/m16/m23 及新专卡）移出候选池，再守近 10 次避重与同系列避重，
 *   并在合规候选里优先挑匹配当前看点的母题、避开与主体撞家族的标题短句。
 */
export function rerollCardLocally(
  view: UsageReportV2View,
  currentDraw: UsageReportV2Draw,
  currentPosterId: string | null,
  recentMotifs: readonly string[],
  catalog: MotifCatalogData,
  bank: V2CopyBankData,
  currentStory?: string | null,
): V2LocalReroll {
  const nextNonce = currentDraw.nonce + 1;
  const nextSeed = v2Seed(view.owner.seed, view.period, view.date_key, nextNonce);
  const rnd = mulberry32(nextSeed);

  const leads = leadStoriesOf(view);
  const curStory = currentStory !== undefined ? currentStory : (view.story ?? leads[0] ?? null);
  const curEntry = catalog.motifs.find((m) => m.id === currentDraw.motif);
  const storyFamilyOf = (key: string): string | null =>
    (view.stories ?? []).find((s) => s?.key === key)?.family ?? STORY_KEY_FAMILY[key] ?? null;
  const rawPrevFams = curEntry ? rerollPrimaryFamilies(curEntry, view, curStory, storyFamilyOf) : [];
  const curStoryFam = curStory ? storyFamilyOf(curStory) : null;
  const mergedPrev = curStoryFam && !rawPrevFams.includes(curStoryFam) ? [...rawPrevFams, curStoryFam] : rawPrevFams;
  const nonHoursPrev = mergedPrev.filter((f) => f !== 'hours');
  // 若上一张有明确非工时主角家族，跨张避重聚焦该核心家族，避免把换核旧图附带的兜底 hours 误杀其余全部看点
  const prevFamilies = new Set(nonHoursPrev.length > 0 ? nonHoursPrev : mergedPrev);

  let nextStory: string | null = curStory;
  if (leads.length > 1) {
    const ordered = orderStoriesForReroll(leads, storyFamilyOf);
    const idx = curStory ? ordered.indexOf(curStory) : -1;
    if (idx >= 0) {
      nextStory = ordered[(idx + 1) % ordered.length];
    } else {
      nextStory = ordered.find((k) => {
        const fam = storyFamilyOf(k);
        return !fam || fam === 'hours' || !prevFamilies.has(fam);
      }) ?? ordered[0];
    }
  } else if (leads.length === 1) {
    nextStory = leads[0];
  } else {
    nextStory = null;
  }

  const recentWithCurrent = pushRecentMotif(recentMotifs, currentDraw.motif);
  const recentSet = new Set(recentWithCurrent);
  const pool = eligibleMotifsForView(view, catalog);
  const fresh = pool.filter((m) => !recentSet.has(m.id));
  const step1 = fresh.length > 0 ? fresh : [...pool];
  const apart = step1.filter((m) => m.series !== currentDraw.series);
  const step2 = apart.length > 0 ? apart : step1;
  const storyMatched = nextStory
    ? step2.filter((m) => m.id !== 'm43' && m.stories?.includes(nextStory))
    : [];
  let step3: MotifCatalogEntry[];
  if (storyMatched.length > 0) {
    step3 = storyMatched;
  } else if (nextStory) {
    const recore = step2.filter((m) => RECORE_MOTIF_IDS.has(m.id) || m.id === 'm18');
    const nonM43 = step2.filter((m) => m.id !== 'm43');
    step3 = recore.length > 0 ? recore : (nonM43.length > 0 ? nonM43 : step2);
  } else {
    step3 = step2;
  }
  const familyApart = prevFamilies.size > 0
    ? step3.filter((m) => !hasFamilyOverlap(new Set(rerollPrimaryFamilies(m, view, nextStory, storyFamilyOf)), prevFamilies))
    : step3;
  const candidates = familyApart.length > 0 ? familyApart : step3;

  const chosen = pickWeightedMotif(candidates, view.period, rnd);
  const variant = Math.min(Math.floor(rnd() * chosen.variants), Math.max(0, chosen.variants - 1));
  const seriesName = catalog.series.find((s) => s.id === chosen.series)?.name ?? '';

  const poster = pickPosterForMotif(view, chosen, nextStory, currentPosterId, bank, rnd);

  return {
    draw: {
      seed: nextSeed,
      nonce: nextNonce,
      motif: chosen.id,
      name: chosen.name,
      series: chosen.series,
      series_name: seriesName,
      variant,
    },
    poster,
    story: nextStory,
    recent: pushRecentMotif(recentWithCurrent, chosen.id),
  };
}

/**
 * 点击看点小签直接切到指定看点：
 * - 复用 eligibleMotifsForView 拦截 m20/m22 退役母题与缺指标专卡；
 * - 为目标看点优先挑选最适配的在役母题（个人称号直指球员卡，其余看点避开只画称号的 m43，无专属匹配时回落看点换核旧图）；
 * - 避开当前母题、近期历史与同系列，复用 effectiveHeroFamilies 挑不重复标题短句。
 */
export function pickCardForStory(
  view: UsageReportV2View,
  storyKey: string,
  currentDraw: UsageReportV2Draw,
  currentPosterId: string | null,
  recentMotifs: readonly string[],
  catalog: MotifCatalogData,
  bank: V2CopyBankData,
): V2LocalReroll {
  const nextNonce = currentDraw.nonce + 1;
  const nextSeed = v2Seed(view.owner.seed, view.period, view.date_key, nextNonce);
  const rnd = mulberry32(nextSeed);

  const pool = eligibleMotifsForView(view, catalog);
  let matched: MotifCatalogEntry[];
  if (storyKey === TITLES_STORY_KEY) {
    const titleMotifs = pool.filter((m) => m.requires?.includes('titles'));
    matched = titleMotifs.length > 0 ? titleMotifs : [...pool];
  } else {
    const nonTitle = pool.filter((m) => m.id !== 'm43' && m.stories?.includes(storyKey));
    if (nonTitle.length > 0) {
      matched = nonTitle;
    } else {
      const recore = pool.filter((m) => RECORE_MOTIF_IDS.has(m.id) || m.id === 'm18');
      const nonM43 = pool.filter((m) => m.id !== 'm43');
      matched = recore.length > 0 ? recore : (nonM43.length > 0 ? nonM43 : [...pool]);
    }
  }

  const recentWithCurrent = pushRecentMotif(recentMotifs, currentDraw.motif);
  const recentSet = new Set(recentWithCurrent);
  const diffMotif = matched.filter((m) => m.id !== currentDraw.motif);
  const step1 = diffMotif.length > 0 ? diffMotif : matched;
  const fresh = step1.filter((m) => !recentSet.has(m.id));
  const step2 = fresh.length > 0 ? fresh : step1;
  const apart = step2.filter((m) => m.series !== currentDraw.series);
  const candidates = apart.length > 0 ? apart : step2;

  const chosen = pickWeightedMotif(candidates, view.period, rnd);
  const variant = chosen.id === currentDraw.motif && chosen.variants > 1
    ? (currentDraw.variant + 1) % chosen.variants
    : Math.min(Math.floor(rnd() * chosen.variants), Math.max(0, chosen.variants - 1));
  const seriesName = catalog.series.find((s) => s.id === chosen.series)?.name ?? '';

  const poster = pickPosterForMotif(view, chosen, storyKey, currentPosterId, bank, rnd);

  return {
    draw: {
      seed: nextSeed,
      nonce: nextNonce,
      motif: chosen.id,
      name: chosen.name,
      series: chosen.series,
      series_name: seriesName,
      variant,
    },
    poster,
    story: storyKey,
    recent: pushRecentMotif(recentWithCurrent, chosen.id),
  };
}

function redactBattlefieldRows(
  rows: readonly UsageReportV2BattlefieldRow[],
  by: string | undefined,
): UsageReportV2BattlefieldRow[] {
  const unit = by === 'project' ? '专项' : '仓库';
  return rows.map((r, idx) => {
    const fallbackCode = `${unit} ${String.fromCharCode(65 + (idx % 26))}`;
    const rawCode = typeof r.code === 'string' ? stripTopicIds(r.code) : '';
    const alias = rawCode ? spacedChinese(rawCode) : fallbackCode;
    return { ...r, name: alias, code: alias };
  });
}

function createBattlefieldTextRedactor(
  pairs: readonly (readonly [string, string])[],
): (raw: unknown) => string {
  const aliasByToken = new Map<string, string>();
  for (const [rawName, alias] of pairs) {
    if (!rawName || !alias) continue;
    const trimmed = rawName.trim();
    const variants = [rawName, trimmed, spacedChinese(rawName), spacedChinese(trimmed)];
    for (const token of variants) {
      if (token && !aliasByToken.has(token)) aliasByToken.set(token, alias);
    }
  }
  const tokens = [...aliasByToken.keys()].sort((a, b) => b.length - a.length);
  if (tokens.length === 0) {
    return (raw: unknown): string => (typeof raw === 'string' ? raw : '');
  }
  const pattern = new RegExp(
    tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&')).join('|'),
    'gu',
  );
  return (raw: unknown): string => {
    if (typeof raw !== 'string' || !raw) return '';
    return raw.replace(pattern, (hit) => aliasByToken.get(hit) ?? hit);
  };
}

/** 按前端覆写（换一张 / 上一张 / 自定义名字 / 隐藏姓名）合成交给 CoveyReport.renderMotif 的视图对象，入口统一脱敏且不修改原对象 */
export function buildEffectiveV2View(
  base: UsageReportV2View,
  opts: {
    draw?: UsageReportV2Draw | null;
    poster?: UsageReportV2PosterCopy | null;
    story?: string | null;
    hideName?: boolean;
    customName?: string | null;
  },
): UsageReportV2View {
  const hide = Boolean(opts.hideName);
  const custom = sanitizeSignature(opts.customName);
  const effectiveName = hide ? '' : (custom || base.owner.name);
  const effectiveSeal = !hide && custom && custom !== base.owner.name
    ? { ...base.owner.seal, grid: sealGridForName(custom) }
    : base.owner.seal;

  let nextMetrics = base.metrics;
  let nextStories = base.stories;
  let nextTitles = base.titles;

  if (hide) {
    const bf = base.metrics.battlefield;
    const redactedBfRows = bf && Array.isArray(bf.rows) ? redactBattlefieldRows(bf.rows, bf.by) : null;
    const redactionPairs: [string, string][] = [];
    if (bf && Array.isArray(bf.rows) && redactedBfRows) {
      nextMetrics = {
        ...base.metrics,
        battlefield: {
          ...bf,
          rows: redactedBfRows,
        },
      };
      bf.rows.forEach((row, idx) => {
        const alias = redactedBfRows[idx]?.code;
        if (typeof row?.name === 'string' && alias) redactionPairs.push([row.name, alias]);
      });
    }
    if (Array.isArray(base.stories)) {
      for (const s of base.stories) {
        if (s.key !== 'battlefield' || !isRecord(s.values) || !Array.isArray(s.values.rows)) continue;
        const valRows = s.values.rows as readonly UsageReportV2BattlefieldRow[];
        const valBy = typeof s.values.by === 'string' ? s.values.by : bf?.by;
        const valRedacted = redactBattlefieldRows(valRows, valBy);
        valRows.forEach((row, idx) => {
          const alias = valRedacted[idx]?.code;
          if (typeof row?.name === 'string' && alias) redactionPairs.push([row.name, alias]);
        });
      }
    }
    const redactBfText = createBattlefieldTextRedactor(redactionPairs);
    if (Array.isArray(base.stories)) {
      nextStories = base.stories.map((s) => {
        let nextText: { title: string; sub: string };
        if (s.anon) {
          nextText = {
            title: typeof s.anon.title === 'string' ? s.anon.title : '',
            sub: typeof s.anon.sub === 'string' ? s.anon.sub : '',
          };
        } else {
          const rawTitle = typeof s.text?.title === 'string' ? s.text.title : '';
          const rawSub = typeof s.text?.sub === 'string' ? s.text.sub : '';
          nextText = s.key === 'battlefield'
            ? { title: redactBfText(rawTitle), sub: redactBfText(rawSub) }
            : { title: rawTitle, sub: rawSub };
        }
        let nextValues = s.values;
        if (s.key === 'battlefield' && isRecord(s.values) && Array.isArray(s.values.rows)) {
          const valBy = typeof s.values.by === 'string' ? s.values.by : bf?.by;
          nextValues = {
            ...s.values,
            rows: redactBattlefieldRows(s.values.rows as readonly UsageReportV2BattlefieldRow[], valBy),
          };
        }
        return { ...s, text: nextText, values: nextValues };
      });
    }
    if (Array.isArray(base.titles)) {
      nextTitles = base.titles.map((t) => {
        const hasAnon = typeof t.anon === 'string' && (t.anon.length > 0 || !t.text);
        return {
          ...t,
          text: hasAnon ? t.anon! : redactBfText(t.text),
        };
      });
    }
  }

  return {
    ...base,
    ...(opts.story !== undefined ? { story: opts.story } : {}),
    owner: {
      ...base.owner,
      name: effectiveName,
      hidden: hide,
      seal: effectiveSeal,
    },
    metrics: nextMetrics,
    ...(nextStories !== undefined ? { stories: nextStories } : {}),
    ...(nextTitles !== undefined ? { titles: nextTitles } : {}),
    draw: opts.draw ?? base.draw,
    copy: {
      ...base.copy,
      poster: opts.poster !== undefined ? opts.poster : base.copy.poster,
    },
  };
}

export function v2ReportFilename(view: UsageReportV2View, motifId: string): string {
  const periodWord = view.period === 'daily'
    ? '日报'
    : view.period === 'weekly_7d'
      ? `近${view.metrics.days}天周报`
      : view.period === 'rolling_30d'
        ? '近30天'
        : view.period === 'rolling_90d'
          ? '近90天'
          : '全部';
  return `covey-用量战报-${periodWord}-${view.date_key}-${motifId}.png`;
}
