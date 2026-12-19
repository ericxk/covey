/** 托管模式 v2 二期（数据约定 v102）：专项与话题级范围覆盖、生效态解析、候选筛选与发件载荷构造纯逻辑。
 *  供设置页「托管范围」覆盖子列表、添加选择器，以及话题页和专项页原地托管入口共用。 */
import {
  AUTONOMY_OVERRIDE_MODES,
  type AutonomyLevel,
  type AutonomyOverrideMode,
  type AutonomyOverrides,
  type ProjectAutonomyPayload,
  type SnapshotProject,
  type SnapshotTopic,
  type TopicAutonomyPayload,
} from '@shared/api.interface';
import { topicAllows } from './groups';
import { selectProjectStatus } from './topicSelectors';
import { canDo } from './webOps';
import { LEVEL_LABEL, type AutonomyV2State } from './autonomy';

/** 专项语境下把后端借用的话题级未勾选文案转为专项自然说法 */
export function formatProjectAutonomyWords(text: string): string {
  if (!text) return '';
  return text.replace(/这个话题和它的专项都没勾选/gu, '这个专项还没勾选');
}

export const OVERRIDE_MODE_LABEL: Record<AutonomyOverrideMode, string> = {
  inherit: '跟随默认',
  manual: '手动停托',
  light: '轻度',
  standard: '标准',
  trust: '信任',
};

/** 显式覆盖可选的四档（不含跟随） */
export const EXPLICIT_OVERRIDE_MODES = ['manual', 'light', 'standard', 'trust'] as const;
export type ExplicitOverrideMode = (typeof EXPLICIT_OVERRIDE_MODES)[number];

export const isAutonomyOverrideMode = (v: unknown): v is AutonomyOverrideMode =>
  typeof v === 'string' && (AUTONOMY_OVERRIDE_MODES as readonly string[]).includes(v);

/** 后端是否支持按话题单设托管（v102） */
export const canTopicAutonomy = (ops: readonly string[] | null | undefined): boolean =>
  canDo(ops, 'topic_autonomy');

/** 后端是否支持按专项单设托管（v102 且专项功能已开） */
export const canProjectAutonomy = (ops: readonly string[] | null | undefined): boolean =>
  canDo(ops, 'project_autonomy');

/** 构造 topic_autonomy 发件载荷（信任档仅在 confirm === true 时携带 confirm） */
export function topicAutonomyPayload(mode: AutonomyOverrideMode, confirm = false): TopicAutonomyPayload {
  return mode === 'trust' && confirm ? { mode, confirm: true } : { mode };
}

/** 构造 project_autonomy 发件载荷（信任档仅在 confirm === true 时携带 confirm） */
export function projectAutonomyPayload(mode: AutonomyOverrideMode, confirm = false): ProjectAutonomyPayload {
  return mode === 'trust' && confirm ? { mode, confirm: true } : { mode };
}

/** 该话题是否允许单设托管：仅允许普通非群聊话题，排除管家、负责人、群话题、系统排除项（直答/代答/已停用）与 ops 禁止 topic_autonomy 的话题 */
export function isEligibleAutonomyTopic(t: SnapshotTopic | undefined | null): boolean {
  if (!t || t.kind !== 'topic') return false;
  if (t.chat) return false;
  if (t.effective_autonomy?.from === 'system') return false;
  return topicAllows(t, 'topic_autonomy');
}

/** 该专项是否为可单设托管的活跃专项（排除已完结与已取消） */
export function isActiveAutonomyProject(p: SnapshotProject | undefined | null): boolean {
  if (!p) return false;
  const st = selectProjectStatus(p);
  return !st.finished && !st.cancelled;
}

/** 该专项是否允许改托管设置（后端只拒已取消；设置页已有覆盖行对未取消的都允许改/移） */
export function isEditableAutonomyProject(p: SnapshotProject | undefined | null): boolean {
  if (!p) return false;
  return !selectProjectStatus(p).cancelled;
}

