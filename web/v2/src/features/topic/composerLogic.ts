/**
 * Covey 2.0 聊天框纯逻辑与状态适配器（零 React / DOM 依赖，供组件与 Node 单测直接复用）：
 * - 5 档温感思考强度定义与档位裁剪；
 * - Harness / 模型 / 网关额度状态适配器：优先读取 EntityStore 的实时 AccountEntity 与本话题已观测轮次模型，
 *   直连配置写接口接入前提供清晰、诚实的参考目录与本地预览状态，不伪造服务端写库成功；
 * - Covey 三态运行动作栏纯状态机（空闲 / 运行无草稿停并重改+停止 / 运行有草稿排队+补充）。
 */
import type { AccountEntity, TurnEntity } from '@v2/shared';

export type EffortLevelKey = 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export interface EffortLevelSpec {
  readonly index: number;
  readonly key: EffortLevelKey;
  readonly label: string;
  readonly pct: number;
  readonly hint: string;
  readonly thumbVar: string;
}

export const EFFORT_LEVELS: readonly EffortLevelSpec[] = Object.freeze([
  {
    index: 0,
    key: 'low',
    label: '低',
    pct: 14,
    hint: '轻量直答 · 响应最快，适合改错字与简单问答',
    thumbVar: '--v2-eff-low-thumb',
  },
  {
    index: 1,
    key: 'medium',
    label: '中',
    pct: 34,
    hint: '常规推理 · 平衡速度与质量，适合日常单文件小改',
    thumbVar: '--v2-eff-med-thumb',
  },
  {
    index: 2,
    key: 'high',
    label: '高',
    pct: 54,
    hint: '标准深思 · 适合需求分析、单模块重构与测试排查',
    thumbVar: '--v2-eff-high-thumb',
  },
  {
    index: 3,
    key: 'xhigh',
    label: '超高',
    pct: 74,
    hint: '深度多步推理 · 适合架构改造、复杂排障与跨文件设计',
    thumbVar: '--v2-eff-xhigh-thumb',
  },
  {
    index: 4,
    key: 'max',
    label: '极高',
    pct: 98,
    hint: '极限预算 · 适合疑难根因定位与高风险方案复核',
    thumbVar: '--v2-eff-max-thumb',
  },
]);

export const CAPABILITY_DOT_VARS: readonly string[] = Object.freeze([
  '--v2-eff-low-thumb',
  '--v2-eff-med-thumb',
  '--v2-eff-high-thumb',
  '--v2-eff-xhigh-thumb',
  '--v2-eff-max-thumb',
]);

export type HarnessAvailability = 'available' | 'degraded' | 'offline' | 'fallback';

export interface ComposerModelOption {
  readonly id: string;
  readonly name: string;
  readonly group: string;
  readonly tag: string;
  readonly supportedLevels: number;
  readonly defaultEffortIdx: number;
  readonly observed?: boolean;
}

export interface ComposerHarnessOption {
  readonly id: string;
  readonly name: string;
  readonly icon: string;
  readonly badgeVar: string;
  readonly availability: HarnessAvailability;
  readonly gatewaySummary: string;
  readonly accountCount: number;
  readonly source: 'live' | 'reference';
  readonly models: readonly ComposerModelOption[];
}

export interface ComposerCatalogState {
  readonly harnesses: readonly ComposerHarnessOption[];
  readonly hasLiveAccounts: boolean;
  readonly availableCount: number;
  readonly configWriteConnected: boolean;
  readonly observedModelId: string | null;
  readonly initialHarnessId: string;
  readonly initialModelId: string;
  readonly initialEffortIdx: number;
}

interface CoreHarnessSeed {
  readonly id: string;
  readonly name: string;
  readonly icon: string;
  readonly badgeVar: string;
  readonly fallbackSummary: string;
  readonly models: readonly ComposerModelOption[];
}

