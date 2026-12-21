/**
 * 在线模式真实数据投影与 REST 响应归一化：
 * - 严格从 EntityStore 真实实体与 Hub REST 接口投影页面数据；
 * - 绝不编造虚假对话回复、虚假问题选项、虚假 token 统计或虚假会话健康百分比。
 */
import { STATE_LOOK } from '@v2/shared';
import type {
  ProjectEntity,
  QuestionEntity,
  TimerEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import type { EntityStore } from '@v2/store';
import { truncateByCodePoints } from '../branch/branchLogic';
import { resolveFiveLevelQuestionSources } from '../links/topicRef';
import { isButlerTopicId, parsePositiveJobId } from './sharedLogic';
import type {
  ButlerQueuedBubble,
  ButlerTrackInfo,
  ConversationTurnDetail,
  ProjectDetail,
  QuestionDecisionPack,
  QuestionDetail,
  QuestionInlineContext,
  QuestionOptionItem,
  WatcherItem,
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
  butlerTopicId?: string | null,
): ConversationTurnDetail {
  const extra = turn as unknown as Record<string, unknown>;
  const rawRole = extra.role;
  const role: ConversationTurnDetail['role'] =
    rawRole === 'owner' || rawRole === 'dispatch' ? rawRole : 'agent';
  const text = typeof extra.text === 'string' ? extra.text : '';
  const failureReason = asString(extra.failure_reason) ?? asString(extra.failureReason);
  const trackLabel = isButlerTopicId(turn.topic_id, butlerTopicId)
    ? turn.track === 0
      ? '当前对话'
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

/** 从 EntityStore 真实活跃轮次直接派生管家同时在做的事（兼容字面量 'butler' 与真实 butler_topic_id）。 */
export function deriveButlerTracksFromTurns(
  turns: readonly TurnEntity[],
  resumableByKey: ReadonlyMap<string, ButlerTrackInfo>,
  nowSec: number,
  butlerTopicId?: string | null,
): ButlerTrackInfo[] {
  const result: ButlerTrackInfo[] = [];
  const seenKeys = new Set<string>();

  for (const turn of turns) {
    if (!isButlerTopicId(turn.topic_id, butlerTopicId)) continue;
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
      label: turn.track === 0 ? '当前对话' : `并行事项 ${turn.track}`,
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

/** 从 EntityStore 真实排队轮次直接派生管家排队气泡（兼容字面量 'butler' 与真实 butler_topic_id）。 */
export function deriveButlerQueuedFromTurns(
  turns: readonly TurnEntity[],
  butlerTopicId?: string | null,
): ButlerQueuedBubble[] {
  const queued = turns
    .filter((t) => isButlerTopicId(t.topic_id, butlerTopicId) && t.status === 'queued')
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

/** 从真实 QuestionEntity + 可选 REST 扩展字段构建问题卡详情（兼容 questions[] 子题与顶层 options，绝不编造虚假选项）。 */
export function projectOnlineQuestionDetail(
  question: QuestionEntity,
  resolveTopic: (id: string) => TopicEntity | undefined,
  resolveTopicIdByNumber: (num: number) => string | undefined,
  restRaw?: unknown,
): QuestionDetail {
  const extra = asRecord(restRaw) ?? asRecord(question);
  const rawQuestions = extra?.questions;
  const firstSubQ =
    Array.isArray(rawQuestions) && rawQuestions.length > 0 ? asRecord(rawQuestions[0]) : null;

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
  const subTitle =
    asString(firstSubQ?.question) ?? asString(firstSubQ?.header) ?? question.title;
  const subContext = asString(firstSubQ?.context);
  const summaryText = question.summary ?? subContext;

  const resolved = resolveFiveLevelQuestionSources({
    explicitSources: explicit,
    fallbackTexts: [summaryText, subTitle, question.title],
  });

  // 对齐后端 answers.py 键匹配顺序：subQ.id -> subQ.question -> subQ.header -> question.title
  const subQuestionKey =
    asString(firstSubQ?.id) ??
    asString(firstSubQ?.question) ??
    asString(firstSubQ?.header) ??
    asString(extra?.question) ??
    question.title;

  const options: QuestionOptionItem[] = [];
  const rawOptions = Array.isArray(firstSubQ?.options) ? firstSubQ.options : extra?.options;
  if (Array.isArray(rawOptions)) {
    for (let i = 0; i < rawOptions.length; i += 1) {
      const row = asRecord(rawOptions[i]);
      if (!row) continue;
      const label = asString(row.label) ?? asString(row.text);
      if (!label) continue;
      options.push({
        id: asString(row.id) ?? `opt_${i + 1}`,
        label,
        // 兼容后端布尔 recommended 与 label 末尾「（推荐）」/「(推荐)」后缀
        recommended:
          Boolean(row.recommended) || /（推荐）\s*$/u.test(label) || /\(推荐\)\s*$/u.test(label),
        description: asString(row.description),
        costIfNot: asString(row.cost_if_not) ?? asString(row.costIfNot),
      });
    }
  }

  const rawPack = asRecord(firstSubQ?.decision_pack) ?? asRecord(extra?.decision_pack);
  let decisionPack: QuestionDecisionPack | undefined;
  if (rawPack) {
    const bg = asString(rawPack.background) ?? asString(rawPack.expanded_background);
    const ev = asString(rawPack.evidence);
    const cost = asString(rawPack.cost);
    const planTitle = asString(rawPack.plan_title) ?? asString(rawPack.planTitle);
    const planUrl = asString(rawPack.plan_url) ?? asString(rawPack.planUrl);
    if (bg || ev || cost || planTitle || planUrl) {
      decisionPack = { background: bg, evidence: ev, cost, planTitle, planUrl };
    }
  }

  const rawInline = asRecord(extra?.inline_context);
  let inlineContext: QuestionInlineContext | undefined;
  if (rawInline && primaryTopic?.number) {
    const esc = asRecord(rawInline.escalation);
    inlineContext = {
      custody: primaryTopic.custody,
      topicId: primaryTopic.id,
      topicNumber: primaryTopic.number,
      topicTitle: asString(rawInline.topic_title) ?? primaryTopic.title,
      topicGist: asString(rawInline.topic_gist),
      prevSummary: asString(rawInline.prev_summary),
      escalationWhy: asString(esc?.why) ?? asString(rawInline.escalation_why),
    };
  }

  return {
    id: question.id,
    token: question.token,
    topicId: question.topic_id,
    projectId: question.project_id,
    askerRole: question.project_id ? 'lead' : 'topic',
    highRisk: Boolean(extra?.high_risk ?? extra?.highRisk),
    title: subTitle || question.title,
    subQuestionKey,
    summary: summaryText,
    sources: resolved.items,
    sourcesOmitted: resolved.omitted,
    sourceLabel: resolved.label,
    inlineContext,
    decisionPack,
    options,
  };
}

/** 从 EntityStore.tables.timer 投影在线守候项（严格不把 next_at 充当 set_at）。 */
export function projectOnlineWatchersFromStore(store: EntityStore): WatcherItem[] {
  const internal = store as unknown as {
    tables?: { timer?: ReadonlyMap<string, TimerEntity> };
  };
  const timerMap = internal.tables?.timer;
  if (!(timerMap instanceof Map) || timerMap.size === 0) return [];

  const items: WatcherItem[] = [];
  for (const timer of timerMap.values()) {
    if (timer.status === 'done' || timer.status === 'cancelled' || timer.status === 'stopped') {
      continue;
    }
    const extra = asRecord(timer);
    const bgId =
      asString(extra?.bg_id) ??
      asString(extra?.bgId) ??
      (timer.kind === 'bg' && timer.id.startsWith('bg-') ? timer.id : undefined);
    const rawSetAt = extra?.set_at ?? extra?.setAt;
    const setAt =
      typeof rawSetAt === 'number' && Number.isFinite(rawSetAt) && rawSetAt > 0
        ? rawSetAt
        : undefined;
    const nextAt =
      typeof timer.next_at === 'number' && Number.isFinite(timer.next_at) && timer.next_at > 0
        ? timer.next_at
        : null;
    const scheduleHint = nextAt
      ? `计划于 ${new Date(nextAt * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })}`
      : undefined;

    items.push({
      id: timer.id,
      kind: timer.kind,
      topicId: timer.topic_id ?? null,
      bgId,
      setAt,
      title: timer.title || (timer.kind === 'bg' ? '后台长命令' : timer.kind === 'revisit' ? '定时回看' : '周期任务'),
      statusText:
        timer.kind === 'bg'
          ? '后台运行中'
          : timer.kind === 'revisit'
            ? setAt !== undefined
              ? '等待到点回看'
              : '等待到点回看（待服务端提供预约时间戳后支持在线取消）'
            : '周期巡检',
      scheduleHint,
      canStop:
        timer.kind === 'bg'
          ? Boolean(timer.topic_id && bgId)
          : timer.kind === 'revisit'
            ? Boolean(timer.topic_id && setAt !== undefined)
            : false,
      rev: timer.rev,
    });
  }
  return items;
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
      shortTitle: truncateByCodePoints(t.title || '话题', 12).text,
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

  const projectExtra = asRecord(project);
  const leadTopicId =
    asString(extra?.lead_topic_id) ??
    asString(extra?.lead_topic_key) ??
    asString(projectExtra?.lead_topic_id) ??
    asString(projectExtra?.lead_topic_key) ??
    null;

  return {
    projectId: project.id,
    leadTopicId,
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
