/**
 * Covey 2.0 聊天框高频提效套件纯逻辑（零 React / DOM 依赖，供组件与 Node 单测直接复用）：
 * - @ / # 三合一面板的键盘触发解析、候选组装（真实话题 / 运行中任务 / 长命令 / 真实产物与步骤文件）与 / 指令回显；
 * - 上下文用量解析（仅消费真实 token / window / 5 段细账，无数据时诚实降级不编假百分比）；
 * - 托管权限模式盾牌（映射到后端真实 5 档话题托管模式，读取问题卡真实自动推进态并写清拦截边界）。
 */
import {
  STATE_LOOK,
  type CheckpointEntity,
  type ContextBreakdownDto,
  type ProjectEntity,
  type QuestionEntity,
  type TimerEntity,
  type TopicEntity,
  type TurnEntity,
  type TurnStepEntity,
  type TurnUsageDto,
} from '@v2/shared';
import { extractNumericJobIdFromTurn } from '../runtime/onlineDetail';
import type { ReferenceAttachmentItem } from './composerAttachments';

// ── 1. @ / # 键盘触发器与替换 ──────────────────────────────────────────────────

export type TriPanelTab = 'at' | 'slash' | 'hash';

export interface ComposerTriggerMatch {
  readonly tab: TriPanelTab;
  readonly triggerChar: '@' | '/' | '#';
  readonly query: string;
  readonly start: number;
  readonly end: number;
}

const TRIGGER_TAB_MAP: Readonly<Record<'@' | '/' | '#', TriPanelTab>> = Object.freeze({
  '@': 'at',
  '/': 'slash',
  '#': 'hash',
});

/**
 * 在光标处检测是否处于 `@query`、`/query` 或 `#query` 快捷触发态：
 * - 触发符必须位于文本开头或空白字符之后（避免拦截邮箱、URL 与路径如 /mnt/a/b）；
 * - `/` 后再出现 `/` 不再触发斜杠指令，避免误拦路径输入。
 */
export function detectComposerTrigger(text: string, cursorPos: number): ComposerTriggerMatch | null {
  const safeCursor = Math.max(0, Math.min(text.length, Math.trunc(cursorPos)));
  const before = text.slice(0, safeCursor);
  let i = before.length - 1;
  while (i >= 0 && !/\s/u.test(before[i])) {
    i -= 1;
  }
  const start = i + 1;
  if (start >= before.length) return null;
  const ch = before[start];
  if (ch !== '@' && ch !== '/' && ch !== '#') return null;
  const query = before.slice(start + 1);
  if (ch === '/' && query.includes('/')) return null;
  return {
    tab: TRIGGER_TAB_MAP[ch],
    triggerChar: ch,
    query,
    start,
    end: safeCursor,
  };
}

export function applyTriggerInsertion(
  text: string,
  trigger: ComposerTriggerMatch | null,
  replacement: string,
): { readonly nextText: string; readonly nextCursor: number } {
  if (!trigger) {
    const sep = text.length > 0 && !/\s$/u.test(text) ? ' ' : '';
    const nextText = `${text}${sep}${replacement}`;
    return { nextText, nextCursor: nextText.length };
  }
  const head = text.slice(0, trigger.start);
  const tail = text.slice(trigger.end);
  const nextText = `${head}${replacement}${tail}`;
  return { nextText, nextCursor: head.length + replacement.length };
}

const DIRECT_STOP_RE = /^\/(?:stop|停止|停)$/iu;

/** 判断用户是否直接输入了精确的 /stop（或 /停止、/停），以便在普通话题拦截并走真实 stop 写操作。 */
export function isDirectStopCommand(text: string): boolean {
  return DIRECT_STOP_RE.test(text.trim());
}

// ── 2. / 快捷指令与实时生效值回显 ─────────────────────────────────────────────

export type SlashCommandId = 'effort' | 'model' | 'harness' | 'stop';

export interface SlashCommandItem {
  readonly id: SlashCommandId;
  readonly command: string;
  readonly title: string;
  readonly description: string;
  readonly currentValue: string;
  readonly valueTone: 'neutral' | 'brand' | 'warn' | 'ok';
  readonly disabled?: boolean;
}

export interface SlashCommandContext {
  readonly effortValue: string;
  readonly effortIsPreview: boolean;
  readonly modelValue: string;
  readonly modelIsPreview: boolean;
  readonly harnessValue: string;
  readonly harnessIsPreview: boolean;
  readonly hasRunning: boolean;
  readonly isStopping: boolean;
  readonly canStop: boolean;
  readonly runningJobId: string;
}

