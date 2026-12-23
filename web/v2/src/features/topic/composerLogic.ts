/**
 * Covey 2.0 聊天框纯逻辑与状态适配器（零 React / DOM 依赖，供组件与 Node 单测直接复用）：
 * - 5 档温感思考强度定义与档位裁剪；
 * - Harness 账号状态适配器与本话题已观测模型收集（不猜 Harness、不写死模型表、不写本地缓存）；
 * - Covey 三态运行动作栏纯状态机（含提示条单停止钮 showStripStop）；
 * - 「停并重改」收件进度与轮次状态判定纯函数。
 */
import type { AccountEntity, PageOpEntity, TurnEntity } from '@v2/shared';

export type EffortLevelKey = 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export interface EffortLevelSpec {
  readonly index: number;
  readonly key: EffortLevelKey;
  readonly label: string;
  readonly pct: number;
  readonly hint: string;
}

export const EFFORT_LEVELS: readonly EffortLevelSpec[] = Object.freeze([
  {
    index: 0,
    key: 'low',
    label: '低',
    pct: 14,
    hint: '轻量直答 · 响应最快，适合改错字与简单问答',
  },
  {
    index: 1,
    key: 'medium',
    label: '中',
    pct: 34,
    hint: '常规推理 · 平衡速度与质量，适合日常单文件小改',
  },
  {
    index: 2,
    key: 'high',
    label: '高',
    pct: 54,
    hint: '标准深思 · 适合需求分析、单模块重构与测试排查',
  },
  {
    index: 3,
    key: 'xhigh',
    label: '超高',
    pct: 74,
    hint: '深度多步推理 · 适合架构改造、复杂排障与跨文件设计',
  },
  {
    index: 4,
    key: 'max',
    label: '极高',
    pct: 98,
    hint: '极限预算 · 适合疑难根因定位与高风险方案复核',
  },
]);

export type HarnessAvailability = 'available' | 'degraded' | 'offline' | 'fallback';

export interface ComposerModelOption {
  readonly id: string;
  readonly name: string;
  readonly group: string;
  readonly tag: string;
}

export interface ComposerHarnessOption {
  readonly id: string;
  readonly name: string;
  readonly icon: string;
  readonly badgeVar: string;
  readonly availability: HarnessAvailability;
  readonly gatewaySummary: string;
  readonly source: 'live' | 'fallback';
}

export interface ComposerCatalogState {
  readonly harnesses: readonly ComposerHarnessOption[];
  readonly observedModels: readonly ComposerModelOption[];
  readonly latestObservedModel: ComposerModelOption | null;
  readonly hasLiveAccounts: boolean;
  readonly availableCount: number;
}

interface CoreHarnessMeta {
  readonly id: string;
  readonly name: string;
  readonly icon: string;
  readonly badgeVar: string;
}

const CORE_HARNESS_META: readonly CoreHarnessMeta[] = Object.freeze([
  { id: 'agy', name: 'Antigravity', icon: 'A', badgeVar: '--v2-harness-agy' },
  { id: 'claude', name: 'Claude Code', icon: 'C', badgeVar: '--v2-harness-claude' },
  { id: 'codex', name: 'Codex', icon: 'X', badgeVar: '--v2-harness-codex' },
]);

const EXTRA_HARNESS_META: Readonly<Record<string, { name: string; icon: string }>> = Object.freeze({
  dsh: { name: 'DeepSeek Harness', icon: 'D' },
  acp: { name: 'ACP Agent', icon: 'P' },
});

const AVAILABLE_STATUSES = new Set(['ok', 'ready', 'active', 'available', 'online', 'healthy']);
const OFFLINE_STATUSES = new Set([
  'offline',
  'error',
  'failed',
  'disabled',
  'expired',
  'unavailable',
  'stopped',
  'exhausted',
]);

export function normalizeHarnessId(raw: string | null | undefined): string {
  const clean = (raw ?? '').trim().toLowerCase();
  if (!clean) return '';
  if (clean === 'antigravity') return 'agy';
  if (clean === 'claude-code' || clean === 'claude_code') return 'claude';
  return clean;
}

