/**
 * 同专项兄弟话题翻页与并行委派进度卡纯逻辑（零 React / DOM 依赖）：
 * - 按稳定序号（T 号升序，无号按 id 升序）排布同专项非退役话题，翻页 ← 2 / 3 → 不会因活动刷新乱跳；
 * - 汇总真实状态计数与分段进度条，不造假模型、不造假耗时；
 * - 默认优先露出当前话题与活跃/待处理/出错兄弟，超出折叠上限时显式标明其余条数，绝不静默截尾。
 */
import type { ProjectEntity, ToneKey, TopicEntity, TurnEntity } from '@v2/shared';
import { formatObservedModelName } from './composerLogic';
import { extractNumericJobIdFromTurn } from '../runtime/onlineDetail';

export const DEFAULT_VISIBLE_SIBLINGS = 4 as const;

export interface SiblingBatchItem {
  readonly topic: TopicEntity;
  readonly tone: ToneKey;
  readonly isCurrent: boolean;
  readonly latestTurn: TurnEntity | null;
  readonly runningTurn: TurnEntity | null;
  readonly runningJobId: string;
  readonly modelLabel: string | null;
  readonly durationSec: number | null;
}

export interface ProgressBarSegment {
  readonly key: 'done' | 'running' | 'waiting' | 'stopped' | 'other';
  readonly count: number;
  readonly pct: number;
}

export interface SiblingBatchModel {
  readonly project: ProjectEntity;
  readonly ordered: readonly SiblingBatchItem[];
  readonly total: number;
  readonly currentIndex: number;
  readonly prevTopic: TopicEntity | null;
  readonly nextTopic: TopicEntity | null;
  readonly doneCount: number;
  readonly runningCount: number;
  readonly waitingCount: number;
  readonly stoppedCount: number;
  readonly hasActiveWork: boolean;
  readonly segments: readonly ProgressBarSegment[];
  readonly prioritized: readonly SiblingBatchItem[];
}

function compareTopicsStable(a: TopicEntity, b: TopicEntity): number {
  const numA = typeof a.number === 'number' && Number.isFinite(a.number) && a.number > 0 ? a.number : null;
  const numB = typeof b.number === 'number' && Number.isFinite(b.number) && b.number > 0 ? b.number : null;
  if (numA !== null && numB !== null && numA !== numB) {
    return numA - numB;
  }
  if (numA !== null && numB === null) return -1;
  if (numA === null && numB !== null) return 1;
  return a.id.localeCompare(b.id);
}

function tonePriority(item: SiblingBatchItem): number {
  if (item.isCurrent) return 0;
  if (item.tone === 'running') return 1;
  if (item.tone === 'waiting' || item.tone === 'stuck') return 2;
  if (item.tone === 'stopped') return 3;
  if (item.tone === 'queued') return 4;
  if (item.tone === 'result') return 5;
  if (item.tone === 'done') return 6;
  return 7;
}

function resolveTurnDuration(turn: TurnEntity | null): number | null {
  if (!turn) return null;
  if (
    typeof turn.started_at === 'number' &&
    typeof turn.finished_at === 'number' &&
    turn.started_at > 0 &&
    turn.finished_at >= turn.started_at
  ) {
    return Math.round(turn.finished_at - turn.started_at);
  }
  return null;
}

export function buildSiblingBatch(params: {
  currentTopicId: string;
  project: ProjectEntity | null | undefined;
  topics: readonly TopicEntity[];
  tonesByTopicId: ReadonlyMap<string, ToneKey>;
  turnsByTopicId: ReadonlyMap<string, readonly TurnEntity[]>;
}): SiblingBatchModel | null {
  if (!params.project) return null;
  const activeTopics = params.topics.filter((t) => !t.retired && t.project_id === params.project!.id);
  if (activeTopics.length < 2) return null;

  const sorted = [...activeTopics].sort(compareTopicsStable);
  let doneCount = 0;
  let runningCount = 0;
  let waitingCount = 0;
  let stoppedCount = 0;
  let otherCount = 0;

  const ordered: SiblingBatchItem[] = sorted.map((topic) => {
    const tone = params.tonesByTopicId.get(topic.id) ?? topic.tone ?? 'idle';
    const turns = params.turnsByTopicId.get(topic.id) ?? [];
    let runningTurn: TurnEntity | null = null;
    let latestTurn: TurnEntity | null = null;
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const t = turns[i];
      if (!latestTurn) latestTurn = t;
      if (!runningTurn && (t.status === 'running' || t.status === 'cancel_requested')) {
        runningTurn = t;
      }
    }
    const modelSource = runningTurn?.model || latestTurn?.model || '';
    const modelLabel = modelSource.trim() ? formatObservedModelName(modelSource) : null;
    const runningJobId =
      runningTurn && runningTurn.status === 'running'
        ? extractNumericJobIdFromTurn(runningTurn)
        : '';

    if (tone === 'done' || tone === 'result') doneCount += 1;
    else if (tone === 'running') runningCount += 1;
    else if (tone === 'waiting' || tone === 'stuck') waitingCount += 1;
    else if (tone === 'stopped') stoppedCount += 1;
    else otherCount += 1;

    return {
      topic,
      tone,
      isCurrent: topic.id === params.currentTopicId,
      latestTurn,
      runningTurn,
      runningJobId,
      modelLabel,
      durationSec: resolveTurnDuration(runningTurn ?? latestTurn),
    };
  });

  const currentIndex = ordered.findIndex((item) => item.isCurrent);
  const total = ordered.length;
  const prevTopic = currentIndex > 0 ? ordered[currentIndex - 1].topic : null;
  const nextTopic =
    currentIndex >= 0 && currentIndex < total - 1 ? ordered[currentIndex + 1].topic : null;

  const rawSegments: Array<{ key: ProgressBarSegment['key']; count: number }> = [
    { key: 'done', count: doneCount },
    { key: 'running', count: runningCount },
    { key: 'waiting', count: waitingCount },
    { key: 'stopped', count: stoppedCount },
    { key: 'other', count: otherCount },
  ];
  const segments: ProgressBarSegment[] = rawSegments
    .filter((s) => s.count > 0)
    .map((s) => ({
      key: s.key,
      count: s.count,
      pct: Math.round((s.count / total) * 1000) / 10,
    }));

  const prioritized = [...ordered].sort((a, b) => {
    const diff = tonePriority(a) - tonePriority(b);
    if (diff !== 0) return diff;
    return compareTopicsStable(a.topic, b.topic);
  });

  return {
    project: params.project,
    ordered,
    total,
    currentIndex,
    prevTopic,
    nextTopic,
    doneCount,
    runningCount,
    waitingCount,
    stoppedCount,
    hasActiveWork: runningCount > 0 || waitingCount > 0 || stoppedCount > 0,
    segments,
    prioritized,
  };
}