export function buildSlashCommands(
  ctx: SlashCommandContext,
  query = '',
): readonly SlashCommandItem[] {
  const stopValue = ctx.hasRunning
    ? ctx.isStopping
      ? '正在停'
      : ctx.runningJobId
        ? `在做 #${ctx.runningJobId}`
        : '在做'
    : '空闲';

  const all: SlashCommandItem[] = [
    {
      id: 'effort',
      command: '/effort',
      title: '/effort',
      description: '调整或查看思考强度档位',
      currentValue: ctx.effortIsPreview ? `预览 · ${ctx.effortValue}` : ctx.effortValue,
      valueTone: ctx.effortIsPreview ? 'warn' : 'neutral',
    },
    {
      id: 'model',
      command: '/model',
      title: '/model',
      description: '查看本话题运行过的模型与切换入口',
      currentValue: ctx.modelIsPreview ? `预览 · ${ctx.modelValue}` : ctx.modelValue,
      valueTone: ctx.modelIsPreview ? 'warn' : 'neutral',
    },
    {
      id: 'harness',
      command: '/harness',
      title: '/harness',
      description: '查看执行器与账号健康状态',
      currentValue: ctx.harnessIsPreview ? `预览 · ${ctx.harnessValue}` : ctx.harnessValue,
      valueTone: ctx.harnessIsPreview ? 'warn' : 'neutral',
    },
    {
      id: 'stop',
      command: '/stop',
      title: '/stop',
      description: ctx.hasRunning
        ? ctx.isStopping
          ? '当前任务正在停止中'
          : ctx.canStop
            ? '立即停止当前正在运行的任务'
            : '当前运行任务尚无有效任务号，暂不可停止'
        : '当前没有运行中的任务可停止',
      currentValue: stopValue,
      valueTone: ctx.hasRunning ? (ctx.isStopping ? 'warn' : 'brand') : 'neutral',
      disabled: !ctx.hasRunning || !ctx.canStop || ctx.isStopping,
    },
  ];

  const kw = query.trim().toLowerCase().replace(/^\/+/u, '');
  if (!kw) return all;
  return all.filter(
    (item) =>
      item.id.includes(kw) ||
      item.command.toLowerCase().includes(kw) ||
      item.description.toLowerCase().includes(kw) ||
      item.currentValue.toLowerCase().includes(kw),
  );
}

// ── 3. @ 引用候选（仅消费真实已加载话题、运行中任务、长命令与专项） ──────────

export type AtCandidateKind = 'run' | 'timer' | 'topic' | 'project';

export interface AtCandidateItem {
  readonly id: string;
  readonly kind: AtCandidateKind;
  readonly group: string;
  readonly badge: string;
  readonly title: string;
  readonly subtitle: string;
  readonly tag: string;
  readonly insertText: string;
}

const ACTIVE_RUN_SET = new Set(['running', 'queued', 'waiting_workspace', 'cancel_requested']);