export function classifyAccountStatus(status: string | null | undefined): HarnessAvailability {
  const s = (status ?? '').trim().toLowerCase();
  if (!s) return 'fallback';
  if (AVAILABLE_STATUSES.has(s)) return 'available';
  if (OFFLINE_STATUSES.has(s)) return 'offline';
  return 'degraded';
}

export function availabilityLabel(availability: HarnessAvailability): string {
  if (availability === 'available') return '可用';
  if (availability === 'degraded') return '受限';
  if (availability === 'offline') return '离线';
  return '未连实时状态';
}

function formatProviderName(provider: string): string {
  const clean = provider.trim();
  if (!clean) return '';
  const low = clean.toLowerCase();
  if (low === 'google') return 'Google';
  if (low === 'anthropic') return 'Anthropic';
  if (low === 'openai') return 'OpenAI';
  return clean;
}

function summarizeHarnessAccounts(items: readonly AccountEntity[]): {
  availability: HarnessAvailability;
  gatewaySummary: string;
} {
  let hasAvailable = false;
  let hasDegraded = false;
  let hasOffline = false;
  const parts: string[] = [];
  const seen = new Set<string>();

  for (const acc of items) {
    const cls = classifyAccountStatus(acc.status);
    if (cls === 'available') hasAvailable = true;
    else if (cls === 'degraded') hasDegraded = true;
    else if (cls === 'offline') hasOffline = true;

    const provider = formatProviderName(acc.provider ?? '');
    const label = (acc.label ?? '').trim();
    const piece =
      provider && label
        ? label.toLowerCase().includes(provider.toLowerCase())
          ? label
          : `${provider} · ${label}`
        : label || provider || acc.id;

    if (piece && !seen.has(piece)) {
      seen.add(piece);
      parts.push(piece);
    }
  }

  const availability: HarnessAvailability = hasAvailable
    ? 'available'
    : hasDegraded
      ? 'degraded'
      : hasOffline
        ? 'offline'
        : 'fallback';

  const MAX_PARTS = 2;
  const summary =
    parts.length === 0
      ? '已连账号，暂无额度信息'
      : parts.length <= MAX_PARTS
        ? parts.join(' / ')
        : `${parts.slice(0, MAX_PARTS).join(' / ')} 等 ${parts.length} 个账号`;

  return { availability, gatewaySummary: summary };
}

/** 将思考强度下标裁剪至允许范围（0 .. supportedLevels - 1）。 */
export function clampEffortIndex(index: number, supportedLevels: number): number {
  const maxAllowed = Math.max(0, Math.min(EFFORT_LEVELS.length, Math.trunc(supportedLevels)) - 1);
  const safeIdx = Number.isFinite(index) ? Math.trunc(index) : 0;
  return Math.max(0, Math.min(maxAllowed, safeIdx));
}

export function getEffortSpec(index: number): EffortLevelSpec {
  const clamped = clampEffortIndex(index, EFFORT_LEVELS.length);
  return EFFORT_LEVELS[clamped];
}

/** 模型品牌标准大小写映射（与旧工作台 modelName.ts 保持一致）。 */
export const MODEL_BRAND_NAMES: Readonly<Record<string, string>> = Object.freeze({
  deepseek: 'DeepSeek',
  openai: 'OpenAI',
  glm: 'GLM',
  qwen: 'Qwen',
  kimi: 'Kimi',
  minimax: 'MiniMax',
});

const HAS_CJK_RE = /[\u4e00-\u9fff]/u;
const CONTEXT_BRACKET_RE = /\[[^\]]*\]$/u;
const REASONING_SUFFIX_RE =
  /[-_]reasoning(?:[-_](?:none|minimal|low|medium|high|xhigh|max|ultra|ultracode))?$/iu;
const GPT_COMPACT_RE = /^gpt(\d)(\d?)$/u;
const OPENAI_O_SERIES_RE = /^o\d+$/u;
const OPENAI_O_VARIANTS: ReadonlySet<string> = new Set(['mini', 'pro', 'preview']);
const BRAND_ATTACHED_VER_RE = /^(deepseek|glm|qwen|kimi|minimax)(\d+(?:\.\d+)?)$/u;
const SHORT_ALNUM_CODE_RE = /^[a-z]{1,2}\d+(?:\.\d+)?$/u;