export interface ResolvedScopeAutonomy {
  ownMode: AutonomyOverrideMode;
  effectiveLevel: AutonomyLevel | '';
  source: 'topic' | 'project' | 'global' | 'system';
  explicit: boolean;
  tone: 'manual' | 'trust' | 'level' | 'muted';
  /** 页头克制短标签（2–4 字，不挤标题） */
  chipLabel: string;
  /** 弹层顶部生效态主词 */
  statusLabel: string;
  /** 继承来源说明 */
  sourceLabel: string;
  /** 原因或完整现状说明句 */
  detailText: string;
  /** 全局窗口开合提示 */
  windowNote: string;
  /** 恢复跟随选项标题（跟随专项 / 跟随全局） */
  inheritLabel: string;
  /** 恢复跟随选项副说明 */
  inheritDesc: string;
  /** 悬停与无障碍完整说明 */
  ariaLabel: string;
}

function resolveWindowNote(level: AutonomyLevel | '', v2: AutonomyV2State | null | undefined): string {
  if (!v2) return '';
  if (v2.paused) {
    return v2.pausedIndefinite
      ? '全局托管已全部暂停，恢复前不会自动推进'
      : `全局托管已暂停至 ${v2.pausedUntilClock}`;
  }
  if (!level) return '';
  if (v2.tempActive && v2.tempWindow) {
    return `当前临时窗「${v2.tempWindow.label || '忙碌托管'}」生效中（到 ${v2.tempUntilClock}）`;
  }
  if (v2.heroKind === 'schedule') {
    return `当前周期时段「${v2.nowLabel}」生效中（至 ${v2.nowUntilClock}）`;
  }
  if (v2.enabledSchedules.length > 0) {
    return v2.nextStartText
      ? `将在下次周期时段（${v2.nextStartText}）或临时窗里生效`
      : '将在启用的周期时段或临时窗里生效';
  }
  return '当前未开启周期时段，开启临时窗或周期时段后生效';
}

function globalInheritDesc(v2: AutonomyV2State | null | undefined): string {
  if (!v2) return '恢复跟随全局范围与默认档位';
  return v2.scopeMode === 'all_except'
    ? `当前全局「全托排除」· 默认${v2.defaultLevelLabel}档`
    : '当前全局「只托勾选」· 未勾选不托管';
}