export function buildAtCandidates(params: {
  currentTopicId: string;
  topics: readonly TopicEntity[];
  activeRuns: readonly TurnEntity[];
  checkpoints: readonly CheckpointEntity[];
  timers: readonly TimerEntity[];
  projects: readonly ProjectEntity[];
  query?: string;
}): readonly AtCandidateItem[] {
  const kw = (params.query ?? '').trim().toLowerCase();
  const topicById = new Map<string, TopicEntity>();
  for (const t of params.topics) topicById.set(t.id, t);
  const cpByJobKey = new Map<string, CheckpointEntity>();
  for (const cp of params.checkpoints) cpByJobKey.set(cp.job_key, cp);

  const items: AtCandidateItem[] = [];

  // 1) 运行中任务（真实 active_runs）
  for (const run of params.activeRuns) {
    if (!ACTIVE_RUN_SET.has(run.status)) continue;
    const topic = topicById.get(run.topic_id);
    const numJob = extractNumericJobIdFromTurn(run);
    const tLabel = topic?.number ? `T${topic.number}` : '';
    const stage = run.live_state?.label?.trim() || cpByJobKey.get(run.job_key)?.phase?.trim() || '';
    const title = topic?.title?.trim() || (tLabel || run.topic_id || '运行中任务');
    const tag =
      run.status === 'cancel_requested'
        ? '正在停'
        : run.status === 'queued' || run.status === 'waiting_workspace'
          ? '排队'
          : '在做';
    const subParts = [tLabel, numJob ? `任务 #${numJob}` : '', stage].filter(Boolean);
    const insertText = tLabel
      ? numJob
        ? `@${tLabel}（任务 #${numJob}） `
        : `@${tLabel} `
      : numJob
        ? `@任务 #${numJob} `
        : `@${title} `;

    items.push({
      id: `run:${run.id}`,
      kind: 'run',
      group: '运行中任务',
      badge: numJob ? `#${numJob}` : '在做',
      title,
      subtitle: subParts.join(' · ') || '当前正在运行',
      tag,
      insertText,
    });
  }

  // 2) 长命令与回看（真实 timers，无数据时不出现）
  for (const timer of params.timers) {
    const kindLabel = timer.kind === 'bg' ? '长命令' : timer.kind === 'revisit' ? '回看' : '周期';
    items.push({
      id: `timer:${timer.id}`,
      kind: 'timer',
      group: '后台长命令与回看',
      badge: timer.kind === 'bg' ? '>_ ' : '时',
      title: timer.title || timer.id,
      subtitle: `${kindLabel} · ${timer.status || '运行中'}`,
      tag: kindLabel,
      insertText: `@${timer.title || timer.id} `,
    });
  }

  // 3) 当前已加载话题（真实 topics，当前话题排在首位）
  const sortedTopics = [...params.topics]
    .filter((t) => !t.retired)
    .sort((a, b) => {
      if (a.id === params.currentTopicId) return -1;
      if (b.id === params.currentTopicId) return 1;
      return (b.updated_at || 0) - (a.updated_at || 0);
    });

  for (const t of sortedTopics) {
    const tBadge = t.number ? `T${t.number}` : '话题';
    const toneWord = STATE_LOOK[t.tone]?.word ?? '空闲';
    const isCur = t.id === params.currentTopicId;
    items.push({
      id: `topic:${t.id}`,
      kind: 'topic',
      group: '已加载话题',
      badge: tBadge,
      title: t.title || (t.number ? `T${t.number}` : t.id),
      subtitle: t.summary?.trim() || (isCur ? '当前正在查看的话题' : `状态：${toneWord}`),
      tag: isCur ? '当前' : toneWord,
      insertText: t.number ? `@T${t.number} ` : `@${t.title || t.id} `,
    });
  }

  // 4) 所在专项（真实 projects，无数据时不出现）
  for (const p of params.projects) {
    if (p.status === 'archived') continue;
    const sub =
      p.running_count > 0 || p.pending_count > 0
        ? `在做 ${p.running_count} · 等你 ${p.pending_count}`
        : p.mode === 'group'
          ? '分组'
          : '专项';
    items.push({
      id: `project:${p.id}`,
      kind: 'project',
      group: '专项与分组',
      badge: p.mode === 'group' ? '组' : '专',
      title: p.title || p.id,
      subtitle: sub,
      tag: p.mode === 'group' ? '分组' : '专项',
      insertText: `@专项「${p.title || p.id}」 `,
    });
  }

  if (!kw) return items.slice(0, 32);
  return items
    .filter(
      (it) =>
        it.badge.toLowerCase().includes(kw) ||
        it.title.toLowerCase().includes(kw) ||
        it.subtitle.toLowerCase().includes(kw) ||
        it.tag.toLowerCase().includes(kw) ||
        it.insertText.toLowerCase().includes(kw),
    )
    .slice(0, 32);
}


// ── 4. # 产物与变更候选（仅采集本话题真实产物、提交、关联仓库与步骤文件） ────

export type HashCandidateKind = 'artifact' | 'commit' | 'repo' | 'file';

export interface HashCandidateItem {
  readonly id: string;
  readonly kind: HashCandidateKind;
  readonly group: string;
  readonly badge: string;
  readonly title: string;
  readonly subtitle: string;
  readonly tag: string;
  readonly textToken: string;
}