function stripProviderPrefix(modelId: string): string {
  const parts = modelId.split(/[/:]/u);
  const tail = parts[parts.length - 1]?.trim();
  return tail || modelId;
}

export function formatObservedModelName(rawId: string): string {
  const trimmed = rawId.trim();
  if (!trimmed || HAS_CJK_RE.test(trimmed)) return trimmed;

  const routeTail = stripProviderPrefix(trimmed);
  const noBracket = routeTail.replace(CONTEXT_BRACKET_RE, '').trim();
  const base = noBracket.replace(REASONING_SUFFIX_RE, '').trim();
  if (!base) return trimmed;

  const tokens = base.split(/[\s_-]+/u).filter(Boolean);
  if (tokens.length === 0) return trimmed;
  if (tokens[0].toLowerCase() === 'ali' && tokens.length > 1) {
    tokens.shift();
  }

  const out: string[] = [];
  for (let i = 0; i < tokens.length; i += 1) {
    const part = tokens[i];
    const low = part.toLowerCase();

    // OpenAI o 系列推理模型（如 o3-mini、o4-mini、o1-pro）保留小写 o 与连字符写法
    if (OPENAI_O_SERIES_RE.test(low)) {
      const nextLow = tokens[i + 1]?.toLowerCase() ?? '';
      if (OPENAI_O_VARIANTS.has(nextLow)) {
        out.push(`${low}-${nextLow}`);
        i += 1;
      } else {
        out.push(low);
      }
      continue;
    }

    // 合并形如 "4", "6" 或 "5", "10" 的相邻主次版本号（如 claude-opus-4-6 → Claude Opus 4.6），不吞 6 位日期后缀
    if (
      /^\d{1,2}$/u.test(part) &&
      out.length > 0 &&
      /^(?:GPT-)?\d{1,2}$/u.test(out[out.length - 1])
    ) {
      out[out.length - 1] = `${out[out.length - 1]}.${part}`;
      continue;
    }

    const gptCompact = GPT_COMPACT_RE.exec(low);
    if (gptCompact) {
      out.push(`GPT-${gptCompact[1]}${gptCompact[2] ? `.${gptCompact[2]}` : ''}`);
      continue;
    }

    if (out.length > 0 && out[out.length - 1] === 'GPT' && /^\d/u.test(part)) {
      out[out.length - 1] = `GPT-${part}`;
      continue;
    }

    if (low === 'gpt') {
      out.push('GPT');
      continue;
    }

    if (MODEL_BRAND_NAMES[low]) {
      out.push(MODEL_BRAND_NAMES[low]);
      continue;
    }

    const brandAttached = BRAND_ATTACHED_VER_RE.exec(low);
    if (brandAttached) {
      out.push(`${MODEL_BRAND_NAMES[brandAttached[1]]}${brandAttached[2]}`);
      continue;
    }

    if (SHORT_ALNUM_CODE_RE.test(low)) {
      out.push(low.toUpperCase());
      continue;
    }

    if (/^\d/u.test(part)) {
      out.push(part);
    } else {
      out.push(part.charAt(0).toUpperCase() + part.slice(1));
    }
  }
  return out.join(' ') || trimmed;
}

/** 从本话题轮次收集全部去重后的真实观测模型（按最近使用倒序排列）。 */
export function collectObservedModels(turns: readonly TurnEntity[]): readonly ComposerModelOption[] {
  const out: ComposerModelOption[] = [];
  const seen = new Set<string>();
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const raw = typeof turns[i]?.model === 'string' ? turns[i].model!.trim() : '';
    if (!raw || seen.has(raw)) continue;
    seen.add(raw);
    out.push({
      id: raw,
      name: formatObservedModelName(raw),
      group: '本话题已运行',
      tag: out.length === 0 ? '最近' : '',
    });
  }
  return out;
}

/** 读取本话题最近一条携带非空 model 的真实观测模型 ID。 */
export function resolveLatestObservedModel(turns: readonly TurnEntity[]): string | null {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const raw = turns[i]?.model;
    if (typeof raw === 'string' && raw.trim()) {
      return raw.trim();
    }
  }
  return null;
}

