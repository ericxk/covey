/**
 * 纯派生索引计算、列表 tone 推导与分域增量重算助手，供 EntityStore 在 bootstrap 和增量 delta 时复用。
 */
import type {
  AccountEntity,
  PageOpEntity,
  ProjectEntity,
  QuestionEntity,
  TimerEntity,
  ToneKey,
  TopicDeskEntity,
  TopicEntity,
  TurnEntity,
} from '@v2/shared';
import type { StoreIndices } from './schema';

const ACTIVE_TURN_STATUSES = new Set(['running', 'queued', 'waiting_workspace', 'cancel_requested']);
const PENDING_QUESTION_STATUSES = new Set(['open', 'submitting', 'uncertain']);

export function sameStringArray(a: readonly string[] | undefined, b: readonly string[]): boolean {
  if (!a || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

export function sortTopicsByActivity(a: TopicEntity, b: TopicEntity): number {
  const pinA = a.pinned_at ?? 0;
  const pinB = b.pinned_at ?? 0;
  if (pinA !== pinB) return pinB - pinA;
  if (a.updated_at !== b.updated_at) return b.updated_at - a.updated_at;
  return a.id.localeCompare(b.id);
}

export function sortProjects(a: ProjectEntity, b: ProjectEntity): number {
  if (a.pending_count !== b.pending_count) return b.pending_count - a.pending_count;
  if (a.updated_at !== b.updated_at) return b.updated_at - a.updated_at;
  return a.id.localeCompare(b.id);
}

export function isTopicInDesk(
  topic: TopicEntity,
  desks: ReadonlyMap<string, TopicDeskEntity>,
  resolveDesk?: (topicId: string) => TopicDeskEntity | undefined,
): boolean {
  const desk = resolveDesk ? resolveDesk(topic.id) : desks.get(topic.id);
  if (desk) return desk.in_desk && !desk.closed;
  return !topic.dismissed && topic.custody === 'owner';
}

export function isTurnActive(turn: TurnEntity): boolean {
  return ACTIVE_TURN_STATUSES.has(turn.status);
}

export function isQuestionPending(question: Pick<QuestionEntity, 'status'>): boolean {
  return PENDING_QUESTION_STATUSES.has(question.status);
}

function turnOrderTimestamp(turn: TurnEntity): number {
  if (typeof turn.created_at === 'number' && Number.isFinite(turn.created_at) && turn.created_at > 0) {
    return turn.created_at;
  }
  if (typeof turn.started_at === 'number' && Number.isFinite(turn.started_at) && turn.started_at > 0) {
    return turn.started_at;
  }
  if (typeof turn.updated_at === 'number' && Number.isFinite(turn.updated_at) && turn.updated_at > 0) {
    return turn.updated_at;
  }
  return 0;
}

function turnNumericJobId(turn: TurnEntity): number {
  const raw = turn.job_id;
  if (typeof raw === 'number' && Number.isSafeInteger(raw) && raw > 0) return raw;
  if (typeof raw === 'string' && /^[1-9]\d*$/u.test(raw.trim())) return Number(raw.trim());
  return 0;
}

export function compareTurnsChronological(a: TurnEntity, b: TurnEntity): number {
  const ta = turnOrderTimestamp(a);
  const tb = turnOrderTimestamp(b);
  if (ta !== tb) return ta - tb;
  const ja = turnNumericJobId(a);
  const jb = turnNumericJobId(b);
  if (ja !== jb) return ja - jb;
  return a.id.localeCompare(b.id);
}

/**
 * 列表 tone 前端推导（严格对齐 Covey 2.0 附录 A4，主进程离线时列表仍准）：
 * 排除 merged_into_job_id != null 与 never_started === true 的记录后，从上往下先中先算：
 * 1. 有 open / uncertain 问题卡，或最新任务为 waiting_user → waiting
 * 2. 有 running / cancel_requested → running
 * 3. 有 queued / waiting_workspace → queued
 * 4. 最新任务为 failed / interrupted → stopped
 * 5. 最新任务为 cancelled → cancelled
 * 6. 最新任务为 done / continued → done
 * 7. 否则 → idle（若本地尚无任何任务与问题卡记录，则回退服务端给出的 fallbackTone 或 idle）
 */
export function computeTopicTone(
  turns: readonly TurnEntity[],
  questions: readonly QuestionEntity[],
  fallbackTone?: ToneKey,
): ToneKey {
  if (turns.length === 0 && questions.length === 0) {
    return fallbackTone ?? 'idle';
  }

  for (const q of questions) {
    if (q.status === 'open' || q.status === 'uncertain') {
      return 'waiting';
    }
  }

  const validTurns = turns.filter((t) => {
    const merged = t.merged_into_job_id;
    const isMerged = merged !== null && merged !== undefined && String(merged).trim() !== '';
    return !isMerged && t.never_started !== true;
  });

  if (validTurns.length === 0) {
    return 'idle';
  }

  let latest = validTurns[0];
  let hasRunning = false;
  let hasQueued = false;
  for (const t of validTurns) {
    if (compareTurnsChronological(latest, t) < 0) {
      latest = t;
    }
    if (t.status === 'running' || t.status === 'cancel_requested') {
      hasRunning = true;
    } else if (t.status === 'queued' || t.status === 'waiting_workspace') {
      hasQueued = true;
    }
  }

  if (latest.status === 'waiting_user') return 'waiting';
  if (hasRunning) return 'running';
  if (hasQueued) return 'queued';
  if (latest.status === 'failed' || latest.status === 'interrupted') return 'stopped';
  if (latest.status === 'cancelled') return 'cancelled';
  if (latest.status === 'done' || latest.status === 'continued') return 'done';
  return 'idle';
}

export interface TopicDomainIndices {
  byNumber: ReadonlyMap<number, string>;
  deskTopicIds: readonly string[];
  pinnedTopicIds: readonly string[];
  allTopicIds: readonly string[];
  projectTopicIds: ReadonlyMap<string, readonly string[]>;
}

export function buildTopicIndices(
  topics: ReadonlyMap<string, TopicEntity>,
  topicDesks: ReadonlyMap<string, TopicDeskEntity>,
  opts?: {
    resolveTopic?: (topic: TopicEntity) => TopicEntity;
    resolveDesk?: (topicId: string) => TopicDeskEntity | undefined;
  },
): TopicDomainIndices {
  const byNumber = new Map<number, string>();
  const projectTopicBuckets = new Map<string, TopicEntity[]>();
  const list: TopicEntity[] = [];
  for (const raw of topics.values()) {
    list.push(opts?.resolveTopic ? opts.resolveTopic(raw) : raw);
  }
  list.sort(sortTopicsByActivity);

  const deskTopicIds: string[] = [];
  const pinnedTopicIds: string[] = [];
  const allTopicIds: string[] = [];

  for (const topic of list) {
    allTopicIds.push(topic.id);
    if (typeof topic.number === 'number' && Number.isFinite(topic.number) && topic.number >= 1) {
      const num = Math.trunc(topic.number);
      // 列表已按活跃度降序排列，重复编号保留最活跃的话题
      if (!byNumber.has(num)) {
        byNumber.set(num, topic.id);
      }
    }
    if (topic.pinned_at !== null && Number.isFinite(topic.pinned_at) && topic.pinned_at > 0) {
      pinnedTopicIds.push(topic.id);
    }
    if (isTopicInDesk(topic, topicDesks, opts?.resolveDesk)) {
      deskTopicIds.push(topic.id);
    }
    if (topic.project_id) {
      const bucket = projectTopicBuckets.get(topic.project_id) ?? [];
      bucket.push(topic);
      projectTopicBuckets.set(topic.project_id, bucket);
    }
  }

  const projectTopicIds = new Map<string, readonly string[]>();
  for (const [projectId, bucket] of projectTopicBuckets.entries()) {
    projectTopicIds.set(
      projectId,
      Object.freeze(bucket.map((item) => item.id)),
    );
  }

  return {
    byNumber,
    deskTopicIds: Object.freeze(deskTopicIds),
    pinnedTopicIds: Object.freeze(pinnedTopicIds),
    allTopicIds: Object.freeze(allTopicIds),
    projectTopicIds,
  };
}

export function buildProjectIndices(projects: ReadonlyMap<string, ProjectEntity>): {
  projectIds: readonly string[];
} {
  return {
    projectIds: Object.freeze(
      Array.from(projects.values())
        .sort(sortProjects)
        .map((item) => item.id),
    ),
  };
}

export function buildTurnIndices(turns: ReadonlyMap<string, TurnEntity>): {
  topicTurnIds: ReadonlyMap<string, readonly string[]>;
  activeRunIds: readonly string[];
} {
  const topicTurnBuckets = new Map<string, TurnEntity[]>();
  const activeRuns: TurnEntity[] = [];
  for (const turn of turns.values()) {
    const bucket = topicTurnBuckets.get(turn.topic_id) ?? [];
    bucket.push(turn);
    topicTurnBuckets.set(turn.topic_id, bucket);
    if (isTurnActive(turn)) {
      activeRuns.push(turn);
    }
  }

  const topicTurnIds = new Map<string, readonly string[]>();
  for (const [topicId, list] of topicTurnBuckets.entries()) {
    list.sort(compareTurnsChronological);
    topicTurnIds.set(
      topicId,
      Object.freeze(list.map((item) => item.id)),
    );
  }

  activeRuns.sort((a, b) => compareTurnsChronological(b, a));
  return {
    topicTurnIds,
    activeRunIds: Object.freeze(activeRuns.map((t) => t.id)),
  };
}

export function buildQuestionIndices(questions: ReadonlyMap<string, QuestionEntity>): {
  pendingQuestionIds: readonly string[];
  topicQuestionIds: ReadonlyMap<string, readonly string[]>;
} {
  const pendingQuestions: QuestionEntity[] = [];
  const byTopic = new Map<string, QuestionEntity[]>();

  for (const q of questions.values()) {
    if (q.status === 'held') continue;
    if (PENDING_QUESTION_STATUSES.has(q.status)) {
      pendingQuestions.push(q);
    }
    if (q.topic_id) {
      const bucket = byTopic.get(q.topic_id) ?? [];
      bucket.push(q);
      byTopic.set(q.topic_id, bucket);
    }
  }

  pendingQuestions.sort((a, b) => b.created_at - a.created_at || a.id.localeCompare(b.id));

  const topicQuestionIds = new Map<string, readonly string[]>();
  for (const [topicId, list] of byTopic.entries()) {
    list.sort((a, b) => b.created_at - a.created_at || a.id.localeCompare(b.id));
    topicQuestionIds.set(
      topicId,
      Object.freeze(list.map((q) => q.id)),
    );
  }

  return {
    pendingQuestionIds: Object.freeze(pendingQuestions.map((q) => q.id)),
    topicQuestionIds,
  };
}

export function buildPageOpIndices(pageOps: ReadonlyMap<string, PageOpEntity>): {
  topicPageOpIds: ReadonlyMap<string, readonly string[]>;
  allPageOpIds: readonly string[];
} {
  const all = Array.from(pageOps.values());
  const byTopic = new Map<string, PageOpEntity[]>();
  for (const op of all) {
    if (!op.topic_id) continue;
    const bucket = byTopic.get(op.topic_id) ?? [];
    bucket.push(op);
    byTopic.set(op.topic_id, bucket);
  }

  const compareAsc = (a: PageOpEntity, b: PageOpEntity): number =>
    (a.n || 0) - (b.n || 0) ||
    (a.created_at || 0) - (b.created_at || 0) ||
    a.id.localeCompare(b.id);

  const topicPageOpIds = new Map<string, readonly string[]>();
  for (const [topicId, list] of byTopic.entries()) {
    list.sort(compareAsc);
    topicPageOpIds.set(
      topicId,
      Object.freeze(list.map((op) => op.id)),
    );
  }

  all.sort((a, b) => compareAsc(b, a));
  return {
    topicPageOpIds,
    allPageOpIds: Object.freeze(all.map((op) => op.id)),
  };
}

export function buildAccountIndices(accounts: ReadonlyMap<string, AccountEntity>): {
  accountIds: readonly string[];
} {
  const list = Array.from(accounts.values()).sort(
    (a, b) =>
      (a.harness ?? '').localeCompare(b.harness ?? '') ||
      (a.provider ?? '').localeCompare(b.provider ?? '') ||
      a.id.localeCompare(b.id),
  );
  return {
    accountIds: Object.freeze(list.map((item) => item.id)),
  };
}

export function buildTimerIndices(timers: ReadonlyMap<string, TimerEntity>): {
  timerIds: readonly string[];
} {
  const kindRank = (kind: TimerEntity['kind']): number => (kind === 'bg' ? 0 : kind === 'revisit' ? 1 : 2);
  const list = Array.from(timers.values()).sort(
    (a, b) =>
      kindRank(a.kind) - kindRank(b.kind) ||
      (a.next_at ?? Number.MAX_SAFE_INTEGER) - (b.next_at ?? Number.MAX_SAFE_INTEGER) ||
      a.id.localeCompare(b.id),
  );
  return {
    timerIds: Object.freeze(list.map((item) => item.id)),
  };
}

/** 当仅单条话题活跃时间变动时，线性微调有序 ID 数组位置；位置不变时零拷贝返回原数组。 */
export function repositionTopicId(
  ids: readonly string[],
  topicId: string,
  getTopic: (id: string) => TopicEntity | undefined,
): readonly string[] {
  const oldIdx = ids.indexOf(topicId);
  if (oldIdx < 0) return ids;
  const target = getTopic(topicId);
  if (!target) return ids;

  const prevTopic = oldIdx > 0 ? getTopic(ids[oldIdx - 1]) : undefined;
  const nextTopic = oldIdx + 1 < ids.length ? getTopic(ids[oldIdx + 1]) : undefined;
  const afterPrev = !prevTopic || sortTopicsByActivity(prevTopic, target) <= 0;
  const beforeNext = !nextTopic || sortTopicsByActivity(target, nextTopic) <= 0;
  if (afterPrev && beforeNext) return ids;

  const without = ids.slice();
  without.splice(oldIdx, 1);

  let lo = 0;
  let hi = without.length;
  while (lo < hi) {
    const mid = (lo + hi) >>> 1;
    const midTopic = getTopic(without[mid]);
    if (!midTopic || sortTopicsByActivity(midTopic, target) <= 0) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  without.splice(lo, 0, topicId);
  return Object.freeze(without);
}

export function buildAllIndices(tables: {
  topics: ReadonlyMap<string, TopicEntity>;
  topicDesks: ReadonlyMap<string, TopicDeskEntity>;
  projects: ReadonlyMap<string, ProjectEntity>;
  turns: ReadonlyMap<string, TurnEntity>;
  questions: ReadonlyMap<string, QuestionEntity>;
  pageOps?: ReadonlyMap<string, PageOpEntity>;
  accounts?: ReadonlyMap<string, AccountEntity>;
  timers?: ReadonlyMap<string, TimerEntity>;
  resolveTopic?: (topic: TopicEntity) => TopicEntity;
  resolveDesk?: (topicId: string) => TopicDeskEntity | undefined;
}): StoreIndices {
  const topicPart = buildTopicIndices(tables.topics, tables.topicDesks, {
    resolveTopic: tables.resolveTopic,
    resolveDesk: tables.resolveDesk,
  });
  const projectPart = buildProjectIndices(tables.projects);
  const turnPart = buildTurnIndices(tables.turns);
  const questionPart = buildQuestionIndices(tables.questions);
  const pageOpPart = buildPageOpIndices(tables.pageOps ?? new Map());
  const accountPart = buildAccountIndices(tables.accounts ?? new Map());
  const timerPart = buildTimerIndices(tables.timers ?? new Map());

  return {
    ...topicPart,
    ...projectPart,
    ...turnPart,
    ...questionPart,
    ...pageOpPart,
    ...accountPart,
    ...timerPart,
  };
}