/** 推导普通私聊话题的原地托管展示视图（兼容乐观更新与旧快照回退） */
export function resolveTopicAutonomyView(
  topic: Pick<SnapshotTopic, 'autonomy' | 'effective_autonomy' | 'project_key'>,
  project: Pick<SnapshotProject, 'key' | 'title' | 'status' | 'autonomy' | 'effective_autonomy'> | undefined,
  v2: AutonomyV2State | null | undefined,
): ResolvedScopeAutonomy {
  const ownMode: AutonomyOverrideMode = isAutonomyOverrideMode(topic.autonomy) ? topic.autonomy : 'inherit';
  const activeProj = project && !selectProjectStatus(project).cancelled ? project : undefined;
  const projOwn: AutonomyOverrideMode = activeProj && isAutonomyOverrideMode(activeProj.autonomy)
    ? activeProj.autonomy
    : 'inherit';
  const eff = topic.effective_autonomy;

  let effectiveLevel: AutonomyLevel | '' = '';
  let source: ResolvedScopeAutonomy['source'] = 'global';
  let explicit = false;
  let detailText = '';

  if (ownMode === 'manual') {
    effectiveLevel = '';
    source = 'topic';
    explicit = true;
    detailText = '本话题已停托，所有问题卡都等你本人回';
  } else if (ownMode !== 'inherit') {
    effectiveLevel = ownMode;
    source = 'topic';
    explicit = true;
    detailText = `${LEVEL_LABEL[ownMode]}托管 · 本话题单设`;
  } else if (projOwn === 'manual') {
    effectiveLevel = '';
    source = 'project';
    explicit = true;
    detailText = activeProj ? `所在专项「${activeProj.title}」已停托，等你定` : '所在专项已停托，等你定';
  } else if (projOwn !== 'inherit') {
    effectiveLevel = projOwn;
    source = 'project';
    explicit = true;
    detailText = activeProj ? `${LEVEL_LABEL[projOwn]}托管 · 继承自专项「${activeProj.title}」` : `${LEVEL_LABEL[projOwn]}托管 · 专项单设`;
  } else if (eff && eff.from === 'system') {
    effectiveLevel = eff.level;
    source = 'system';
    explicit = eff.explicit;
    detailText = eff.words || eff.why;
  } else if (eff && eff.from === 'project' && !activeProj) {
    effectiveLevel = eff.level;
    source = 'project';
    explicit = eff.explicit;
    detailText = eff.words || eff.why;
  } else if (v2) {
    source = 'global';
    explicit = false;
    if (v2.scopeMode === 'all_except') {
      effectiveLevel = v2.defaultLevel;
      detailText = `${v2.defaultLevelLabel}托管 · 跟随全局`;
    } else {
      effectiveLevel = '';
      detailText = (eff && eff.from === 'global' && !eff.level ? (eff.words || eff.why) : '')
        || '范围是「只托勾选」，这个话题和它的专项都没勾选';
    }
  } else if (eff && eff.from === 'global') {
    effectiveLevel = eff.level;
    source = 'global';
    explicit = eff.explicit;
    detailText = eff.words || eff.why;
  } else {
    detailText = '跟随全局托管范围';
  }

  const tone: ResolvedScopeAutonomy['tone'] =
    ownMode === 'manual' || (source === 'project' && !effectiveLevel)
      ? 'manual'
      : effectiveLevel === 'trust'
        ? 'trust'
        : effectiveLevel
          ? 'level'
          : 'muted';

  const chipLabel: string =
    ownMode === 'manual'
      ? '已停托'
      : source === 'project' && !effectiveLevel
        ? '专项停托'
        : effectiveLevel
          ? `${LEVEL_LABEL[effectiveLevel]}托管`
          : '未托管';

  const statusLabel: string =
    ownMode === 'manual'
      ? '手动停托'
      : source === 'project' && !effectiveLevel
        ? '专项已停托'
        : effectiveLevel
          ? `${LEVEL_LABEL[effectiveLevel]}托管`
          : '暂不托管';

  const sourceLabel: string =
    source === 'topic'
      ? '本话题单独设置'
      : source === 'project'
        ? (activeProj ? `继承自专项「${activeProj.title}」` : '继承自所属专项')
        : source === 'system'
          ? '系统永久排除'
          : v2
            ? `跟随全局（${v2.scopeMode === 'all_except' ? '全托排除' : '只托勾选'}）`
            : '跟随全局';

  const inheritLabel: string = activeProj ? '跟随专项' : '跟随全局';
  const inheritDesc: string = activeProj
    ? (projOwn === 'manual'
      ? `专项「${activeProj.title}」当前已停托`
      : projOwn !== 'inherit'
        ? `专项「${activeProj.title}」当前为${LEVEL_LABEL[projOwn]}托管`
        : `专项「${activeProj.title}」跟随全局（${v2 ? (v2.scopeMode === 'all_except' ? `${v2.defaultLevelLabel}档` : '只托勾选未勾选') : '默认'}）`)
    : globalInheritDesc(v2);

  const windowNote: string = resolveWindowNote(effectiveLevel, v2);
  const ariaLabel = `话题托管：${statusLabel}（${sourceLabel}），点击调整`;

  return {
    ownMode,
    effectiveLevel,
    source,
    explicit,
    tone,
    chipLabel,
    statusLabel,
    sourceLabel,
    detailText,
    windowNote,
    inheritLabel,
    inheritDesc,
    ariaLabel,
  };
}