/**
 * 构建聊天框目录状态：
 * - Harness 列表优先聚合实时 AccountEntity，无实时账号时诚实标为未连实时账号；
 * - 模型列表只收录本话题真实观测到的模型，不写死过时模型表，也不从模型名猜 Harness。
 */
export function buildComposerCatalog(
  accounts: readonly AccountEntity[],
  turns: readonly TurnEntity[],
): ComposerCatalogState {
  const accountsByHarness = new Map<string, AccountEntity[]>();
  for (const acc of accounts) {
    const hid = normalizeHarnessId(acc.harness);
    if (!hid) continue;
    const bucket = accountsByHarness.get(hid) ?? [];
    bucket.push(acc);
    accountsByHarness.set(hid, bucket);
  }

  const harnesses: ComposerHarnessOption[] = [];
  const covered = new Set<string>();

  for (const meta of CORE_HARNESS_META) {
    covered.add(meta.id);
    const liveList = accountsByHarness.get(meta.id) ?? [];
    if (liveList.length > 0) {
      const sum = summarizeHarnessAccounts(liveList);
      harnesses.push({
        id: meta.id,
        name: meta.name,
        icon: meta.icon,
        badgeVar: meta.badgeVar,
        availability: sum.availability,
        gatewaySummary: sum.gatewaySummary,
        source: 'live',
      });
    } else {
      harnesses.push({
        id: meta.id,
        name: meta.name,
        icon: meta.icon,
        badgeVar: meta.badgeVar,
        availability: 'fallback',
        gatewaySummary: '未连实时账号，暂无额度信息',
        source: 'fallback',
      });
    }
  }

  for (const [hid, liveList] of accountsByHarness.entries()) {
    if (covered.has(hid)) continue;
    const meta = EXTRA_HARNESS_META[hid];
    const name = meta?.name ?? hid.toUpperCase();
    const icon = meta?.icon ?? (name.charAt(0).toUpperCase() || 'H');
    const sum = summarizeHarnessAccounts(liveList);
    harnesses.push({
      id: hid,
      name,
      icon,
      badgeVar: '--v2-harness-other',
      availability: sum.availability,
      gatewaySummary: sum.gatewaySummary,
      source: 'live',
    });
  }

  const observedModels = collectObservedModels(turns);
  const hasLiveAccounts = harnesses.some((h) => h.source === 'live');
  const availableCount = harnesses.filter((h) => h.availability === 'available').length;

  return {
    harnesses,
    observedModels,
    latestObservedModel: observedModels[0] ?? null,
    hasLiveAccounts,
    availableCount,
  };
}

export function filterHarnesses(
  harnesses: readonly ComposerHarnessOption[],
  query: string,
): readonly ComposerHarnessOption[] {
  const kw = query.trim().toLowerCase();
  if (!kw) return harnesses;
  return harnesses.filter(
    (h) =>
      h.name.toLowerCase().includes(kw) ||
      h.id.toLowerCase().includes(kw) ||
      h.gatewaySummary.toLowerCase().includes(kw),
  );
}

export interface GroupedModels {
  readonly group: string;
  readonly items: readonly ComposerModelOption[];
}

export function filterAndGroupModels(
  models: readonly ComposerModelOption[],
  query: string,
): readonly GroupedModels[] {
  const kw = query.trim().toLowerCase();
  const filtered = kw
    ? models.filter(
        (m) =>
          m.name.toLowerCase().includes(kw) ||
          m.id.toLowerCase().includes(kw) ||
          m.group.toLowerCase().includes(kw) ||
          m.tag.toLowerCase().includes(kw),
      )
    : models;

  const groups: GroupedModels[] = [];
  const byName = new Map<string, ComposerModelOption[]>();
  for (const m of filtered) {
    let list = byName.get(m.group);
    if (!list) {
      list = [];
      byName.set(m.group, list);
      groups.push({ group: m.group, items: list });
    }
    list.push(m);
  }
  return groups;
}

// ── Covey 三态运行栏纯状态机 ──────────────────────────────────────────────────