const CORE_HARNESS_SEEDS: readonly CoreHarnessSeed[] = Object.freeze([
  {
    id: 'agy',
    name: 'Antigravity',
    icon: 'A',
    badgeVar: '--v2-harness-agy',
    fallbackSummary: 'Google 登录 · 待接入实时额度快照',
    models: [
      {
        id: 'gemini-4-neon-261118',
        name: 'Gemini 4 Neon',
        group: '主力推理',
        tag: '默认',
        supportedLevels: 5,
        defaultEffortIdx: 3,
      },
      {
        id: 'gemini-4-carbon',
        name: 'Gemini 4 Carbon',
        group: '主力推理',
        tag: '代码',
        supportedLevels: 4,
        defaultEffortIdx: 2,
      },
      {
        id: 'gemini-3-flash',
        name: 'Gemini 3 Flash',
        group: '快速轻量',
        tag: '快',
        supportedLevels: 3,
        defaultEffortIdx: 1,
      },
    ],
  },
  {
    id: 'claude',
    name: 'Claude Code',
    icon: 'C',
    badgeVar: '--v2-harness-claude',
    fallbackSummary: 'Anthropic 直连 · 待接入实时额度快照',
    models: [
      {
        id: 'claude-opus-4-6',
        name: 'Claude Opus 4.6',
        group: '主力推理',
        tag: '默认',
        supportedLevels: 5,
        defaultEffortIdx: 3,
      },
      {
        id: 'claude-sonnet-4-6',
        name: 'Claude Sonnet 4.6',
        group: '主力推理',
        tag: '均衡',
        supportedLevels: 4,
        defaultEffortIdx: 2,
      },
      {
        id: 'claude-haiku-4-5',
        name: 'Claude Haiku 4.5',
        group: '快速轻量',
        tag: '快',
        supportedLevels: 2,
        defaultEffortIdx: 0,
      },
    ],
  },
  {
    id: 'codex',
    name: 'Codex',
    icon: 'X',
    badgeVar: '--v2-harness-codex',
    fallbackSummary: 'OpenAI App-Server · 待接入实时额度快照',
    models: [
      {
        id: 'gpt-5.4-codex',
        name: 'GPT-5.4 Codex',
        group: '主力推理',
        tag: '默认',
        supportedLevels: 5,
        defaultEffortIdx: 3,
      },
      {
        id: 'gpt-5.3-codex',
        name: 'GPT-5.3 Codex',
        group: '主力推理',
        tag: '稳健',
        supportedLevels: 4,
        defaultEffortIdx: 2,
      },
      {
        id: 'gpt-5.3-mini',
        name: 'GPT-5.3 Mini',
        group: '快速轻量',
        tag: '快',
        supportedLevels: 3,
        defaultEffortIdx: 1,
      },
    ],
  },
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
      ? '已连接账号 · 暂无额度摘要'
      : parts.length <= MAX_PARTS
        ? parts.join(' / ')
        : `${parts.slice(0, MAX_PARTS).join(' / ')} 等 ${parts.length} 个账号`;

  return { availability, gatewaySummary: summary };
}

/** 将思考强度下标裁剪至当前模型支持的档位范围（0 .. supportedLevels - 1）。 */
export function clampEffortIndex(index: number, supportedLevels: number): number {
  const maxAllowed = Math.max(0, Math.min(EFFORT_LEVELS.length, Math.trunc(supportedLevels)) - 1);
  const safeIdx = Number.isFinite(index) ? Math.trunc(index) : 0;
  return Math.max(0, Math.min(maxAllowed, safeIdx));
}

export function getEffortSpec(index: number): EffortLevelSpec {
  const clamped = clampEffortIndex(index, EFFORT_LEVELS.length);
  return EFFORT_LEVELS[clamped];
}

/** 从话题轮次列表中读取最近一条携带非空 model 的观测模型 ID。 */
export function resolveLatestObservedModel(turns: readonly TurnEntity[]): string | null {
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    const raw = turns[i]?.model;
    if (typeof raw === 'string' && raw.trim()) {
      return raw.trim();
    }
  }
  return null;
}

function stripProviderPrefix(modelId: string): string {
  const idx = modelId.lastIndexOf('/');
  return idx >= 0 && idx + 1 < modelId.length ? modelId.slice(idx + 1) : modelId;
}

function inferHarnessFromModelId(modelId: string): string | null {
  const low = modelId.toLowerCase();
  if (low.includes('claude') || low.includes('opus') || low.includes('sonnet') || low.includes('haiku')) {
    return 'claude';
  }
  if (low.includes('gemini') || low.includes('agy')) {
    return 'agy';
  }
  if (low.includes('gpt') || low.includes('codex') || /\bo[134]\b/u.test(low)) {
    return 'codex';
  }
  if (low.includes('deepseek')) {
    return 'dsh';
  }
  return null;
}