/** 推导活跃专项的原地托管展示视图（自动修正专项语境下的“这个专项还没勾选”说法） */
export function resolveProjectAutonomyView(
  project: Pick<SnapshotProject, 'key' | 'title' | 'status' | 'autonomy' | 'effective_autonomy'>,
  v2: AutonomyV2State | null | undefined,
): ResolvedScopeAutonomy {
  const ownMode: AutonomyOverrideMode = isAutonomyOverrideMode(project.autonomy) ? project.autonomy : 'inherit';
  const eff = project.effective_autonomy;

  let effectiveLevel: AutonomyLevel | '' = '';
  let source: ResolvedScopeAutonomy['source'] = 'global';
  let explicit = false;
  let detailText = '';

  if (ownMode === 'manual') {
    effectiveLevel = '';
    source = 'project';
    explicit = true;
    detailText = '专项已停托，未单独设档的子话题均等你本人回';
  } else if (ownMode !== 'inherit') {
    effectiveLevel = ownMode;
    source = 'project';
    explicit = true;
    detailText = `${LEVEL_LABEL[ownMode]}托管 · 专项单设，作用于未单设的子话题`;
  } else if (eff && eff.from === 'system') {
    effectiveLevel = eff.level;
    source = 'system';
    explicit = eff.explicit;
    detailText = formatProjectAutonomyWords(eff.words || eff.why);
  } else if (v2) {
    source = 'global';
    explicit = false;
    if (v2.scopeMode === 'all_except') {
      effectiveLevel = v2.defaultLevel;
      detailText = `${v2.defaultLevelLabel}托管 · 跟随全局`;
    } else {
      effectiveLevel = '';
      detailText = (eff && eff.from === 'global' && !eff.level ? formatProjectAutonomyWords(eff.words || eff.why) : '')
        || '范围是「只托勾选」，这个专项还没勾选';
    }
  } else if (eff && eff.from !== 'project') {
    effectiveLevel = eff.level;
    source = eff.from;
    explicit = eff.explicit;
    detailText = formatProjectAutonomyWords(eff.words || eff.why);
  } else {
    detailText = '跟随全局托管范围';
  }

  const tone: ResolvedScopeAutonomy['tone'] =
    ownMode === 'manual'
      ? 'manual'
      : effectiveLevel === 'trust'
        ? 'trust'
        : effectiveLevel
          ? 'level'
          : 'muted';

  const chipLabel: string =
    ownMode === 'manual'
      ? '已停托'
      : effectiveLevel
        ? `${LEVEL_LABEL[effectiveLevel]}托管`
        : '未托管';

  const statusLabel: string =
    ownMode === 'manual'
      ? '专项已停托'
      : effectiveLevel
        ? `${LEVEL_LABEL[effectiveLevel]}托管`
        : '暂不托管';

  const sourceLabel: string =
    source === 'project'
      ? '本专项单独设置'
      : v2
        ? `跟随全局（${v2.scopeMode === 'all_except' ? '全托排除' : '只托勾选'}）`
        : '跟随全局';

  const windowNote: string = resolveWindowNote(effectiveLevel, v2);
  const ariaLabel = `专项托管：${statusLabel}（${sourceLabel}），点击调整`;

  return {
    ownMode,
    effectiveLevel,
    source,
    explicit,
    tone,
    chipLabel,
    statusLabel,
    sourceLabel,
    detailText,
    windowNote,
    inheritLabel: '跟随全局',
    inheritDesc: globalInheritDesc(v2),
    ariaLabel,
  };
}

export interface PendingScopeChange {
  kind: 'project' | 'topic';
  id: string;
  mode: AutonomyOverrideMode;
  createdAt: number;
  /** 是否仍在途同步（仅真正在途的 pendingOps 展示「同步中…」，已落盘等待 overrides 收敛的桥接项不标同步中） */
  pending?: boolean;
  /** 发件前该对象的原始模式（供截断态隐藏区改档/移除时精确守恒计数） */
  prevMode?: AutonomyOverrideMode;
}

/** 已发件的操作在等待 config.autonomy_v2.overrides 刷新期间的桥接项 */
export interface SettledScopeBridgeEntry extends PendingScopeChange {
  /** 发起或接入桥接当时的 raw overrides 引用，用于识别后端是否推送了新版 overrides */
  baseRaw: AutonomyOverrides | undefined;
  /** 收到 done 回执的毫秒时间戳（0 表示仍在等待发件回执） */
  doneAt: number;
}

/** 桥接项兜底最大驻留时长（防极端情况下设置未重推造成条目长期滞留） */
export const SCOPE_BRIDGE_MAX_HOLD_MS = 20000;

