/**
 * 在线模式真实数据投影与 REST 响应归一化：
 * - 严格从 EntityStore 真实实体与 Hub REST 接口投影页面数据；
 * - 绝不编造虚假对话回复、虚假问题选项、虚假 token 统计或虚假会话健康百分比。
 */
import { STATE_LOOK } from '@v2/shared';
import type {
  ProjectEntity,
  QuestionEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import { resolveFiveLevelQuestionSources } from '../links/topicRef';
import { parsePositiveJobId } from './sharedLogic';
import type {
  ButlerQueuedBubble,
  ButlerTrackInfo,
  ConversationTurnDetail,
  ProjectDetail,
  QuestionDetail,
  QuestionOptionItem,
} from './types';

function asRecord(val: unknown): Record<string, unknown> | null {
  return val && typeof val === 'object' && !Array.isArray(val)
    ? (val as Record<string, unknown>)
    : null;
}

function asString(val: unknown): string | undefined {
  return typeof val === 'string' && val.trim() ? val.trim() : undefined;
}

function mapTurnStatus(raw: string): ConversationTurnDetail['status'] {
  if (
    raw === 'running' ||
    raw === 'queued' ||
    raw === 'done' ||
    raw === 'stopped' ||
    raw === 'cancelled' ||
    raw === 'waiting' ||
    raw === 'stuck'
  ) {
    return raw;
  }
  if (raw === 'cancel_requested') return 'running';
  return 'done';
}

/** 从 TurnEntity 或扩展 REST 字段解析真实正整数 job_id（找不到时返回空串，绝不把非数字 turn.id 当 job_id）。 */
export function extractNumericJobIdFromTurn(turn: TurnEntity): string {
  const extra = turn as unknown as Record<string, unknown>;
  const fromField = parsePositiveJobId(
    typeof extra.job_id === 'string' || typeof extra.job_id === 'number' ? extra.job_id : null,
  );
  if (fromField) return fromField;
  return parsePositiveJobId(turn.id) ?? '';
}

/** 将服务端 TurnEntity（及可选扩展正文/步骤）映射为统一对话轮模型。 */
export function projectTurnEntityToDetail(
  turn: TurnEntity,
  steps?: readonly TurnStepEntity[],
): ConversationTurnDetail {
  const extra = turn as unknown as Record<string, unknown>;
  const rawRole = extra.role;
  const role: ConversationTurnDetail['role'] =
    rawRole === 'owner' || rawRole === 'dispatch' ? rawRole : 'agent';
  const text = typeof extra.text === 'string' ? extra.text : '';
  const failureReason = asString(extra.failure_reason) ?? asString(extra.failureReason);
  const trackLabel =
    turn.topic_id === 'butler'
      ? turn.track === 0
        ? '主对话'
        : `并行事项 ${turn.track}`
      : undefined;

  return {
    id: turn.id,
    jobKey: turn.job_key,
    jobId: extractNumericJobIdFromTurn(turn),
    topicId: turn.topic_id,
    role,
    track: turn.track,
    trackLabel,
    status: mapTurnStatus(turn.status),
    isWakeTurn: Boolean(extra.is_wake_turn ?? extra.isWakeTurn),
    wakeTitle: asString(extra.wake_title) ?? asString(extra.wakeTitle),
    failureReason,
    text,
    createdAt: typeof extra.created_at === 'number' ? extra.created_at : turn.started_at,
    startedAt: turn.started_at,
    liveState: turn.live_state ?? null,
    steps: steps ?? [],
  };
}

/** 从 EntityStore 真实活跃轮次直接派生管家同时在做的事（空白工作区返回空数组）。 */
export function deriveButlerTracksFromTurns(
  turns: readonly TurnEntity[],
  resumableByKey: ReadonlyMap<string, ButlerTrackInfo>,
  nowSec: number,
): ButlerTrackInfo[] {
  const result: ButlerTrackInfo[] = [];
  const seenKeys = new Set<string>();

  for (const turn of turns) {
    if (turn.topic_id !== 'butler') continue;
    if (turn.status !== 'running' && turn.status !== 'cancel_requested') continue;
    seenKeys.add(turn.job_key);
    const live = turn.live_state ?? {
      stage: 'waiting_model' as const,
      stage_since: turn.started_at,
      started_at: turn.started_at,
    };
    const jobId = extractNumericJobIdFromTurn(turn);
    result.push({
      track: turn.track,
      trackSeq: turn.track,
      jobId,
      jobKey: turn.job_key,
      label: turn.track === 0 ? '主对话' : `并行事项 ${turn.track}`,
      summary: live.label || (turn.track === 0 ? '正在处理当前对话' : `正在推进并行事项 ${turn.track}`),
      status: 'running',
      startedAt: turn.started_at,
      turnId: turn.id,
      liveState: live,
    });
  }

  for (const [key, cached] of resumableByKey.entries()) {
    if (seenKeys.has(key)) continue;
    if (cached.resumableUntil !== undefined && cached.resumableUntil > nowSec) {
      result.push(cached);
    }
  }

  return result.sort((a, b) => a.track - b.track || a.startedAt - b.startedAt);
}

/** 从 EntityStore 真实排队轮次直接派生管家排队气泡（空白工作区返回空数组）。 */
export function deriveButlerQueuedFromTurns(turns: readonly TurnEntity[]): ButlerQueuedBubble[] {
  const queued = turns
    .filter((t) => t.topic_id === 'butler' && t.status === 'queued')
    .sort((a, b) => a.started_at - b.started_at || a.id.localeCompare(b.id));
  return queued.map((t, idx) => {
    const extra = t as unknown as Record<string, unknown>;
    return {
      id: t.id,
      jobId: extractNumericJobIdFromTurn(t),
      order: idx + 1,
      text: asString(extra.text) ?? t.live_state?.label ?? '排队等待处理的消息',
      createdAt: t.started_at,
      rev: t.rev,
    };
  });
}

/** 从真实 QuestionEntity + 可选 REST 扩展字段构建问题卡详情（绝不编造虚假选项）。 */
export function projectOnlineQuestionDetail(
  question: QuestionEntity,
  resolveTopic: (id: string) => TopicEntity | undefined,
  resolveTopicIdByNumber: (num: number) => string | undefined,
  restRaw?: unknown,
): QuestionDetail {
  const extra = asRecord(restRaw) ?? asRecord(question);
  const primaryTopic = resolveTopic(question.topic_id);
  const explicit = (question.source_topics ?? []).map((num) => {
    const tid = primaryTopic?.number === num ? primaryTopic.id : resolveTopicIdByNumber(num);
    const matched = tid ? resolveTopic(tid) : undefined;
    return {
      number: num,
      topicId: tid,
      title: matched?.title,
      custody: matched?.custody ?? ('' as const),
    };
  });
  const resolved = resolveFiveLevelQuestionSources({
    explicitSources: explicit,
    fallbackTexts: [question.summary, question.title],
  });

  const options: QuestionOptionItem[] = [];
  const rawOptions = extra?.options;
  if (Array.isArray(rawOptions)) {
    for (let i = 0; i < rawOptions.length; i += 1) {
      const row = asRecord(rawOptions[i]);
      if (!row) continue;
      const label = asString(row.label) ?? asString(row.text);
      if (!label) continue;
      options.push({
        id: asString(row.id) ?? `opt_${i + 1}`,
        label,
        recommended: Boolean(row.recommended),
        description: asString(row.description),
        costIfNot: asString(row.cost_if_not) ?? asString(row.costIfNot),
      });
    }
  }

  return {
    id: question.id,
    token: question.token,
    topicId: question.topic_id,
    projectId: question.project_id,
    askerRole: question.project_id ? 'lead' : 'topic',
    highRisk: Boolean(extra?.high_risk ?? extra?.highRisk),
    title: question.title,
    summary: question.summary,
    sources: resolved.items,
    sourcesOmitted: resolved.omitted,
    sourceLabel: resolved.label,
    options,
  };
}

/** 从真实 ProjectEntity + 真实子话题构建专项视图（绝不编造虚假 token 数字）。 */
export function projectOnlineProjectDetail(
  project: ProjectEntity,
  childTopics: readonly TopicEntity[],
  restRaw?: unknown,
): ProjectDetail {
  const extra = asRecord(restRaw);
  const rail = childTopics
    .filter((t) => typeof t.number === 'number' && t.number >= 1)
    .slice(0, 6)
    .map((t) => ({
      number: t.number as number,
      topicId: t.id,
      shortTitle: (t.title || '话题').slice(0, 12),
      tag: t.custody === 'lead' ? '托管' : '我在手',
    }));

  const deliverables = childTopics
    .filter((t) => typeof t.number === 'number' && t.number >= 1 && Boolean(t.summary?.trim()))
    .slice(0, 4)
    .map((t) => ({
      id: `dlv_${t.id}`,
      topicId: t.id,
      topicNumber: t.number as number,
      topicTitle: t.title || '未命名话题',
      custody: t.custody,
      statusTag: STATE_LOOK[t.tone]?.word ?? '空闲',
      updatedAt: t.updated_at,
      body: t.summary!.trim(),
    }));

  const rawActions = extra?.actions;
  const actions: ProjectDetail['actions'] = Array.isArray(rawActions)
    ? rawActions
        .map((a, idx) => {
          const obj = asRecord(a);
          if (!obj) return null;
          return {
            id: asString(obj.id) ?? `act_${idx + 1}`,
            title: asString(obj.title) ?? `动作 ${idx + 1}`,
            status: (asString(obj.status) as ProjectDetail['actions'][number]['status']) ?? '待核对',
            topicNumbers: Array.isArray(obj.topic_numbers)
              ? obj.topic_numbers.filter((n): n is number => typeof n === 'number')
              : [],
            summary: asString(obj.summary) ?? '',
          };
        })
        .filter((x): x is NonNullable<typeof x> => Boolean(x))
    : childTopics.slice(0, 6).map((t, idx) => ({
        id: `act_${idx + 1}`,
        title: t.title || `动作 ${idx + 1}`,
        status:
          t.tone === 'waiting'
            ? '等你'
            : t.tone === 'running'
              ? '在做'
              : t.tone === 'done' || t.tone === 'result'
                ? '做完'
                : '待核对',
        topicNumbers: t.number ? [t.number] : [],
        summary: t.summary || '',
      }));

  return {
    projectId: project.id,
    avatarColor: asString(extra?.avatar_color) ?? '#0F766E',
    avatarIcon: asString(extra?.avatar_icon) ?? (project.mode === 'group' ? 'folder' : 'compass'),
    background: asString(extra?.background) ?? project.lead_attention ?? '',
    goal: asString(extra?.goal) ?? project.lead_attention ?? '',
    doneGoals: childTopics.filter((t) => t.tone === 'done' || t.tone === 'result').length,
    totalGoals: Math.max(1, childTopics.length),
    actions,
    railTopicNumbers: rail,
    deliverables,
    dispatchCluster: childTopics
      .filter((t) => typeof t.number === 'number' && t.number >= 1)
      .slice(0, 4)
      .map((t, idx) => ({
        id: `dc_${t.id}_${idx}`,
        topicNumber: t.number as number,
        topicId: t.id,
        summary: t.title || '话题更新',
        timeLabel: '',
      })),
    autoHandledNotes: [],
    tokenBreakdown: [],
  };
}