export type ComposerRunMode = 'idle' | 'running_empty' | 'running_draft';

export interface ComposerActionInput {
  readonly hasRunning: boolean;
  readonly isStopping: boolean;
  readonly hasDraft: boolean;
  readonly sending: boolean;
  readonly canStop: boolean;
  readonly canStopAndRecall: boolean;
}

export interface ComposerActionState {
  readonly mode: ComposerRunMode;
  readonly showRunStrip: boolean;
  readonly showStripStop: boolean;
  readonly stripStopDisabled: boolean;
  readonly showSend: boolean;
  readonly sendDisabled: boolean;
  readonly sendActionKind: 'normal' | 'steer' | 'queue';
  readonly showQueue: boolean;
  readonly queueDisabled: boolean;
  readonly showStop: boolean;
  readonly stopDisabled: boolean;
  readonly showStopRecall: boolean;
  readonly stopRecallDisabled: boolean;
}

/**
 * 统一决定桌面端与手机端聊天框提示条和动作钮的可见性与可用性：
 * - 空草稿运行态：仅在右下角保留单个 ■ 停止钮，提示条不放重复停止钮；
 * - 有草稿运行态：右下角显示排队+补充，提示条放单个停止钮（桌面与手机一致），能否点只看 canStop。
 */
export function resolveComposerActionState(input: ComposerActionInput): ComposerActionState {
  if (!input.hasRunning) {
    return {
      mode: 'idle',
      showRunStrip: false,
      showStripStop: false,
      stripStopDisabled: true,
      showSend: true,
      sendDisabled: input.sending || !input.hasDraft,
      sendActionKind: 'normal',
      showQueue: false,
      queueDisabled: true,
      showStop: false,
      stopDisabled: true,
      showStopRecall: false,
      stopRecallDisabled: true,
    };
  }

  if (!input.hasDraft) {
    const showRecall = input.canStopAndRecall && !input.isStopping;
    return {
      mode: 'running_empty',
      showRunStrip: true,
      showStripStop: false,
      stripStopDisabled: true,
      showSend: false,
      sendDisabled: true,
      sendActionKind: 'normal',
      showQueue: false,
      queueDisabled: true,
      showStop: true,
      stopDisabled: !input.canStop || input.isStopping,
      showStopRecall: showRecall,
      stopRecallDisabled: !showRecall || input.sending,
    };
  }

  const sendAsQueue = input.isStopping;
  return {
    mode: 'running_draft',
    showRunStrip: true,
    showStripStop: true,
    stripStopDisabled: !input.canStop || input.isStopping,
    showSend: true,
    sendDisabled: input.sending,
    sendActionKind: sendAsQueue ? 'queue' : 'steer',
    showQueue: !sendAsQueue,
    queueDisabled: input.sending,
    showStop: false,
    stopDisabled: true,
    showStopRecall: false,
    stopRecallDisabled: true,
  };
}

export function resolveComposerPlaceholder(params: {
  hasRunning: boolean;
  isStopping: boolean;
  openQuestionCount: number;
  compact?: boolean;
}): string {
  if (params.compact) {
    if (params.hasRunning) {
      return params.isStopping ? '正在停止，输入将排到下一轮…' : '输入补充说明，将并入当前轮…';
    }
    if (params.openQuestionCount > 0) {
      return '请优先回上方问题卡，或点此输入…';
    }
    return '输入发给 Covey 的话…';
  }
  if (params.hasRunning) {
    if (params.isStopping) {
      return '正在停止当前轮，输入内容将排到下一轮…';
    }
    return '补充说明，Covey 将在本轮看到…（⌘Enter 排到下一轮）';
  }
  if (params.openQuestionCount > 0) {
    return '优先在上方问题卡作答；如确需补充发话可在此输入…';
  }
  return '输入发给 Covey 的话（Enter 发送，Shift+Enter 换行）…';
}