/** 判断托管范围桥接项是否已在最新 overrides 中收敛，可安全撤除 */
export function isScopeBridgeSettled(
  entry: SettledScopeBridgeEntry,
  raw: AutonomyOverrides | undefined,
  projects: readonly SnapshotProject[],
  nowMs: number = Date.now(),
): boolean {
  if (entry.doneAt <= 0) return false;
  if (nowMs - entry.doneAt >= SCOPE_BRIDGE_MAX_HOLD_MS) return true;
  const rawChanged: boolean = raw !== entry.baseRaw;
  if (entry.kind === 'project') {
    const snapProj = projects.find((x) => x.key === entry.id);
    if (snapProj && selectProjectStatus(snapProj).cancelled) return true;
    const rawMode: AutonomyOverrideMode = (raw?.projects ?? []).find((x) => x.id === entry.id)?.mode ?? 'inherit';
    if (rawMode === entry.mode) return true;
    return rawChanged && entry.prevMode !== undefined && rawMode !== entry.prevMode;
  }
  const rawTopics = raw?.topics ?? [];
  const rawMode: AutonomyOverrideMode = rawTopics.find((x) => x.id === entry.id)?.mode ?? 'inherit';
  if (entry.mode === 'inherit') {
    const wasVisibleInBase: boolean = (entry.baseRaw?.topics ?? []).some((x) => x.id === entry.id && x.mode !== 'inherit');
    if (rawMode === 'inherit') return wasVisibleInBase || rawChanged;
    return rawChanged && entry.prevMode !== undefined && rawMode !== entry.prevMode;
  }
  if (rawMode === entry.mode) return true;
  return rawChanged && entry.prevMode !== undefined && rawMode !== entry.prevMode;
}

/** 合并在途变更与落盘桥接项：同键在途项缺 prevMode 时沿用桥接项记下的发件前旧档位，防止截断态隐藏行改档在途期间被误算成新增 */
export function mergePendingScopeChanges(
  pending: readonly PendingScopeChange[],
  bridge: ReadonlyMap<string, SettledScopeBridgeEntry>,
): readonly PendingScopeChange[] {
  if (bridge.size === 0) return pending;
  const liveKeys = new Set<string>();
  let enriched = false;
  const live: PendingScopeChange[] = pending.map((c) => {
    const k = `${c.kind}:${c.id}`;
    liveKeys.add(k);
    const b = bridge.get(k);
    if (b?.prevMode && !c.prevMode) {
      enriched = true;
      return { ...c, prevMode: b.prevMode };
    }
    return c;
  });
  const extra: PendingScopeChange[] = [];
  for (const [k, ch] of bridge) {
    if (!liveKeys.has(k)) extra.push(ch);
  }
  if (extra.length > 0) return [...live, ...extra];
  return enriched ? live : pending;
}

export type ScopeOpDelivery = 'close_and_toast' | 'toast' | 'inline';

/** 决定原地托管操作返回后的回执投递方式：按当下开关态、打开序号与挂载状态判定，避免发件途中关弹层或重开后失败无声 */
export function decideScopeOpDelivery(opts: {
  phase: 'done' | 'timeout' | 'failed' | 'unsent';
  startedOpen: boolean;
  nowOpen: boolean;
  startedSeq: number;
  nowSeq: number;
  mounted: boolean;
  hasOnDone: boolean;
}): ScopeOpDelivery {
  const stillSameOpen: boolean =
    opts.mounted && opts.startedOpen && opts.nowOpen && opts.nowSeq === opts.startedSeq;
  if (opts.phase === 'done') {
    if (stillSameOpen && opts.hasOnDone) return 'close_and_toast';
    if (!stillSameOpen) return 'toast';
    return 'inline';
  }
  return stillSameOpen ? 'inline' : 'toast';
}

export interface OverrideProjectRow {
  id: string;
  name: string;
  mode: AutonomyOverrideMode;
  updatedAt: number | null;
  pending: boolean;
  inSnapshot: boolean;
}

export interface OverrideTopicRow {
  id: string;
  number: number | null;
  title: string;
  mode: AutonomyOverrideMode;
  projectId: string;
  projectName: string;
  updatedAt: number | null;
  pending: boolean;
  inSnapshot: boolean;
}

export interface ResolvedOverridesView {
  projects: readonly OverrideProjectRow[];
  topics: readonly OverrideTopicRow[];
  topicsTotal: number;
  topicsTruncated: boolean;
  picked: number;
  exempt: number;
  totalCount: number;
}