function prettyModelDisplayName(rawId: string): string {
  const base = stripProviderPrefix(rawId);
  return base
    .split(/[-_]+/u)
    .filter(Boolean)
    .map((part) => {
      const low = part.toLowerCase();
      if (low === 'gpt') return 'GPT';
      if (/^\d/u.test(part)) return part;
      return part.charAt(0).toUpperCase() + part.slice(1);
    })
    .join(' ');
}

/**
 * 构建聊天框 Harness / 模型目录状态：
 * - 有实时 AccountEntity 时按 Harness 聚合可用状态与网关额度摘要；
 * - 无实时账号快照时诚实标为 reference 降级态，不伪造额度；
 * - 若当前话题轮次已观测到模型 ID，自动对齐选中并在缺省目录里补录观测条目。
 */
export function buildComposerCatalog(
  accounts: readonly AccountEntity[],
  observedModel?: string | null,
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

  for (const seed of CORE_HARNESS_SEEDS) {
    covered.add(seed.id);
    const liveList = accountsByHarness.get(seed.id) ?? [];
    if (liveList.length > 0) {
      const sum = summarizeHarnessAccounts(liveList);
      harnesses.push({
        id: seed.id,
        name: seed.name,
        icon: seed.icon,
        badgeVar: seed.badgeVar,
        availability: sum.availability,
        gatewaySummary: sum.gatewaySummary,
        accountCount: liveList.length,
        source: 'live',
        models: seed.models.slice(),
      });
    } else {
      harnesses.push({
        id: seed.id,
        name: seed.name,
        icon: seed.icon,
        badgeVar: seed.badgeVar,
        availability: 'fallback',
        gatewaySummary: seed.fallbackSummary,
        accountCount: 0,
        source: 'reference',
        models: seed.models.slice(),
      });
    }
  }

  // 收录实时账号里出现的其他扩展或自定义 Harness，不丢任何后端上报的执行器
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
      accountCount: liveList.length,
      source: 'live',
      models: [
        {
          id: `${hid}-default`,
          name: `${name} 默认模型`,
          group: '主力推理',
          tag: '默认',
          supportedLevels: 4,
          defaultEffortIdx: 2,
        },
      ],
    });
  }

  const cleanObserved = typeof observedModel === 'string' && observedModel.trim() ? observedModel.trim() : null;
  let initialHarnessId =
    harnesses.find((h) => h.availability === 'available')?.id ?? harnesses[0]?.id ?? 'agy';
  let initialModelId =
    harnesses.find((h) => h.id === initialHarnessId)?.models[0]?.id ?? 'gemini-4-neon-261118';
  let initialEffortIdx =
    harnesses.find((h) => h.id === initialHarnessId)?.models[0]?.defaultEffortIdx ?? 3;

  if (cleanObserved) {
    const obsLow = cleanObserved.toLowerCase();
    const obsBareLow = stripProviderPrefix(cleanObserved).toLowerCase();
    let matched = false;
    for (const h of harnesses) {
      const hit = h.models.find(
        (m) =>
          m.id.toLowerCase() === obsLow ||
          m.id.toLowerCase() === obsBareLow ||
          m.name.toLowerCase() === obsLow,
      );
      if (hit) {
        initialHarnessId = h.id;
        initialModelId = hit.id;
        initialEffortIdx = hit.defaultEffortIdx;
        matched = true;
        break;
      }
    }

    if (!matched) {
      const guessedHid = inferHarnessFromModelId(cleanObserved);
      const targetIdx = harnesses.findIndex((h) => h.id === guessedHid);
      const resolvedIdx = targetIdx >= 0 ? targetIdx : 0;
      const targetHarness = harnesses[resolvedIdx];
      if (targetHarness) {
        const observedOption: ComposerModelOption = {
          id: cleanObserved,
          name: prettyModelDisplayName(cleanObserved),
          group: '本话题已观测',
          tag: '当前',
          supportedLevels: 5,
          defaultEffortIdx: 3,
          observed: true,
        };
        harnesses[resolvedIdx] = {
          ...targetHarness,
          models: [observedOption, ...targetHarness.models],
        };
        initialHarnessId = targetHarness.id;
        initialModelId = observedOption.id;
        initialEffortIdx = observedOption.defaultEffortIdx;
      }
    }
  }

  const hasLiveAccounts = harnesses.some((h) => h.source === 'live');
  const availableCount = harnesses.filter((h) => h.availability === 'available').length;

  return {
    harnesses,
    hasLiveAccounts,
    availableCount,
    // 当前第一步直连协议仅开放 say/stop/recover/answer，配置切换与目录刷新直连写入待后续批次接入
    configWriteConnected: false,
    observedModelId: cleanObserved,
    initialHarnessId,
    initialModelId,
    initialEffortIdx,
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

/** 统一决定桌面端与手机端聊天框右侧动作按钮组的可见性与语义。 */
export function resolveComposerActionState(input: ComposerActionInput): ComposerActionState {
  if (!input.hasRunning) {
    return {
      mode: 'idle',
      showRunStrip: false,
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
  harnessName: string;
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
    return `补充说明，${params.harnessName} 将在本轮看到…（⌘Enter 排到下一轮）`;
  }
  if (params.openQuestionCount > 0) {
    return '优先在上方问题卡作答；如确需补充发话可在此输入…';
  }
  return '输入发给 Covey 的话（Enter 发送，Shift+Enter 换行）…';
}

export function resolveRunningStripText(params: {
  harnessName: string;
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
    return `${params.harnessName} 正在执行${jobTag} · ${stage}`;
  }
  return `${params.harnessName} 正在执行${jobTag}… 直接发话补充进当前轮，⌘Enter 排到下一轮`;
}

// ── 本地预览偏好读写（仅本机浏览器预览，绝不冒充服务端持久化） ─────────────────

export interface ComposerPreviewPrefs {
  readonly harnessId?: string;
  readonly modelId?: string;
  readonly effortIdx?: number;
  readonly fast?: boolean;
  readonly pinnedHarnessId?: string;
  readonly pinnedModelId?: string;
}

export interface StorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
}

const PREFS_KEY_PREFIX = 'covey.v2.composer.preview.v1:';

function getDefaultStorage(): StorageLike | null {
  try {
    if (typeof globalThis !== 'undefined' && 'localStorage' in globalThis) {
      return globalThis.localStorage;
    }
  } catch {
    return null;
  }
  return null;
}

export function loadComposerPreviewPrefs(
  topicId: string,
  storage: StorageLike | null = getDefaultStorage(),
): ComposerPreviewPrefs | null {
  if (!topicId.trim() || !storage) return null;
  try {
    const raw = storage.getItem(`${PREFS_KEY_PREFIX}${topicId}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const obj = parsed as Record<string, unknown>;
    const out: {
      harnessId?: string;
      modelId?: string;
      effortIdx?: number;
      fast?: boolean;
      pinnedHarnessId?: string;
      pinnedModelId?: string;
    } = {};
    if (typeof obj.harnessId === 'string' && obj.harnessId.trim()) {
      out.harnessId = obj.harnessId.trim();
    }
    if (typeof obj.modelId === 'string' && obj.modelId.trim()) {
      out.modelId = obj.modelId.trim();
    }
    if (
      typeof obj.effortIdx === 'number' &&
      Number.isInteger(obj.effortIdx) &&
      obj.effortIdx >= 0 &&
      obj.effortIdx < EFFORT_LEVELS.length
    ) {
      out.effortIdx = obj.effortIdx;
    }
    if (typeof obj.fast === 'boolean') {
      out.fast = obj.fast;
    }
    if (typeof obj.pinnedHarnessId === 'string' && obj.pinnedHarnessId.trim()) {
      out.pinnedHarnessId = obj.pinnedHarnessId.trim();
    }
    if (typeof obj.pinnedModelId === 'string' && obj.pinnedModelId.trim()) {
      out.pinnedModelId = obj.pinnedModelId.trim();
    }
    return out;
  } catch {
    return null;
  }
}

export function saveComposerPreviewPrefs(
  topicId: string,
  prefs: ComposerPreviewPrefs,
  storage: StorageLike | null = getDefaultStorage(),
): void {
  if (!topicId.trim() || !storage) return;
  try {
    storage.setItem(`${PREFS_KEY_PREFIX}${topicId}`, JSON.stringify(prefs));
  } catch {
    /* 浏览器隐私模式或配额受限时静默降级为内存态 */
  }
}
