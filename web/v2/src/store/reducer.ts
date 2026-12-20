/**
 * 纯派生索引计算与分域增量重算助手，供 EntityStore 在 bootstrap 和增量 delta 时复用。
 */
import type {
  ProjectEntity,
  QuestionEntity,
  TopicDeskEntity,
  TopicEntity,
  TurnEntity,
} from '@v2/shared';
import type { StoreIndices } from './schema';

const ACTIVE_TURN_STATUSES = new Set(['running', 'queued', 'cancel_requested']);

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
    list.sort((a, b) => a.started_at - b.started_at || a.id.localeCompare(b.id));
    topicTurnIds.set(
      topicId,
      Object.freeze(list.map((item) => item.id)),
    );
  }

  activeRuns.sort((a, b) => b.started_at - a.started_at || a.id.localeCompare(b.id));
  return {
    topicTurnIds,
    activeRunIds: Object.freeze(activeRuns.map((t) => t.id)),
  };
}

export function buildQuestionIndices(questions: ReadonlyMap<string, QuestionEntity>): {
  pendingQuestionIds: readonly string[];
} {
  const pendingQuestions = Array.from(questions.values())
    .filter((q) => q.status === 'open')
    .sort((a, b) => b.created_at - a.created_at || a.id.localeCompare(b.id));
  return {
    pendingQuestionIds: Object.freeze(pendingQuestions.map((q) => q.id)),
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

  return {
    ...topicPart,
    ...projectPart,
    ...turnPart,
    ...questionPart,
  };
}
