/** 托管模式 v2 二期（契约 v102）：专项与话题级范围覆盖、生效态解析、候选筛选与发件载荷构造纯逻辑。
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

/** 该话题是否允许单设托管：仅普通私聊话题，排除管家、负责人、群话题、外部/私聊直答、代答与已停用话题 */
export function isEligibleAutonomyTopic(t: SnapshotTopic | undefined | null): boolean {
  if (!t || t.kind !== 'topic') return false;
  if (t.chat || t.outside) return false;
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
  } else if (eff && eff.from !== 'topic') {
    effectiveLevel = eff.level;
    source = eff.from;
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
      detailText = '范围是「只托勾选」，这个话题和它的专项都没勾选';
    }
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
  } else if (eff && eff.from !== 'project') {
    effectiveLevel = eff.level;
    source = eff.from;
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
      detailText = '范围是「只托勾选」，这个专项还没勾选';
    }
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

/** 合并后端 config.autonomy_v2.overrides 与未决乐观变更，并关联快照中的专项名与话题编号标题 */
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
  }

  const topicMap = new Map<string, OverrideTopicRow>();
  const rawTopics = raw?.topics ?? [];
  for (const row of rawTopics) {
    if (!row?.id || row.mode === 'inherit') continue;
    const snapTopic = topicByKey.get(row.id);
    const pid = snapTopic?.project_key || row.project_id || '';
    const snapProj = pid ? projByKey.get(pid) : undefined;
    topicMap.set(row.id, {
      id: row.id,
      number: snapTopic?.number ?? null,
      title: (snapTopic?.title || '').trim() || `话题 ${row.id.slice(0, 8)}`,
      mode: row.mode,
      projectId: pid,
      projectName: snapProj?.title ?? '',
      updatedAt: row.updated_at ?? null,
      pending: false,
      inSnapshot: Boolean(snapTopic),
    });
  }

  let topicTotalDelta = 0;
  const sortedPending = [...pending].sort((a, b) => a.createdAt - b.createdAt);
  for (const ch of sortedPending) {
    if (ch.kind === 'project') {
      if (ch.mode === 'inherit') {
        projMap.delete(ch.id);
      } else {
        const prev = projMap.get(ch.id);
        const snapProj = projByKey.get(ch.id);
        projMap.set(ch.id, {
          id: ch.id,
          name: (snapProj?.title || prev?.name || '').trim() || `专项 ${ch.id.slice(0, 8)}`,
          mode: ch.mode,
          updatedAt: ch.createdAt / 1000,
          pending: true,
          inSnapshot: Boolean(snapProj),
        });
      }
    } else if (ch.mode === 'inherit') {
      if (topicMap.delete(ch.id)) topicTotalDelta -= 1;
    } else {
      const existed = topicMap.has(ch.id);
      const prev = topicMap.get(ch.id);
      const snapTopic = topicByKey.get(ch.id);
      const pid = snapTopic?.project_key || prev?.projectId || '';
      const snapProj = pid ? projByKey.get(pid) : undefined;
      topicMap.set(ch.id, {
        id: ch.id,
        number: snapTopic?.number ?? prev?.number ?? null,
        title: (snapTopic?.title || prev?.title || '').trim() || `话题 ${ch.id.slice(0, 8)}`,
        mode: ch.mode,
        projectId: pid,
        projectName: snapProj?.title ?? prev?.projectName ?? '',
        updatedAt: ch.createdAt / 1000,
        pending: true,
        inSnapshot: Boolean(snapTopic),
      });
      if (!existed) topicTotalDelta += 1;
    }
  }

  const outProjects = [...projMap.values()].sort((a, b) => a.name.localeCompare(b.name, 'zh-Hans-CN'));
  const outTopics = [...topicMap.values()].sort((a, b) => (b.updatedAt ?? 0) - (a.updatedAt ?? 0));
  const baseTopicsTotal = typeof raw?.topics_total === 'number' ? raw.topics_total : rawTopics.length;
  const topicsTotal = Math.max(outTopics.length, baseTopicsTotal + topicTotalDelta);
  const allShown = [...outProjects, ...outTopics];
  const pickedShown = allShown.filter((x) => x.mode === 'light' || x.mode === 'standard' || x.mode === 'trust').length;
  const exemptShown = allShown.filter((x) => x.mode === 'manual').length;
  // 当后端存在超过 200 条的截断话题时，若无本地未决变更优先信任后端总计数
  const useRawCounts = sortedPending.length === 0 && topicsTotal > outTopics.length && typeof raw?.picked === 'number' && typeof raw?.exempt === 'number';
  const picked = useRawCounts ? Math.max(pickedShown, raw!.picked) : pickedShown;
  const exempt = useRawCounts ? Math.max(exemptShown, raw!.exempt) : exemptShown;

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