/** 添加选择器点选候选对象时的档位推导：
 *  - 用户已手动点过档位（modeTouched === true）：始终保留用户手动所选档位，不再悄悄改回默认档；
 *  - 用户未手动点过档位：候选已有明确单设时回显其现档，未单设则落到当前范围默认档。 */
export function nextPickerModeOnCandidate(
  currentMode: ExplicitOverrideMode,
  defaultMode: ExplicitOverrideMode,
  modeTouched: boolean,
  existingMode: AutonomyOverrideMode | null,
): ExplicitOverrideMode {
  if (modeTouched) return currentMode;
  if (existingMode && existingMode !== 'inherit') return existingMode;
  return defaultMode;
}

const isPickedMode = (m: AutonomyOverrideMode): boolean => m === 'light' || m === 'standard' || m === 'trust';

/** 解析话题的有效专项归属：已取消专项不再管到该话题，归属与名称一律置空 */
function resolveEffectiveTopicProject(
  snapTopic: SnapshotTopic | undefined,
  rawProjectId: string | undefined,
  projByKey: ReadonlyMap<string, SnapshotProject>,
  hasRawRow: boolean,
): { projectId: string; projectName: string } {
  const snapPid: string = snapTopic?.project_key || '';
  if (snapPid) {
    const snapProj = projByKey.get(snapPid);
    if (snapProj) {
      if (selectProjectStatus(snapProj).cancelled) return { projectId: '', projectName: '' };
      return { projectId: snapPid, projectName: snapProj.title };
    }
    if (hasRawRow && !rawProjectId) return { projectId: '', projectName: '' };
    return { projectId: snapPid, projectName: '' };
  }
  const fallbackPid: string = rawProjectId || '';
  if (!fallbackPid) return { projectId: '', projectName: '' };
  const snapProj = projByKey.get(fallbackPid);
  if (snapProj && selectProjectStatus(snapProj).cancelled) return { projectId: '', projectName: '' };
  return { projectId: fallbackPid, projectName: snapProj?.title ?? '' };
}

/** 合并后端 config.autonomy_v2.overrides 与未决/桥接变更：
 *  - 以 overrides 为基线真源，快照仅用于补齐展示元数据（标题、T 号、专项名）与过滤已取消专项，
 *    避免非热话题全量快照滞后期间压住场外改动（overrides 1 秒内到位）或破坏超限截断计数；
 *  - 未决变更与已落盘等待 overrides 收敛的桥接项统一经 pending 叠加，并按原始 overrides 可见行判定隐藏区扣减，
 *    既防本页操作闪回，又保证截断态移除可见行与隐藏行时计数严格守恒。 */
