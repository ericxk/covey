/**
 * 纯派生索引计算与局部结构比较助手，供 EntityStore 在 bootstrap 和增量 delta 时复用。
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
): boolean {
  const desk = desks.get(topic.id);
  if (desk) return desk.in_desk && !desk.closed;
  return !topic.dismissed && topic.custody === 'owner';
}

export function isTurnActive(turn: TurnEntity): boolean {
  return ACTIVE_TURN_STATUSES.has(turn.status);
}

export function buildAllIndices(tables: {
  topics: ReadonlyMap<string, TopicEntity>;
  topicDesks: ReadonlyMap<string, TopicDeskEntity>;
  projects: ReadonlyMap<string, ProjectEntity>;
  turns: ReadonlyMap<string, TurnEntity>;
  questions: ReadonlyMap<string, QuestionEntity>;
}): StoreIndices {
  const byNumber = new Map<number, string>();
  const projectTopicBuckets = new Map<string, TopicEntity[]>();
  const sortedTopics = Array.from(tables.topics.values()).sort(sortTopicsByActivity);

  const deskTopicIds: string[] = [];
  const pinnedTopicIds: string[] = [];
  const allTopicIds: string[] = [];

  for (const topic of sortedTopics) {
    allTopicIds.push(topic.id);
    if (typeof topic.number === 'number' && topic.number >= 1) {
      byNumber.set(Math.trunc(topic.number), topic.id);
    }
    if (topic.pinned_at !== null && topic.pinned_at > 0) {
      pinnedTopicIds.push(topic.id);
    }
    if (isTopicInDesk(topic, tables.topicDesks)) {
      deskTopicIds.push(topic.id);
    }
    if (topic.project_id) {
      const bucket = projectTopicBuckets.get(topic.project_id) ?? [];
      bucket.push(topic);
      projectTopicBuckets.set(topic.project_id, bucket);
    }
  }

  const projectTopicIds = new Map<string, readonly string[]>();
  for (const [projectId, list] of projectTopicBuckets.entries()) {
    projectTopicIds.set(
      projectId,
      Object.freeze(list.map((item) => item.id)),
    );
  }

  const projectIds = Object.freeze(
    Array.from(tables.projects.values())
      .sort(sortProjects)
      .map((item) => item.id),
  );

  const topicTurnBuckets = new Map<string, TurnEntity[]>();
  const activeRuns: TurnEntity[] = [];
  for (const turn of tables.turns.values()) {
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

  const pendingQuestions = Array.from(tables.questions.values())
    .filter((q) => q.status === 'open')
    .sort((a, b) => b.created_at - a.created_at || a.id.localeCompare(b.id));

  return {
    byNumber,
    deskTopicIds: Object.freeze(deskTopicIds),
    pinnedTopicIds: Object.freeze(pinnedTopicIds),
    allTopicIds: Object.freeze(allTopicIds),
    projectIds,
    projectTopicIds,
    topicTurnIds,
    pendingQuestionIds: Object.freeze(pendingQuestions.map((q) => q.id)),
    activeRunIds: Object.freeze(activeRuns.map((t) => t.id)),
  };
}
