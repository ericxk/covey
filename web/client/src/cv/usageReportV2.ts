/**
 * 用量战报 v2.1 前端同源引擎（纯函数 + 本地避重）：
 * - 读 latest.json.views（daily / daily_live / weekly_7d），不改动后端与共享协议；
 * - 抽签算法与 covey/core/report_motifs.py 逐位对齐（UTF-8 FNV-1a32 + mulberry32、近 10 次避重 + 同系列避重）；
 * - 文案筛选与填数与 covey/core/report_copy.py 同口径（四舍六入五成双、when 条件、降级隐藏项、日报日期称呼、中英数字空格）。
 */
import { MAX_SIGNATURE_LEN, fixedHalfEven, sanitizeSignature } from './usageReportStyle';

export type UsageReportV2Period = 'daily' | 'weekly_7d';
export type UsageReportV2ViewKey = 'daily' | 'daily_live' | 'weekly_7d';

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
}

export interface UsageReportV2DayPoint {
  date: string;
  weekday: string;
  hours: number;
  done: number;
  night: number;
  peak: number;
  weekend: boolean;
}

export interface UsageReportV2Series {
  hourly: readonly number[];
  days: readonly UsageReportV2DayPoint[];
  matrix: readonly (readonly number[])[];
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
  weights: Record<UsageReportV2Period, number>;
  variants: number;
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
  period: 'daily' | '7d';
  angle?: string;
  when: readonly CopyCond[];
  title: string;
  sub: string;
}

export interface V2ShareCaption {
  id: string;
  period: 'daily' | '7d';
  voice: string;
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
  recent: string[];
}

export const RECENT_MOTIF_LIMIT = 10;
export const MAX_CUSTOM_NAME_LEN = MAX_SIGNATURE_LEN;
export const CUSTOM_NAME_STORAGE_KEY = 'covey.usageReportV2.customName';
const RECENT_STORAGE_KEY = 'covey.usageReportV2.recentMotifs';
const OTHER_ENGINE = '其他引擎';
const DUAL_SHARE = 0.3;
const NIGHT_HOURS = 7;
const NOON = 12;
const PERIOD_OF: Record<'daily' | '7d', UsageReportV2Period> = { daily: 'daily', '7d': 'weekly_7d' };
const PLACEHOLDER_RE = /\{(\w+)\}/gu;
const DAY_WORD_RE = /今天|今日|昨天|昨日|昨晚/gu;
const DAY_WORDS: Record<'today' | 'yesterday' | 'earlier', Record<string, string>> = {
  today: { 昨天: '今天', 昨日: '今日' },
  yesterday: { 今天: '昨天', 今日: '昨日', 昨晚: '前一晚' },
  earlier: { 今天: '那天', 今日: '当日', 昨天: '那天', 昨日: '当日', 昨晚: '前一晚' },
};

function isRecord(v: unknown): v is Record<string, unknown> {
  return Boolean(v) && typeof v === 'object' && !Array.isArray(v);
}

function isV2View(v: unknown): v is UsageReportV2View {
  return isRecord(v)
    && v.v === 2
    && (v.period === 'daily' || v.period === 'weekly_7d')
    && isRecord(v.metrics)
    && isRecord(v.owner)
    && isRecord(v.series)
    && isRecord(v.draw)
    && isRecord(v.copy);
}

/** 从 GET /api/usage/report 返回对象中提取 v2 三期视图（不改动 shared 协议声明） */
export function extractV2Views(raw: unknown): UsageReportV2Views | null {
  if (!isRecord(raw) || !isRecord(raw.views)) return null;
  const { daily, daily_live, weekly_7d } = raw.views;
  if (!isV2View(daily) || !isV2View(daily_live) || !isV2View(weekly_7d)) return null;
  return { daily, daily_live, weekly_7d };
}