export function mergeAutonomyOverrides(
  raw: AutonomyOverrides | undefined,
  pending: readonly PendingScopeChange[],
  topics: readonly SnapshotTopic[],
  projects: readonly SnapshotProject[],
): ResolvedOverridesView {
  const projByKey = new Map<string, SnapshotProject>();
  for (const p of projects) projByKey.set(p.key, p);
  const topicByKey = new Map<string, SnapshotTopic>();
  for (const t of topics) topicByKey.set(t.key, t);

  const projMap = new Map<string, OverrideProjectRow>();
  let rawVisiblePicked = 0;
  let rawVisibleExempt = 0;

  for (const row of raw?.projects ?? []) {
    if (!row?.id || row.mode === 'inherit') continue;
    const snapProj = projByKey.get(row.id);
    if (snapProj && selectProjectStatus(snapProj).cancelled) continue;
    projMap.set(row.id, {
      id: row.id,
      name: (snapProj?.title || row.name || '').trim() || `专项 ${row.id.slice(0, 8)}`,
      mode: row.mode,
      updatedAt: row.updated_at ?? null,
      pending: false,
      inSnapshot: Boolean(snapProj),
    });
    if (isPickedMode(row.mode)) rawVisiblePicked += 1;
    else if (row.mode === 'manual') rawVisibleExempt += 1;
  }

  const topicMap = new Map<string, OverrideTopicRow>();
  const rawVisibleTopicIds = new Set<string>();
  const rawTopics = raw?.topics ?? [];
  for (const row of rawTopics) {
    if (!row?.id || row.mode === 'inherit') continue;
    rawVisibleTopicIds.add(row.id);
    const snapTopic = topicByKey.get(row.id);
    const { projectId, projectName } = resolveEffectiveTopicProject(snapTopic, row.project_id, projByKey, true);
    topicMap.set(row.id, {
      id: row.id,
      number: snapTopic?.number ?? null,
      title: (snapTopic?.title || '').trim() || `话题 ${row.id.slice(0, 8)}`,
      mode: row.mode,
      projectId,
      projectName,
      updatedAt: row.updated_at ?? null,
      pending: false,
      inSnapshot: Boolean(snapTopic),
    });
    if (isPickedMode(row.mode)) rawVisiblePicked += 1;
    else if (row.mode === 'manual') rawVisibleExempt += 1;
  }

  const baseTopicsTotal: number = typeof raw?.topics_total === 'number' ? raw.topics_total : rawTopics.length;
  const rawTruncated: boolean = baseTopicsTotal > rawTopics.length;
  let hiddenTopicsCount: number = Math.max(0, baseTopicsTotal - rawTopics.length);
  let hiddenPicked: number = rawTruncated && typeof raw?.picked === 'number'
    ? Math.max(0, raw.picked - rawVisiblePicked)
    : 0;
  let hiddenExempt: number = rawTruncated && typeof raw?.exempt === 'number'
    ? Math.max(0, raw.exempt - rawVisibleExempt)
    : 0;

  const deductedHiddenTopics = new Set<string>();
  const addedInPending = new Set<string>();
  const deductHidden = (id: string, prevMode: AutonomyOverrideMode | undefined): void => {
    if (!rawTruncated || rawVisibleTopicIds.has(id) || deductedHiddenTopics.has(id) || hiddenTopicsCount <= 0) return;
    hiddenTopicsCount -= 1;
    deductedHiddenTopics.add(id);
    if (prevMode && isPickedMode(prevMode) && hiddenPicked > 0) hiddenPicked -= 1;
    else if (prevMode === 'manual' && hiddenExempt > 0) hiddenExempt -= 1;
  };

  const sortedPending = [...pending].sort((a, b) => a.createdAt - b.createdAt);
  for (const ch of sortedPending) {
    if (ch.kind === 'project') {
      const snapProj = projByKey.get(ch.id);
      if (ch.mode === 'inherit' || (snapProj && selectProjectStatus(snapProj).cancelled)) {
        projMap.delete(ch.id);
      } else {
        const prev = projMap.get(ch.id);
        projMap.set(ch.id, {
          id: ch.id,
          name: (snapProj?.title || prev?.name || '').trim() || `专项 ${ch.id.slice(0, 8)}`,
          mode: ch.mode,
          updatedAt: ch.createdAt / 1000,
          pending: ch.pending !== false,
          inSnapshot: Boolean(snapProj),
        });
      }
    } else if (ch.mode === 'inherit') {
      topicMap.delete(ch.id);
      // 按原始 overrides 可见行判断原本是否在隐藏区，不看 topicMap.delete 返回值
      if (!rawVisibleTopicIds.has(ch.id) && !addedInPending.has(ch.id)) {
        deductHidden(ch.id, ch.prevMode ?? topicByKey.get(ch.id)?.autonomy);
      }
    } else {
      const prev = topicMap.get(ch.id);
      const snapTopic = topicByKey.get(ch.id);
      if (!rawVisibleTopicIds.has(ch.id)) {
        if (ch.prevMode && ch.prevMode !== 'inherit') {
          deductHidden(ch.id, ch.prevMode);
        } else {
          addedInPending.add(ch.id);
        }
      }
      const { projectId, projectName } = resolveEffectiveTopicProject(snapTopic, prev?.projectId, projByKey, Boolean(prev));
      topicMap.set(ch.id, {
        id: ch.id,
        number: snapTopic?.number ?? prev?.number ?? null,
        title: (snapTopic?.title || prev?.title || '').trim() || `话题 ${ch.id.slice(0, 8)}`,
        mode: ch.mode,
        projectId,
        projectName,
        updatedAt: ch.createdAt / 1000,
        pending: ch.pending !== false,
        inSnapshot: Boolean(snapTopic),
      });
    }
  }

  const outProjects = [...projMap.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'));
  const outTopics = [...topicMap.values()].sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0));
  const topicsTotal: number = outTopics.length + hiddenTopicsCount;
  const allShown = [...outProjects, ...outTopics];
  const pickedShown: number = allShown.filter((x) => isPickedMode(x.mode)).length;
  const exemptShown: number = allShown.filter((x) => x.mode === 'manual').length;
  const picked: number = pickedShown + hiddenPicked;
  const exempt: number = exemptShown + hiddenExempt;

  return {
    projects: outProjects,
    topics: outTopics,
    topicsTotal,
    topicsTruncated: topicsTotal > outTopics.length,
    picked,
    exempt,
    totalCount: outProjects.length + topicsTotal,
  };
}