export function resolveRunningStripText(params: {
  runningJobId: string;
  isStopping: boolean;
  stageLabel?: string | null;
}): string {
  const jobTag = params.runningJobId ? ` #${params.runningJobId}` : '';
  if (params.isStopping) {
    return `正在停止任务${jobTag}… 此时发话将排到下一轮`;
  }
  const stage = params.stageLabel?.trim();
  if (stage) {
    return `Covey 正在执行${jobTag} · ${stage}`;
  }
  return `Covey 正在执行${jobTag}… 直接发话补充进当前轮，⌘Enter 排到下一轮`;
}

// ── 「停并重改」收件进度与回填判定 ────────────────────────────────────────────

export interface PendingStopRecall {
  readonly originTopicId: string;
  readonly turnId: string;
  readonly jobId: string;
  readonly jobKey: string;
  readonly opId: string | null;
  readonly text: string;
}

export type StopRecallDecision =
  | { readonly outcome: 'pending' }
  | { readonly outcome: 'restore'; readonly notice: string }
  | {
      readonly outcome: 'abort';
      readonly tone: 'info' | 'warning' | 'error';
      readonly notice: string;
    };

/** 判断某个运行任务是否仍有在途或已办成的停止收件记录（accepted / running / done）。 */
export function hasActiveStopPageOp(
  pageOps: readonly PageOpEntity[],
  targetJobId: string,
): boolean {
  const cleanId = targetJobId.trim();
  if (!cleanId) return false;
  for (const op of pageOps) {
    if (op.kind !== 'stop') continue;
    if (op.state !== 'accepted' && op.state !== 'running' && op.state !== 'done') continue;
    const payloadTarget = op.payload?.target_job_id;
    if (payloadTarget !== undefined && payloadTarget !== null && String(payloadTarget).trim() === cleanId) {
      return true;
    }
  }
  return false;
}

/**
 * 判定待回填的「停并重改」是否已出明确结局：
 * - 收件记录落为 failed / expired / uncertain 时绝不回填，并说明原因；
 * - 收件记录 done 或对应轮次已变为 cancelled（非补充合并）才回填原话；
 * - 轮次已自行结束（done / failed / interrupted）时不回填并收口。
 */
export function evaluateStopRecallOutcome(
  pageOp: PageOpEntity | undefined,
  turn: TurnEntity | undefined,
): StopRecallDecision {
  if (pageOp) {
    if (pageOp.state === 'failed') {
      const reason = (pageOp.message || '').trim();
      return {
        outcome: 'abort',
        tone: 'error',
        notice: reason ? `停止未办成（${reason}），原话暂未放回输入框` : '停止未办成，原话暂未放回输入框',
      };
    }
    if (pageOp.state === 'expired') {
      return {
        outcome: 'abort',
        tone: 'warning',
        notice: '停止请求已超时作废，原话暂未放回输入框',
      };
    }
    if (pageOp.state === 'uncertain') {
      return {
        outcome: 'abort',
        tone: 'warning',
        notice: '停止结果尚不确定，为避免重复发送，原话暂未放回输入框',
      };
    }
    if (pageOp.state === 'done') {
      return {
        outcome: 'restore',
        notice: '停止已送到，原话已放回输入框',
      };
    }
  }

  if (turn) {
    const hasMerged =
      turn.merged_into_job_id !== null &&
      turn.merged_into_job_id !== undefined &&
      String(turn.merged_into_job_id).trim() !== '';
    if (turn.status === 'cancelled' && !hasMerged) {
      return {
        outcome: 'restore',
        notice: '当前任务已停止，原话已放回输入框',
      };
    }
    if (turn.status === 'done' || turn.status === 'failed' || turn.status === 'interrupted') {
      return {
        outcome: 'abort',
        tone: 'info',
        notice: '这一轮已经结束，原话未放回输入框',
      };
    }
  }

  return { outcome: 'pending' };
}

/** 将停下后回填的原话并入目标话题草稿（原草稿非空时置前保留，不丢用户新打的字）。 */
export function mergeRecalledText(currentDraft: string, recalledText: string): string {
  const cleanRecall = recalledText.trim();
  if (!cleanRecall) return currentDraft;
  if (!currentDraft.trim()) return cleanRecall;
  if (currentDraft.includes(cleanRecall)) return currentDraft;
  return `${cleanRecall}\n${currentDraft}`;
}