/** 首次打开默认落点：有工时优先展示日报收版，否则顺延今日实时或近 7 天周报 */
export function pickInitialV2Selection(views: UsageReportV2Views): V2InitialSelection {
  if (views.daily.metrics.hours > 0) return { tab: 'daily', live: false };
  if (views.daily_live.metrics.hours > 0) return { tab: 'daily', live: true };
  if (views.weekly_7d.metrics.hours > 0) return { tab: 'weekly_7d', live: false };
  return { tab: 'daily', live: false };
}

export function activeViewKey(tab: UsageReportV2Period, live: boolean): UsageReportV2ViewKey {
  if (tab === 'weekly_7d') return 'weekly_7d';
  return live ? 'daily_live' : 'daily';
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

function dottedDate(iso: string): string {
  return iso.slice(5).replace('-', '.');
}

export function spacedChinese(text: string): string {
  return text
    .replace(/([\u4e00-\u9fff]) +([\u4e00-\u9fff])/gu, '$1$2')
    .replace(/([\u4e00-\u9fff])([0-9A-Za-z])/gu, '$1 $2')
    .replace(/([0-9A-Za-z%])([\u4e00-\u9fff])/gu, '$1 $2');
}

function dayStampOf(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number);
  return Math.floor(Date.UTC(y || 1970, (m || 1) - 1, d || 1) / 86_400_000);
}

/** 推算日报相对生成时刻的日期称呼（today / yesterday / earlier），周报返回空串 */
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