const REL_FILE_TOKEN_RE = /(?:^|[\s(`"'：:（])((?:[A-Za-z0-9_.-]+\/)+[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,10})(?=$|[\s)`"',;：:）])/gu;

function basenameOf(raw: string): string {
  const clean = raw.trim().replace(/\\/gu, '/').replace(/\/+$/u, '');
  const idx = clean.lastIndexOf('/');
  return idx >= 0 ? clean.slice(idx + 1) : clean;
}

function sanitizeDisplayPath(raw: string): string {
  const clean = raw.trim().replace(/\\/gu, '/');
  if (!clean) return '';
  // 若为本机绝对路径，仅保留文件名，避免向消息或界面泄漏绝对目录
  if (clean.startsWith('/') || /^[A-Za-z]:\//u.test(clean)) {
    return basenameOf(clean);
  }
  return clean;
}

function extractStepPaths(step: TurnStepEntity): readonly string[] {
  const payload = step.payload && typeof step.payload === 'object' ? step.payload : {};
  const found: string[] = [];
  for (const field of ['path', 'file', 'file_path'] as const) {
    const val = payload[field];
    if (typeof val === 'string' && val.trim()) {
      const display = sanitizeDisplayPath(val);
      if (display) found.push(display);
    }
  }
  for (const field of ['title', 'detail'] as const) {
    const val = payload[field];
    if (typeof val !== 'string' || !val.trim()) continue;
    for (const match of val.matchAll(REL_FILE_TOKEN_RE)) {
      const token = match[1]?.trim();
      if (token && !token.startsWith('http://') && !token.startsWith('https://')) {
        found.push(token);
      }
    }
  }
  return found;
}

export function buildHashCandidates(params: {
  topic: TopicEntity | null | undefined;
  turns: readonly TurnEntity[];
  checkpoints: readonly CheckpointEntity[];
  turnSteps: readonly TurnStepEntity[];
  query?: string;
}): readonly HashCandidateItem[] {
  const kw = (params.query ?? '').trim().toLowerCase().replace(/^#+/u, '');
  const items: HashCandidateItem[] = [];
  const seen = new Set<string>();

  const pushUnique = (item: HashCandidateItem): void => {
    if (seen.has(item.id)) return;
    seen.add(item.id);
    items.push(item);
  };

  // 1) 真实轮次产物与交付提交（按最新轮次倒序）
  for (let i = params.turns.length - 1; i >= 0; i -= 1) {
    const turn = params.turns[i];
    const numJob = extractNumericJobIdFromTurn(turn);
    const jobLabel = numJob ? `任务 #${numJob}` : '本话题轮次';

    for (const art of turn.artifacts ?? []) {
      const name = sanitizeDisplayPath(art.name || art.path || '');
      if (!name) continue;
      const key = `artifact:${art.key || name}`;
      const sizeText =
        typeof art.size === 'number' && Number.isFinite(art.size) && art.size > 0
          ? ` · ${art.size < 1024 ? `${art.size} B` : `${Math.round((art.size / 1024) * 10) / 10} KB`}`
          : '';
      pushUnique({
        id: key,
        kind: 'artifact',
        group: '本话题产物',
        badge: '产',
        title: name,
        subtitle: `${jobLabel}${sizeText}`,
        tag: '产物',
        textToken: `[引用产物：${name}（${jobLabel}）]`,
      });
    }

    const rawCommit = turn.delivery?.commit?.trim() ?? '';
    if (rawCommit) {
      const shortSha = rawCommit.slice(0, 8);
      const extra = [turn.delivery?.deployed, turn.delivery?.verified].filter(Boolean).join(' · ');
      pushUnique({
        id: `commit:${shortSha}`,
        kind: 'commit',
        group: '代码提交与交付',
        badge: '提交',
        title: shortSha,
        subtitle: extra ? `${jobLabel} · ${extra}` : `${jobLabel} 交付提交`,
        tag: '提交',
        textToken: `[引用提交：${shortSha}（${jobLabel}）]`,
      });
    }
  }

  // 2) 检查点产物（checkpoint.artifacts）
  for (let i = params.checkpoints.length - 1; i >= 0; i -= 1) {
    const cp = params.checkpoints[i];
    for (const rawArt of cp.artifacts ?? []) {
      const name = sanitizeDisplayPath(rawArt);
      if (!name) continue;
      pushUnique({
        id: `artifact:${name}`,
        kind: 'artifact',
        group: '本话题产物',
        badge: '产',
        title: name,
        subtitle: cp.phase ? `检查点 · ${cp.phase}` : '检查点登记产物',
        tag: '产物',
        textToken: `[引用产物：${name}]`,
      });
    }
  }

  // 3) 真实关联仓库（topic.repos）
  for (const repo of params.topic?.repos ?? []) {
    const name = repo.name?.trim();
    if (!name) continue;
    const subParts = [repo.branch ? `分支 ${repo.branch}` : '', repo.mode || ''].filter(Boolean);
    pushUnique({
      id: `repo:${name}`,
      kind: 'repo',
      group: '关联仓库',
      badge: '仓',
      title: name,
      subtitle: subParts.join(' · ') || '本话题关联仓库',
      tag: '仓库',
      textToken: `[引用仓库：${name}${repo.branch ? `（${repo.branch}）` : ''}]`,
    });
  }

  // 4) 本话题已加载执行步骤中的真实文件路径（turn_steps）
  for (let i = params.turnSteps.length - 1; i >= 0; i -= 1) {
    const step = params.turnSteps[i];
    const paths = extractStepPaths(step);
    for (const relPath of paths) {
      const payload = step.payload && typeof step.payload === 'object' ? step.payload : {};
      const stepLabel =
        typeof payload.title === 'string' && payload.title.trim()
          ? payload.title.trim()
          : `步骤 #${step.step_seq}`;
      pushUnique({
        id: `file:${relPath}`,
        kind: 'file',
        group: '步骤涉及文件',
        badge: '文',
        title: relPath,
        subtitle: stepLabel,
        tag: step.status === 'failed' ? '出错' : '文件',
        textToken: `[引用文件：${relPath}]`,
      });
    }
  }

  if (!kw) return items.slice(0, 32);
  return items
    .filter(
      (it) =>
        it.title.toLowerCase().includes(kw) ||
        it.subtitle.toLowerCase().includes(kw) ||
        it.tag.toLowerCase().includes(kw) ||
        it.group.toLowerCase().includes(kw),
    )
    .slice(0, 32);
}

export function hashCandidateToAttachment(item: HashCandidateItem): ReferenceAttachmentItem {
  return {
    id: `ref:${item.id}`,
    kind: 'ref',
    refKind: item.kind,
    key: item.id,
    label: item.title,
    detail: item.subtitle,
    textToken: item.textToken,
  };
}

// ── 5. 上下文用量与 /compact（零假百分比，严格映射后端 5 段真实桶） ───────────

export interface ContextBucketMeta {
  readonly key: string;
  readonly label: string;
  readonly colorVar: string;
}

/** 对齐 covey/core/context_breakdown.py 的真实 5 段细账桶。 */
export const CONTEXT_BUCKETS: readonly ContextBucketMeta[] = Object.freeze([
  { key: 'tools', label: '工具与命令输出', colorVar: '--v2-ctx-tools' },
  { key: 'chat', label: '对话与附件', colorVar: '--v2-ctx-chat' },
  { key: 'system', label: '系统提示词', colorVar: '--v2-ctx-system' },
  { key: 'rules', label: '系统规则与记忆', colorVar: '--v2-ctx-rules' },
  { key: 'thinking', label: '思考过程', colorVar: '--v2-ctx-thinking' },
]);

const BUCKET_META_MAP = new Map<string, ContextBucketMeta>(
  CONTEXT_BUCKETS.map((b) => [b.key, b]),
);

export interface ResolvedContextSegment {
  readonly key: string;
  readonly label: string;
  readonly colorVar: string;
  readonly tokens: number;
  readonly pct: number;
  readonly residual?: boolean;
}

export interface ContextUsageView {
  readonly state: 'full' | 'used_only' | 'unavailable';
  readonly used: number | null;
  readonly limit: number | null;
  readonly pct: number | null;
  readonly tone: 'normal' | 'warn' | 'err';
  readonly barLabel: string;
  readonly headerText: string;
  readonly breakdownEstimated: boolean;
  readonly segments: readonly ResolvedContextSegment[];
  readonly latestUsage: TurnUsageDto | null;
  readonly compactions: number | null;
  readonly turnCount: number;
}

export function formatTokenCount(tokens: number): string {
  if (!Number.isFinite(tokens) || tokens < 0) return '0';
  if (tokens < 1000) return String(Math.round(tokens));
  if (tokens < 1_000_000) {
    const k = tokens / 1000;
    return `${k >= 100 ? Math.round(k) : Math.round(k * 10) / 10}k`;
  }
  const m = tokens / 1_000_000;
  return `${Math.round(m * 100) / 100}M`;
}

function posNum(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) && v > 0 ? v : null;
}

function normalizeBreakdown(raw: ContextBreakdownDto | null | undefined): {
  estimated: boolean;
  segments: readonly ResolvedContextSegment[];
} {
  if (!raw || !Array.isArray(raw.items) || raw.items.length === 0) {
    return { estimated: false, segments: [] };
  }
  const segments: ResolvedContextSegment[] = [];
  for (const item of raw.items) {
    if (!item || typeof item.key !== 'string') continue;
    const tokens = typeof item.tokens === 'number' && Number.isFinite(item.tokens) && item.tokens >= 0 ? item.tokens : 0;
    const pct = typeof item.pct === 'number' && Number.isFinite(item.pct) && item.pct >= 0 ? Math.min(100, Math.round(item.pct)) : 0;
    if (tokens === 0 && pct === 0) continue;
    const meta = BUCKET_META_MAP.get(item.key);
    segments.push({
      key: item.key,
      label: meta?.label ?? item.key,
      colorVar: meta?.colorVar ?? '--v2-ctx-system',
      tokens,
      pct,
      residual: item.residual,
    });
  }
  return { estimated: Boolean(raw.estimated), segments };
}

/**
 * 从真实 topic.session 与 turns 解析上下文用量：
 * - 已用量与上限严格取自同一来源（优先 topic.session，其次同一轮次的 context/context_tokens+context_window），
 *   绝不跨轮拼接避免换模型后比例算错；后端未上报时不编造任何百分比。
 */
export function resolveContextUsage(
  topic: TopicEntity | null | undefined,
  turns: readonly TurnEntity[],
): ContextUsageView {
  let used: number | null = posNum(topic?.session?.tokens);
  let limit: number | null = used !== null ? posNum(topic?.session?.window) : null;
  let rawBreakdown: ContextBreakdownDto | null | undefined =
    used !== null ? topic?.session?.breakdown : undefined;
  let latestUsage: TurnUsageDto | null = null;
  const compactions =
    typeof topic?.session?.compactions === 'number' &&
    Number.isFinite(topic.session.compactions) &&
    topic.session.compactions >= 0
      ? Math.trunc(topic.session.compactions)
      : null;

  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const t = turns[i];
    if (!latestUsage && t.usage && (posNum(t.usage.total) || posNum(t.usage.input) || posNum(t.usage.output))) {
      latestUsage = t.usage;
    }
    if (used === null) {
      const turnUsed = posNum(t.context?.used) ?? posNum(t.context_tokens);
      if (turnUsed !== null) {
        used = turnUsed;
        limit = posNum(t.context?.limit) ?? posNum(t.context_window);
        rawBreakdown = t.context_breakdown;
      }
    }
    if (used !== null && latestUsage) break;
  }

  const { estimated, segments } = normalizeBreakdown(rawBreakdown);

  if (used !== null && limit !== null) {
    const pct = Math.min(100, Math.max(0, Math.round((used / limit) * 100)));
    const tone: ContextUsageView['tone'] = pct >= 95 ? 'err' : pct >= 80 ? 'warn' : 'normal';
    return {
      state: 'full',
      used,
      limit,
      pct,
      tone,
      barLabel: `${pct}%`,
      headerText: `${formatTokenCount(used)} / ${formatTokenCount(limit)} (${pct}%)`,
      breakdownEstimated: estimated,
      segments,
      latestUsage,
      compactions,
      turnCount: turns.length,
    };
  }

  if (used !== null) {
    return {
      state: 'used_only',
      used,
      limit: null,
      pct: null,
      tone: 'normal',
      barLabel: formatTokenCount(used),
      headerText: `${formatTokenCount(used)}（上限未上报）`,
      breakdownEstimated: estimated,
      segments,
      latestUsage,
      compactions,
      turnCount: turns.length,
    };
  }

  return {
    state: 'unavailable',
    used: null,
    limit: null,
    pct: null,
    tone: 'normal',
    barLabel: '上下文',
    headerText: '暂未上报',
    breakdownEstimated: false,
    segments: [],
    latestUsage,
    compactions,
    turnCount: turns.length,
  };
}

// ── 6. 托管权限模式盾牌（严格对齐后端真实 5 档话题托管模式与拦截边界） ────────

export type AutonomyModeKey = 'inherit' | 'manual' | 'light' | 'standard' | 'trust';

export interface AutonomyModeSpec {
  readonly id: AutonomyModeKey;
  readonly shortLabel: string;
  readonly title: string;
  readonly summary: string;
  readonly allows: string;
  readonly blocks: string;
  readonly tone: 'neutral' | 'muted' | 'brand' | 'ok' | 'warn';
}

/** 对齐 covey/core/autonomy_scope.py 与 covey/core/butler_settings.py 的真实 5 档模式。 */
export const AUTONOMY_MODES: readonly AutonomyModeSpec[] = Object.freeze([
  {
    id: 'inherit',
    shortLabel: '跟随',
    title: '跟随全局或专项',
    summary: '沿用全局或所在专项的托管时段与默认档位',
    allows: '未开启托管时段时全部问题卡均等待你本人点选',
    blocks: '五类高危（部署、删除、花钱、对外发送、占机器）、授权审批与密钥一律拦截',
    tone: 'neutral',
  },
  {
    id: 'manual',
    shortLabel: '停托',
    title: '停托（严格手动）',
    summary: '本话题关闭自动推进，所有问题卡都等你本人确认',
    allows: '仅你本人提交后话题才继续，绝不替你点选推荐项',
    blocks: '拦截全部无人值守自动推进，包括普通单选与夜间免打扰时段',
    tone: 'muted',
  },
  {
    id: 'light',
    shortLabel: '轻度',
    title: '轻度托管',
    summary: '仅在托管时段内等待 15 分钟后最多自动推进 1 张单题常规单选卡',
    allows: '仅放行单题、带唯一推荐项且标明允许自动推进的常规单选',
    blocks: '拦截多题卡、卡住才问、五类高危、合入主干/推远端、授权与密钥',
    tone: 'brand',
  },
  {
    id: 'standard',
    shortLabel: '标准',
    title: '标准托管',
    summary: '托管时段内等待 10 分钟后每段最多自动推进 2 张单题常规单选卡',
    allows: '放行常规读写与单题推荐单选，遇卡住或多题仍停下等你',
    blocks: '拦截多题卡、卡住才问、五类高危、合入主干/推远端、授权与密钥',
    tone: 'ok',
  },
  {
    id: 'trust',
    shortLabel: '信任',
    title: '信任托管（需二次确认）',
    summary: '等待 5 分钟、每段最多 5 张，连续自动推进满 4 小时自动熔断',
    allows: '可放行 2–4 题常规卡与有安全退路的卡住题（仅限开启的托管窗内）',
    blocks: '五类高危、用户明说自定、合入主干/推远端、授权审批与密钥仍硬拦截',
    tone: 'warn',
  },
]);

const AUTONOMY_MODE_MAP = new Map<AutonomyModeKey, AutonomyModeSpec>(
  AUTONOMY_MODES.map((m) => [m.id, m]),
);

export function isAutonomyModeKey(raw: unknown): raw is AutonomyModeKey {
  return typeof raw === 'string' && AUTONOMY_MODE_MAP.has(raw as AutonomyModeKey);
}

export function getAutonomyModeSpec(mode: AutonomyModeKey): AutonomyModeSpec {
  return AUTONOMY_MODE_MAP.get(mode) ?? AUTONOMY_MODES[0];
}

const AUTONOMY_WORDS_MAP: Readonly<Record<string, AutonomyModeKey>> = Object.freeze({
  跟随: 'inherit',
  跟随全局: 'inherit',
  跟随专项: 'inherit',
  停托: 'manual',
  手动: 'manual',
  严格手动: 'manual',
  轻度: 'light',
  轻度托管: 'light',
  标准: 'standard',
  标准托管: 'standard',
  信任: 'trust',
  信任托管: 'trust',
});

function parseAutonomyMode(raw: unknown): AutonomyModeKey | null {
  if (typeof raw !== 'string') return null;
  const clean = raw.trim();
  if (!clean) return null;
  const lower = clean.toLowerCase();
  if (isAutonomyModeKey(lower)) return lower;
  return AUTONOMY_WORDS_MAP[clean] ?? null;
}

export interface TopicAutonomyView {
  readonly realMode: AutonomyModeKey | null;
  readonly questionMode: AutonomyModeKey | null;
  readonly displayMode: AutonomyModeKey | null;
  readonly spec: AutonomyModeSpec | null;
  readonly tone: AutonomyModeSpec['tone'];
  readonly shortLabel: string;
  readonly ariaLabel: string;
  readonly tooltip: string;
  readonly subtrayLabel: string;
  readonly isPreview: boolean;
  readonly source: 'topic' | 'question' | 'unreported';
  readonly statusSummary: string;
  readonly custodyNote: string | null;
  readonly holdableQuestion: QuestionEntity | null;
}

/**
 * 解析本话题真实托管状态：
 * 1) 优先读 topic.autonomy（兼容旧同步协议字符串与对象 { mode }）及 topic.effective_autonomy（兼容 level/mode/from/words/why/label）；
 * 2) 话题未下发时，若当前待答问题卡附带 auto_advance_level，仅标明「本卡按XX推进」，绝不冒充话题已生效档位；
 * 3) 均无数据时诚实归为「暂未上报」（realMode=null），绝不假显示「跟随」；点选任意档位仅做本页预览并明确标示。
 */
export function resolveTopicAutonomyView(
  topic: TopicEntity | null | undefined,
  questions: readonly QuestionEntity[],
  previewMode: AutonomyModeKey | null,
): TopicAutonomyView {
  const openQuestions = questions.filter((q) => q.status === 'open');
  const holdableQuestion =
    openQuestions.find((q) => q.auto_advance_holdable === true) ?? null;
  const activeAutoQuestion =
    openQuestions.find(
      (q) =>
        parseAutonomyMode(q.auto_advance_level) !== null || Boolean(q.auto_advance_label?.trim()),
    ) ?? null;

  let realMode: AutonomyModeKey | null = null;
  let questionMode: AutonomyModeKey | null = null;
  let source: TopicAutonomyView['source'] = 'unreported';
  let statusSummary =
    '直连服务暂未下发本话题的托管档位，无法确认当前是跟随、停托还是托管；查看或修改请前往旧页面';

  const rawOwn =
    typeof topic?.autonomy === 'string'
      ? topic.autonomy
      : topic?.autonomy && typeof topic.autonomy === 'object'
        ? topic.autonomy.mode
        : null;
  const ownMode = parseAutonomyMode(rawOwn);
  const eff = topic?.effective_autonomy;
  let effMode =
    parseAutonomyMode(eff?.level) ??
    parseAutonomyMode(eff?.mode) ??
    parseAutonomyMode(eff?.words);
  // 后端 autonomy_scope.view() 在本话题或所在专项明确停托时返回 level='' + explicit=true + from='topic'|'project'
  if (
    effMode === null &&
    eff?.explicit === true &&
    (!eff.level || !eff.level.trim()) &&
    (eff.from === 'topic' || eff.from === 'project')
  ) {
    effMode = 'manual';
  }
  const effText =
    eff?.why?.trim() || eff?.label?.trim() || eff?.words?.trim() || '';

  if (ownMode !== null) {
    realMode = ownMode === 'inherit' && effMode !== null && effMode !== 'inherit' ? effMode : ownMode;
    source = 'topic';
    statusSummary = effText || `本话题设置：${getAutonomyModeSpec(realMode).title}`;
  } else if (effMode !== null) {
    realMode = effMode;
    source = 'topic';
    statusSummary = effText || `当前生效：${getAutonomyModeSpec(effMode).title}`;
  } else if (activeAutoQuestion) {
    source = 'question';
    questionMode =
      parseAutonomyMode(activeAutoQuestion.auto_advance_level) ??
      parseAutonomyMode(activeAutoQuestion.auto_advance_label);
    const qSpec = questionMode ? getAutonomyModeSpec(questionMode) : null;
    const qHint =
      activeAutoQuestion.auto_advance_hint?.trim() ||
      activeAutoQuestion.auto_advance_label?.trim() ||
      '';
    statusSummary = qSpec
      ? `直连服务暂未下发话题托管档位；上方问题卡当前按「${qSpec.title}」推进${qHint ? `（${qHint}）` : ''}`
      : qHint || '直连服务暂未下发话题托管档位；上方问题卡处于自动推进窗口';
  }

  const baseMode: AutonomyModeKey | null = source === 'topic' ? realMode : questionMode;
  const isPreview = previewMode !== null && (source !== 'topic' || previewMode !== realMode);
  const displayMode: AutonomyModeKey | null = isPreview ? previewMode : baseMode;
  const spec: AutonomyModeSpec | null = displayMode ? getAutonomyModeSpec(displayMode) : null;
  const tone: AutonomyModeSpec['tone'] = spec ? spec.tone : 'muted';

  let shortLabel: string;
  let ariaLabel: string;
  let tooltip: string;
  let subtrayLabel: string;

  if (isPreview && spec) {
    shortLabel = spec.shortLabel;
    ariaLabel = `托管权限模式：${spec.title}（预览）`;
    tooltip = `托管权限：${spec.title}（仅本页预览，未生效）`;
    subtrayLabel = `${spec.shortLabel}（预览）`;
  } else if (source === 'topic' && spec) {
    shortLabel = spec.shortLabel;
    ariaLabel = `托管权限模式：${spec.title}`;
    tooltip = `托管权限：${spec.title}`;
    subtrayLabel = spec.shortLabel;
  } else if (source === 'question' && questionMode) {
    const qShort = getAutonomyModeSpec(questionMode).shortLabel;
    shortLabel = `本卡按${qShort}推进`;
    ariaLabel = `托管权限模式：话题暂未上报，本卡按${qShort}推进`;
    tooltip = `托管权限：话题档位暂未上报（上方问题卡按${qShort}推进）`;
    subtrayLabel = `本卡按${qShort}推进`;
  } else {
    shortLabel = '暂未上报';
    ariaLabel = '托管权限模式：暂未上报';
    tooltip = '托管权限：暂未上报（点开可查看 5 档拦截边界）';
    subtrayLabel = '暂未上报';
  }

  const custodyNote =
    topic?.custody === 'lead'
      ? '本话题当前由专项负责人跟进；你直接发话后会转为由你亲自跟进'
      : null;

  return {
    realMode,
    questionMode,
    displayMode,
    spec,
    tone,
    shortLabel,
    ariaLabel,
    tooltip,
    subtrayLabel,
    isPreview,
    source,
    statusSummary,
    custodyNote,
    holdableQuestion,
  };
}
