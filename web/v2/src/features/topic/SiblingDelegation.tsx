/**
 * 同批兄弟翻页条（← 2 / 3 →）与并行子话题委派进度卡（SiblingDelegation）：
 * - 窄订阅隔离：翻页条与折叠态只订阅稳定排序后的 index:projectTopics:<projectId> 编号快照，
 *   同专项其他话题高频刷 title / updated_at / turn 时零重渲染；
 * - 存在负责人委派子话题（custody === 'lead'）时默认展开并行委派进度卡，普通同专项话题收成 1 行按需展开；
 * - 全部绑定真实 EntityStore 实体，无模型/耗时记录时诚实降级，仅在存在正整数在跑 job_id 时露出真实「停止」按钮。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import {
  ArrowRight,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  GitBranch,
  Loader2,
  Square,
} from 'lucide-react';
import { toast } from 'sonner';
import { formatHubErrorMessage } from '@v2/net';
import {
  STATE_LOOK,
  type ProjectEntity,
  type ToneKey,
  type TopicEntity,
  type TurnEntity,
} from '@v2/shared';
import { sameStringArray, useProjectTopicIds, useStore, useTopic, useTopicTone } from '@v2/store';
import { Badge, Button, cn, Popover, PopoverContent, PopoverTrigger } from '@v2/ui';
import { buildTopicPath } from '../../routeTable';
import { useSharedSecondClock } from '../runtime/clock';
import { formatDurationSeconds, formatRelativeTime } from '../runtime/liveStages';
import { getTopicStatusDotClass } from '../runtime/sharedHelpers';
import { useEntitiesByIds } from '../runtime/storeHooks';
import { useIsStopping, useWorkspace } from '../runtime/WorkspaceContext';
import {
  buildSiblingBatch,
  DEFAULT_VISIBLE_SIBLINGS,
  type SiblingBatchItem,
} from './siblingDelegationLogic';

interface StableSiblingSummary {
  readonly orderedIds: readonly string[];
  readonly total: number;
  readonly currentIndex: number;
  readonly prevId: string | null;
  readonly nextId: string | null;
  readonly hasLeadDelegation: boolean;
}

const EMPTY_SUMMARY: StableSiblingSummary = Object.freeze({
  orderedIds: Object.freeze([]),
  total: 0,
  currentIndex: -1,
  prevId: null,
  nextId: null,
  hasLeadDelegation: false,
});

function compareTopicEntitiesStable(a: TopicEntity, b: TopicEntity): number {
  const numA =
    typeof a.number === 'number' && Number.isFinite(a.number) && a.number > 0 ? a.number : null;
  const numB =
    typeof b.number === 'number' && Number.isFinite(b.number) && b.number > 0 ? b.number : null;
  if (numA !== null && numB !== null && numA !== numB) return numA - numB;
  if (numA !== null && numB === null) return -1;
  if (numA === null && numB !== null) return 1;
  return a.id.localeCompare(b.id);
}

/**
 * 稳定顺序窄快照：仅在同专项非退役话题集合、稳定 T 号顺序或是否存在负责人委派变化时才变更引用，
 * 彻底屏蔽同专项其他话题高频 updated_at / title / turn 刷新造成的无意义重渲染。
 */