/** 与 covey/core/report_copy.py facts_words 完全对齐 */
export function factsWordsV2(view: UsageReportV2View): V2FactsAndWords {
  const m = view.metrics;
  const hourly = Array.isArray(view.series.hourly) ? view.series.hourly : [];
  const hidden = new Set(Array.isArray(view.hidden) ? view.hidden : []);
  const tools = Array.isArray(m.tools) ? m.tools : [];
  const total = hourly.reduce((acc, v) => acc + v, 0);
  const dual = tools.length > 1
    && tools[1].share >= DUAL_SHARE
    && tools[0].name !== OTHER_ENGINE
    && tools[1].name !== OTHER_ENGINE;
  const weekly = view.period === 'weekly_7d';
  const nightCover = hourly.slice(0, NIGHT_HOURS).filter((h) => h > 0).length;
  const beforeNoonSum = hourly.slice(NIGHT_HOURS, NOON).reduce((acc, v) => acc + v, 0);
  const facts: Record<string, number | null> = {
    hours: m.hours,
    workdays: m.workdays,
    night_hours: m.night_hours,
    peak: m.peak,
    done: m.done,
    autonomy: m.ask_every,
    streak: m.streak,
    pass_num: m.pass_rate === null ? null : m.pass_rate * 100,
    best_hours: m.best_day.hours,
    dual_engine: dual ? 1 : 0,
    questions: m.questions,
    weekend_hours: m.weekend_hours,
    night_days: m.night_days,
    active_days: m.active_days,
    days: m.days,
    hot_hour: m.hot_hour,
    night_cover: nightCover,
    before_noon: total > 0 ? beforeNoonSum / total : null,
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
    best_day: weekly ? m.best_day.weekday : null,
    best_hours: weekly ? fmtOne(m.best_day.hours) : null,
    hot_window: hot === null ? null : `${String(hot).padStart(2, '0')}:00–${String(hot + 1).padStart(2, '0')}:00`,
    weekend_hours: fmtOne(m.weekend_hours),
    night_days: String(m.night_days),
    avg_day_hours: fmtOne(m.hours / Math.max(1, m.days)),
    date_short: dottedDate(view.until),
    range_short: `${dottedDate(view.since)}–${dottedDate(view.until)}`,
  };
  return { facts, words };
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
  entry: { period: 'daily' | '7d'; when: readonly CopyCond[] },
  texts: readonly string[],
  period: UsageReportV2Period,
  facts: Record<string, number | null>,
  words: Record<string, string | null>,
): boolean {
  if (PERIOD_OF[entry.period] !== period) return false;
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

/** 选出当前这一期可用且已填数的全部图上短句（有正经句子时不混入保底句） */
export function eligiblePosterLines(view: UsageReportV2View, bank: V2CopyBankData): UsageReportV2PosterCopy[] {
  const { facts, words } = factsWordsV2(view);
  const rel = dayRelationOf(view);
  const matched = bank.poster_templates
    .filter((entry) => entryFits(entry, [entry.title, entry.sub], view.period, facts, words))
    .sort((a, b) => a.id.localeCompare(b.id));
  const nonFallback = matched.filter((entry) => !isFallbackEntry(entry));
  const pool = nonFallback.length > 0 ? nonFallback : matched;
  return pool.map((entry) => ({
    id: entry.id,
    title: fillCopyV2(entry.title, words, rel),
    sub: fillCopyV2(entry.sub, words, rel),
  }));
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

/**
 * 网页端即时「换一张」：
 * - 用同源 FNV-1a32(owner_seed|period|date_key|nonce) + mulberry32 抽新母题、配色变体与图上短句；
 * - 避开最近 10 次抽过的母题，并避开眼前这张所属系列（和 core/report_motifs.py draw 完全同口径）。
 */
export function rerollCardLocally(
  view: UsageReportV2View,
  currentDraw: UsageReportV2Draw,
  currentPosterId: string | null,
  recentMotifs: readonly string[],
  catalog: MotifCatalogData,
  bank: V2CopyBankData,
): V2LocalReroll {
  const nextNonce = currentDraw.nonce + 1;
  const nextSeed = v2Seed(view.owner.seed, view.period, view.date_key, nextNonce);
  const rnd = mulberry32(nextSeed);

  const recentWithCurrent = pushRecentMotif(recentMotifs, currentDraw.motif);
  const recentSet = new Set(recentWithCurrent);
  const pool = catalog.motifs;
  const fresh = pool.filter((m) => !recentSet.has(m.id));
  const step1 = fresh.length > 0 ? fresh : [...pool];
  const apart = step1.filter((m) => m.series !== currentDraw.series);
  const candidates = apart.length > 0 ? apart : step1;

  const totalW = candidates.reduce((acc, m) => acc + (m.weights[view.period] ?? 1), 0);
  let left = rnd() * totalW;
  let chosen = candidates[candidates.length - 1];
  for (const m of candidates) {
    left -= m.weights[view.period] ?? 1;
    if (left < 0) {
      chosen = m;
      break;
    }
  }
  const variant = Math.min(Math.floor(rnd() * chosen.variants), Math.max(0, chosen.variants - 1));
  const seriesName = catalog.series.find((s) => s.id === chosen.series)?.name ?? '';

  const posters = eligiblePosterLines(view, bank);
  const otherPosters = posters.filter((p) => p.id !== currentPosterId);
  const posterPool = otherPosters.length > 0 ? otherPosters : posters;
  const poster = posterPool.length > 0
    ? posterPool[Math.min(Math.floor(rnd() * posterPool.length), posterPool.length - 1)]
    : view.copy.poster;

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
    recent: pushRecentMotif(recentWithCurrent, chosen.id),
  };
}

/** 按前端覆写（换一张 / 自定义名字 / 隐藏姓名）合成实际交给 CoveyReport.renderMotif 的视图对象 */
export function buildEffectiveV2View(
  base: UsageReportV2View,
  opts: {
    draw?: UsageReportV2Draw | null;
    poster?: UsageReportV2PosterCopy | null;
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
  return {
    ...base,
    owner: {
      ...base.owner,
      name: effectiveName,
      hidden: hide,
      seal: effectiveSeal,
    },
    draw: opts.draw ?? base.draw,
    copy: {
      ...base.copy,
      poster: opts.poster !== undefined ? opts.poster : base.copy.poster,
    },
  };
}

export function v2ReportFilename(view: UsageReportV2View, motifId: string): string {
  const periodWord = view.period === 'daily' ? '日报' : `近${view.metrics.days}天周报`;
  return `covey-用量战报-${periodWord}-${view.date_key}-${motifId}.png`;
}