export interface AutonomyCandidate {
  kind: 'project' | 'topic';
  id: string;
  title: string;
  number: number | null;
  sub: string;
  existingMode: AutonomyOverrideMode | null;
  updatedAt: number;
}

/** 为设置页「添加专项或话题」选择器筛选候选：严密过滤群话题、直答、管家、负责人与已完结/取消专项 */
export function filterAutonomyCandidates(opts: {
  query: string;
  tab: 'all' | 'project' | 'topic';
  projects: readonly SnapshotProject[];
  topics: readonly SnapshotTopic[];
  existingProjects: ReadonlyMap<string, AutonomyOverrideMode>;
  existingTopics: ReadonlyMap<string, AutonomyOverrideMode>;
  allowProject: boolean;
  allowTopic: boolean;
  limit?: number;
}): { items: readonly AutonomyCandidate[]; totalMatched: number } {
  const q: string = opts.query.trim().toLowerCase();
  const limit: number = opts.limit ?? 40;
  const projByKey = new Map<string, SnapshotProject>();
  for (const p of opts.projects) projByKey.set(p.key, p);

  const matched: AutonomyCandidate[] = [];

  if (opts.allowProject && (opts.tab === 'all' || opts.tab === 'project')) {
    const activeProjects = opts.projects
      .filter((p) => isActiveAutonomyProject(p))
      .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
    for (const p of activeProjects) {
      const hay = `${p.title} ${p.goal ?? ''} ${p.key}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      matched.push({
        kind: 'project',
        id: p.key,
        title: p.title || `专项 ${p.key.slice(0, 8)}`,
        number: null,
        sub: p.status ? `专项 · ${p.status}` : '专项',
        existingMode: opts.existingProjects.get(p.key) ?? null,
        updatedAt: p.updated_at ?? 0,
      });
    }
  }

  if (opts.allowTopic && (opts.tab === 'all' || opts.tab === 'topic')) {
    const eligibleTopics = opts.topics
      .filter((t) => isEligibleAutonomyTopic(t))
      .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
    for (const t of eligibleTopics) {
      const pName: string = t.project_key ? (projByKey.get(t.project_key)?.title ?? '') : '';
      const numStr: string = t.number ? `t${t.number} ${t.number}` : '';
      const hay = `${numStr} ${t.title} ${pName} ${t.key}`.toLowerCase();
      if (q && !hay.includes(q)) continue;
      matched.push({
        kind: 'topic',
        id: t.key,
        title: t.title || '未命名话题',
        number: t.number ?? null,
        sub: pName ? `所属专项：${pName}` : '独立私聊话题',
        existingMode: opts.existingTopics.get(t.key) ?? null,
        updatedAt: t.updated_at ?? 0,
      });
    }
  }

  // 未单设的优先排在前面，已单设的排在后面仍允许选中改档
  matched.sort((a, b) => {
    const aSet = a.existingMode ? 1 : 0;
    const bSet = b.existingMode ? 1 : 0;
    if (aSet !== bSet) return aSet - bSet;
    if (a.kind !== b.kind) return a.kind === 'project' ? -1 : 1;
    return b.updatedAt - a.updatedAt;
  });

  return {
    items: matched.slice(0, limit),
    totalMatched: matched.length,
  };
}