function useStableProjectSiblings(
  projectId: string,
  currentTopicId: string,
): StableSiblingSummary {
  const store = useStore();
  const cacheRef = React.useRef<{
    projectId: string;
    currentTopicId: string;
    value: StableSiblingSummary;
  }>({
    projectId: '',
    currentTopicId: '',
    value: EMPTY_SUMMARY,
  });

  const subscribe = React.useCallback(
    (listener: () => void) => {
      if (!projectId) return () => undefined;
      return store.subscribeKey(`index:projectTopics:${projectId}`, listener);
    },
    [projectId, store],
  );

  const getSnapshot = React.useCallback((): StableSiblingSummary => {
    if (!projectId) return EMPTY_SUMMARY;
    const rawIds = store.getProjectTopicIds(projectId);
    const active: TopicEntity[] = [];
    let hasLeadDelegation = false;
    for (const id of rawIds) {
      const t = store.getEntity('topic', id);
      if (!t || t.retired || t.project_id !== projectId) continue;
      active.push(t);
      if (t.custody === 'lead') hasLeadDelegation = true;
    }
    active.sort(compareTopicEntitiesStable);
    const orderedIds = active.map((t) => t.id);
    const total = orderedIds.length;
    const currentIndex = orderedIds.indexOf(currentTopicId);
    const prevId = currentIndex > 0 ? orderedIds[currentIndex - 1] : null;
    const nextId = currentIndex >= 0 && currentIndex < total - 1 ? orderedIds[currentIndex + 1] : null;

    const prev = cacheRef.current;
    if (
      prev.projectId === projectId &&
      prev.currentTopicId === currentTopicId &&
      prev.value.total === total &&
      prev.value.currentIndex === currentIndex &&
      prev.value.prevId === prevId &&
      prev.value.nextId === nextId &&
      prev.value.hasLeadDelegation === hasLeadDelegation &&
      sameStringArray(prev.value.orderedIds, orderedIds)
    ) {
      return prev.value;
    }

    const next: StableSiblingSummary = Object.freeze({
      orderedIds: Object.freeze(orderedIds),
      total,
      currentIndex,
      prevId,
      nextId,
      hasLeadDelegation,
    });
    cacheRef.current = { projectId, currentTopicId, value: next };
    return next;
  }, [currentTopicId, projectId, store]);

  return React.useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/** 仅在下拉菜单或委派卡展开时才挂载的完整兄弟话题批次投影。 */
function useExpandedProjectSiblingBatch(
  currentTopicId: string,
  project: ProjectEntity,
): ReturnType<typeof buildSiblingBatch> {
  const store = useStore();
  const siblingIds = useProjectTopicIds(project.id);
  const topics = useEntitiesByIds('topic', siblingIds, true);

  const [tick, setTick] = React.useState(0);
  React.useEffect(() => {
    if (siblingIds.length === 0) return undefined;
    const bump = (): void => setTick((n) => n + 1);
    const unsubs: Array<() => void> = [];
    for (const tid of siblingIds) {
      unsubs.push(store.subscribeKey(`topicTone:${tid}`, bump));
      unsubs.push(store.subscribeKey(`index:topicTurns:${tid}`, bump));
    }
    return () => {
      for (const unsub of unsubs) unsub();
    };
  }, [siblingIds, store]);

  return React.useMemo(() => {
    void tick;
    if (topics.length < 2) return null;
    const tonesByTopicId = new Map<string, ToneKey>();
    const turnsByTopicId = new Map<string, readonly TurnEntity[]>();
    for (const t of topics) {
      tonesByTopicId.set(t.id, store.getTopicTone(t.id));
      const turnIds = store.getTopicTurnIds(t.id);
      if (turnIds.length > 0) {
        const list: TurnEntity[] = [];
        for (const id of turnIds) {
          const rec = store.getEntity('turn', id);
          if (rec) list.push(rec);
        }
        turnsByTopicId.set(t.id, list);
      }
    }
    return buildSiblingBatch({
      currentTopicId,
      project,
      topics,
      tonesByTopicId,
      turnsByTopicId,
    });
  }, [currentTopicId, project, store, tick, topics]);
}

function openTopicById(
  store: ReturnType<typeof useStore>,
  navigate: ReturnType<typeof useNavigate>,
  topicId: string,
): void {
  const topic = store.getEntity('topic', topicId);
  const path = buildTopicPath(topicId);
  store.openWorkTab({
    id: `topic:${topicId}`,
    path,
    title: topic?.title || (topic?.number ? `T${topic.number}` : '任务详情'),
    kind: 'topic',
    preview: true,
    topicNumber: topic?.number,
  });
  navigate(path);
}

/** 仅在点击来源胶囊时才挂载的同批话题速跳列表。 */
function SiblingJumpList({
  currentTopicId,
  project,
  onPick,
}: {
  currentTopicId: string;
  project: ProjectEntity;
  onPick: (topicId: string) => void;
}): React.ReactElement | null {
  const batch = useExpandedProjectSiblingBatch(currentTopicId, project);
  if (!batch) return null;
  return (
    <>
      <div className="px-2 py-1 text-[11px] font-semibold text-ink-3">
        同批关联话题（{batch.total} 个）
      </div>
      <div className="flex max-h-64 flex-col gap-0.5 overflow-y-auto">
        {batch.ordered.map((item) => {
          const look = STATE_LOOK[item.tone] ?? STATE_LOOK.idle;
          const dot = getTopicStatusDotClass(item.tone);
          return (
            <button
              key={item.topic.id}
              type="button"
              onClick={() => onPick(item.topic.id)}
              className={cn(
                'v2-focus flex min-h-9 w-full cursor-pointer items-center gap-2 rounded-[10px] border-0 px-2.5 py-1.5 text-left text-[12.5px] transition-colors pointer-coarse:min-h-(--v2-hit)',
                item.isCurrent
                  ? 'bg-brand-tint font-semibold text-brand-ink'
                  : 'bg-transparent text-ink hover:bg-hover',
              )}
            >
              <span className={cn('size-[7px] shrink-0 rounded-full', dot)} />
              {item.topic.number ? (
                <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
                  T{item.topic.number}
                </span>
              ) : null}
              <span className="min-w-0 flex-1 truncate">{item.topic.title || '未命名话题'}</span>
              <span className="shrink-0 text-[11px] text-ink-3">{look.word}</span>
            </button>
          );
        })}
      </div>
    </>
  );
}

/** 顶栏居中同批兄弟翻页条：由「专项」委派 [← 2 / 3 →]，点击来源胶囊可快速跳转同批任一话题。 */
export const SiblingTopicPager = React.memo(function SiblingTopicPager({
  currentTopicId,
  project,
  custody,
}: {
  currentTopicId: string;
  project: ProjectEntity | null | undefined;
  custody?: 'owner' | 'lead';
}): React.ReactElement | null {
  const store = useStore();
  const navigate = useNavigate();
  const summary = useStableProjectSiblings(project?.id ?? '', currentTopicId);
  const [menuOpen, setMenuOpen] = React.useState(false);

  if (!project || summary.total < 2 || summary.currentIndex < 0) return null;

  const sourceLabel =
    project.mode === 'group'
      ? `分组「${project.title}」`
      : custody === 'lead'
        ? `由「${project.title}」负责人推进`
        : `专项「${project.title}」`;

  return (
    <div
      data-sibling-pager="true"
      className="flex flex-wrap items-center justify-center gap-1.5 text-[12px]"
    >
      <div className="inline-flex max-w-full items-center gap-1 rounded-full border border-line bg-surface px-1.5 py-0.5 shadow-hairline">
        <Popover open={menuOpen} onOpenChange={setMenuOpen}>
          <PopoverTrigger
            render={
              <button
                type="button"
                data-sibling-source="true"
                className="v2-focus v2-hit inline-flex min-h-7 max-w-[210px] cursor-pointer items-center gap-1.5 rounded-full border-0 bg-transparent px-2 text-[12px] font-medium text-ink-2 transition-colors hover:bg-hover hover:text-ink sm:max-w-[320px]"
              >
                <GitBranch className="size-3.5 shrink-0 text-ink-3" />
                <span className="min-w-0 truncate">{sourceLabel}</span>
              </button>
            }
          />
          <PopoverContent
            side="bottom"
            align="center"
            sideOffset={8}
            className="w-[min(340px,calc(100vw-24px))] rounded-[16px] border border-line p-2"
          >
            {menuOpen ? (
              <SiblingJumpList
                currentTopicId={currentTopicId}
                project={project}
                onPick={(tid) => {
                  setMenuOpen(false);
                  if (tid !== currentTopicId) {
                    openTopicById(store, navigate, tid);
                  }
                }}
              />
            ) : null}
          </PopoverContent>
        </Popover>

        <span aria-hidden="true" className="h-3.5 w-px bg-line" />

        <div className="inline-flex items-center gap-0.5">
          <button
            type="button"
            disabled={!summary.prevId}
            data-sibling-prev="true"
            aria-label="上一个同批话题"
            title={summary.prevId ? '切换到上一个同批话题' : '已是第一个同批话题'}
            onClick={() => {
              if (summary.prevId) openTopicById(store, navigate, summary.prevId);
            }}
            className="v2-focus v2-hit inline-flex size-7 cursor-pointer items-center justify-center rounded-full border-0 bg-transparent text-ink-2 transition-colors hover:bg-hover hover:text-ink disabled:cursor-not-allowed disabled:opacity-35"
          >
            <ChevronLeft className="size-3.5" />
          </button>

          <span
            data-sibling-counter="true"
            className="px-1 font-mono text-[11.5px] font-medium text-ink-2 tabular-nums"
          >
            {summary.currentIndex + 1} / {summary.total}
          </span>

          <button
            type="button"
            disabled={!summary.nextId}
            data-sibling-next="true"
            aria-label="下一个同批话题"
            title={summary.nextId ? '切换到下一个同批话题' : '已是最后一个同批话题'}
            onClick={() => {
              if (summary.nextId) openTopicById(store, navigate, summary.nextId);
            }}
            className="v2-focus v2-hit inline-flex size-7 cursor-pointer items-center justify-center rounded-full border-0 bg-transparent text-ink-2 transition-colors hover:bg-hover hover:text-ink disabled:cursor-not-allowed disabled:opacity-35"
          >
            <ChevronRight className="size-3.5" />
          </button>
        </div>
      </div>
    </div>
  );
});

const LiveElapsedChip = React.memo(function LiveElapsedChip({
  startedAt,
}: {
  startedAt: number;
}): React.ReactElement {
  const nowSec = useSharedSecondClock(true);
  const elapsed = Math.max(0, Math.floor(nowSec - startedAt));
  return (
    <span className="font-mono text-[11px] text-ink-3 tabular-nums">
      {formatDurationSeconds(elapsed)}
    </span>
  );
});

const SiblingRowCard = React.memo(function SiblingRowCard({
  item,
  onOpen,
  onStop,
}: {
  item: SiblingBatchItem;
  onOpen: (topicId: string) => void;
  onStop: (topicId: string, jobId: string, jobKey: string, seenStatus: string) => Promise<void>;
}): React.ReactElement | null {
  const liveTopic = useTopic(item.topic.id) ?? item.topic;
  const tone = useTopicTone(item.topic.id);
  const runningTurn = item.runningTurn;
  const stopping = useIsStopping(item.runningJobId || runningTurn?.job_key || liveTopic.id);
  const [busyStop, setBusyStop] = React.useState(false);

  const look = STATE_LOOK[tone] ?? STATE_LOOK.idle;
  const dot = getTopicStatusDotClass(tone);
  const isRunning = tone === 'running' && Boolean(runningTurn);
  const canStop = Boolean(
    !item.isCurrent && isRunning && item.runningJobId && runningTurn?.status === 'running',
  );

  const metaParts: string[] = [];
  if (liveTopic.number) metaParts.push(`T${liveTopic.number}`);
  metaParts.push(liveTopic.custody === 'lead' ? '负责人推进' : '本人推进');
  if (item.modelLabel) metaParts.push(item.modelLabel);
  if (liveTopic.updated_at > 0 && !isRunning) {
    metaParts.push(formatRelativeTime(liveTopic.updated_at));
  }

  return (
    <div
      data-delegation-item={liveTopic.id}
      className={cn(
        'flex flex-col gap-2 rounded-ctl border px-3 py-2.5 transition-colors sm:flex-row sm:items-center sm:justify-between',
        item.isCurrent
          ? 'border-brand-line bg-brand-tint/40'
          : 'border-line bg-page/60 hover:border-line-strong',
      )}
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex min-w-0 flex-wrap items-center gap-1.5">
          <span className={cn('size-[7px] shrink-0 rounded-full', dot)} aria-hidden="true" />
          <span className="min-w-0 break-words text-[13px] font-medium text-ink">
            {liveTopic.title || (liveTopic.number ? `T${liveTopic.number}` : liveTopic.id)}
          </span>
          <Badge tone={look.tone}>
            {tone === 'running' ? <Loader2 className="v2-spin size-2.5" /> : null}
            <span>{look.word}</span>
          </Badge>
          {isRunning && runningTurn && runningTurn.started_at > 0 ? (
            <LiveElapsedChip startedAt={runningTurn.started_at} />
          ) : item.durationSec !== null ? (
            <span className="font-mono text-[11px] text-ink-3 tabular-nums">
              {formatDurationSeconds(item.durationSec)}
            </span>
          ) : null}
        </div>

        <div className="v2-meta-row text-[11.5px] text-ink-3">
          {metaParts.map((part, idx) => (
            <span
              key={`${idx}-${part}`}
              className={
                idx === 0 && part.startsWith('T') ? 'font-mono font-medium text-brand-ink' : undefined
              }
            >
              {part}
            </span>
          ))}
        </div>

        {liveTopic.summary ? (
          <p className="m-0 line-clamp-1 break-words text-[12px] text-ink-2">{liveTopic.summary}</p>
        ) : null}
      </div>

      <div className="flex shrink-0 items-center gap-1.5 self-end sm:self-center">
        {canStop && runningTurn ? (
          <Button
            variant="secondary"
            size="sm"
            disabled={stopping || busyStop}
            data-delegation-stop={liveTopic.id}
            onClick={() => {
              setBusyStop(true);
              void onStop(
                liveTopic.id,
                item.runningJobId,
                runningTurn.job_key,
                runningTurn.status,
              ).finally(() => setBusyStop(false));
            }}
          >
            <Square className="size-3 fill-current" />
            <span>{stopping || busyStop ? '正在停…' : '停止'}</span>
          </Button>
        ) : null}

        {item.isCurrent ? (
          <span className="inline-flex h-7 items-center rounded-full border border-brand-line bg-brand-tint px-2.5 text-[11.5px] font-medium text-brand-ink">
            当前话题
          </span>
        ) : (
          <Button
            variant="secondary"
            size="sm"
            data-delegation-open={liveTopic.id}
            onClick={() => onOpen(liveTopic.id)}
          >
            <span>打开对话</span>
            <ArrowRight className="size-3" />
          </Button>
        )}
      </div>
    </div>
  );
});

const SEGMENT_COLORS: Record<'done' | 'running' | 'waiting' | 'stopped' | 'other', string> = {
  done: 'bg-ok',
  running: 'bg-brand',
  waiting: 'bg-warn',
  stopped: 'bg-err',
  other: 'bg-line-strong',
};

/** 展开态内部容器：仅在卡片处于展开态时挂载，订阅同专项兄弟实体。 */
function ExpandedDelegationBody({
  currentTopicId,
  project,
  onCollapse,
}: {
  currentTopicId: string;
  project: ProjectEntity;
  onCollapse: () => void;
}): React.ReactElement | null {
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();
  const batch = useExpandedProjectSiblingBatch(currentTopicId, project);
  const [showAll, setShowAll] = React.useState(false);

  React.useEffect(() => {
    setShowAll(false);
  }, [project.id]);

  const handleOpen = React.useCallback(
    (tid: string) => {
      openTopicById(store, navigate, tid);
    },
    [navigate, store],
  );

  const handleStopSibling = React.useCallback(
    async (topicId: string, jobId: string, jobKey: string, seenStatus: string): Promise<void> => {
      try {
        await engine.stopRunByJobId(topicId, jobId, { jobKey, seenStatus });
        toast.success('已发送停止请求');
      } catch (err) {
        toast.error(formatHubErrorMessage(err, '发送停止失败'));
      }
    },
    [engine],
  );

  if (!batch) return null;

  const visibleItems = showAll
    ? batch.prioritized
    : batch.prioritized.slice(0, DEFAULT_VISIBLE_SIBLINGS);
  const hiddenCount = Math.max(0, batch.prioritized.length - visibleItems.length);

  return (
    <section
      aria-label="并行关联话题进度"
      data-delegation-card={batch.project.id}
      className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-(--v2-card-pad) shadow-hairline"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="inline-flex size-6 shrink-0 items-center justify-center rounded-[8px] border border-line bg-page text-ink-2">
            <GitBranch className="size-3.5" />
          </span>
          <span className="text-[13px] font-semibold text-ink">
            并行推进 · {batch.total} 个关联话题
          </span>
          <Badge tone="neutral">
            {batch.doneCount}/{batch.total} 做完
          </Badge>
          {batch.runningCount > 0 ? (
            <Badge tone="brand">{batch.runningCount} 项在做</Badge>
          ) : null}
          {batch.waitingCount > 0 ? (
            <Badge tone="warn">{batch.waitingCount} 项等你</Badge>
          ) : null}
          {batch.stoppedCount > 0 ? (
            <Badge tone="err">{batch.stoppedCount} 项停住了</Badge>
          ) : null}
        </div>

        <button
          type="button"
          aria-expanded="true"
          onClick={onCollapse}
          className="v2-focus v2-hit inline-flex h-7 cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-2 text-[12px] text-ink-3 transition-colors hover:bg-hover hover:text-ink"
        >
          <span>收起</span>
          <ChevronDown className="size-3.5" />
        </button>
      </div>

      {/* 分段进度条：严格按真实状态比例着色 */}
      <div
        role="progressbar"
        aria-label="关联话题进度"
        aria-valuemin={0}
        aria-valuemax={batch.total}
        aria-valuenow={batch.doneCount}
        className="flex h-1.5 w-full gap-0.5 overflow-hidden rounded-full bg-inset"
      >
        {batch.segments.map((seg) => (
          <span
            key={seg.key}
            style={{ width: `${seg.pct}%` }}
            className={cn(
              'h-full rounded-full transition-all duration-(--v2-dur-size)',
              SEGMENT_COLORS[seg.key],
            )}
          />
        ))}
      </div>

      <div className="flex flex-col gap-2">
        {visibleItems.map((item) => (
          <SiblingRowCard
            key={item.topic.id}
            item={item}
            onOpen={handleOpen}
            onStop={handleStopSibling}
          />
        ))}

        {hiddenCount > 0 || showAll ? (
          <button
            type="button"
            data-delegation-toggle-more="true"
            onClick={() => setShowAll((v) => !v)}
            className="v2-focus v2-hit self-start rounded-chip border border-line bg-page px-2.5 py-1 text-[12px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:bg-hover hover:text-ink"
          >
            {showAll ? '只看重点话题' : `展开其余 ${hiddenCount} 个关联话题`}
          </button>
        ) : null}
      </div>
    </section>
  );
}

/** 并行子话题委派进度卡：负责人委派批次默认展开，普通同专项话题默认折成零订阅轻条按需展开。 */
export const ParallelDelegationCard = React.memo(function ParallelDelegationCard({
  currentTopicId,
  project,
}: {
  currentTopicId: string;
  project: ProjectEntity | null | undefined;
}): React.ReactElement | null {
  const summary = useStableProjectSiblings(project?.id ?? '', currentTopicId);
  const [userExpanded, setUserExpanded] = React.useState<boolean | null>(null);

  React.useEffect(() => {
    setUserExpanded(null);
  }, [project?.id, currentTopicId]);

  if (!project || summary.total < 2) return null;

  const isExpanded = userExpanded ?? summary.hasLeadDelegation;

  if (!isExpanded) {
    return (
      <div
        data-delegation-collapsed={project.id}
        className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-surface px-3 py-2 text-[12.5px]"
      >
        <div className="flex min-w-0 items-center gap-2 text-ink-2">
          <GitBranch className="size-3.5 shrink-0 text-ink-3" />
          <span className="truncate">
            同专项关联话题 · {summary.total} 个
          </span>
        </div>
        <button
          type="button"
          aria-expanded="false"
          data-delegation-expand="true"
          onClick={() => setUserExpanded(true)}
          className="v2-focus v2-hit inline-flex h-7 shrink-0 cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-2 text-[12px] font-medium text-brand-ink hover:bg-hover"
        >
          <span>展开进度</span>
          <ChevronRight className="size-3.5" />
        </button>
      </div>
    );
  }

  return (
    <ExpandedDelegationBody
      currentTopicId={currentTopicId}
      project={project}
      onCollapse={() => setUserExpanded(false)}
    />
  );
});
