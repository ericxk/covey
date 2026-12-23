/**
 * Covey 2.0 任务列表页（AllTopicsPage，/ 与 /topics）：
 * - 使用前端实时计算的 topic tone（主进程离线时列表状态依然准确）；
 * - 支持关键词、T 号与状态筛选并同步至 URL（?q=&status=）；
 * - 超过 40 条自动切换虚拟滚动，兼顾桌面宽屏与手机 390px 窄屏触控排版。
 */
import * as React from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useVirtualizer } from '@tanstack/react-virtual';
import { MessageSquareWarning } from 'lucide-react';
import { STATE_LOOK } from '@v2/shared';
import {
  useAllTopicIds,
  usePendingQuestionIds,
  useStore,
  useTopic,
  useTopicQuestionIds,
  useTopicTone,
} from '@v2/store';
import { Badge, cn, Input } from '@v2/ui';
import { buildTopicPath } from '../../routeTable';
import { formatRelativeTime } from '../runtime/liveStages';
import { getTopicStatusDotClass, useImeGuard } from '../runtime/sharedHelpers';
import { FailedOpsRetryBar } from '../runtime/SharedBars';
import { clearDraftAfterRetriedOp } from '../topic/composerDrafts';
import { useEntitiesByIds } from '../runtime/storeHooks';
import {
  countTopicTones,
  filterTasksList,
  type TaskStatusFilter,
} from './cockpitLogic';

const STATUS_FILTERS: readonly { value: TaskStatusFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'waiting', label: '等你' },
  { value: 'running', label: '在做' },
  { value: 'queued', label: '排队' },
  { value: 'stopped', label: '停住了' },
  { value: 'done', label: '做完' },
  { value: 'cancelled', label: '已停止' },
];

const VIRTUALIZE_THRESHOLD = 40;

function parseStatusParam(raw: string | null): TaskStatusFilter {
  if (
    raw === 'waiting' ||
    raw === 'running' ||
    raw === 'queued' ||
    raw === 'stopped' ||
    raw === 'done' ||
    raw === 'cancelled'
  ) {
    return raw;
  }
  return 'all';
}

function useNarrowPlaceholder(): string {
  const read = (): boolean =>
    typeof window !== 'undefined' &&
    typeof window.matchMedia === 'function' &&
    !window.matchMedia('(min-width: 640px)').matches;
  const [narrow, setNarrow] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(min-width: 640px)');
    const sync = (): void => setNarrow(!mq.matches);
    mq.addEventListener('change', sync);
    return () => mq.removeEventListener('change', sync);
  }, []);
  return narrow ? '搜 T 号或关键词…' : '搜索 T 号或话题标题…';
}

const TaskListRow = React.memo(function TaskListRow({
  topicId,
}: {
  topicId: string;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  const tone = useTopicTone(topicId);
  const topicQuestionIds = useTopicQuestionIds(topicId);
  const store = useStore();
  const navigate = useNavigate();

  if (!topic) return null;

  const look = STATE_LOOK[tone] ?? STATE_LOOK.idle;
  const dotColor = getTopicStatusDotClass(tone);
  const pendingCount = topicQuestionIds.filter((qid) => {
    const q = store.getEntity('question', qid);
    return q && (q.status === 'open' || q.status === 'submitting' || q.status === 'uncertain');
  }).length;

  const openTopic = (): void => {
    const path = buildTopicPath(topic.id);
    store.openWorkTab({
      id: `topic:${topic.id}`,
      path,
      title: topic.title || (topic.number ? `T${topic.number}` : '话题'),
      kind: 'topic',
      preview: true,
      topicNumber: topic.number,
    });
    navigate(path);
  };

  return (
    <button
      type="button"
      data-all-topic-row={topic.id}
      data-topic-tone={tone}
      onClick={openTopic}
      className="v2-focus flex w-full cursor-pointer flex-col gap-1.5 rounded-ctl border border-line bg-surface px-3.5 py-(--v2-row-py) text-left transition-colors hover:border-line-strong hover:bg-hover/40 pointer-coarse:min-h-(--v2-hit) md:flex-row md:items-center md:justify-between md:gap-3"
    >
      <div className="flex min-w-0 flex-1 items-start gap-2.5 md:items-center">
        <span
          className={cn(
            'mt-1.5 hidden size-[7px] shrink-0 rounded-full md:mt-0 md:inline-block',
            dotColor,
          )}
          aria-hidden="true"
        />
        <span className="min-w-0 flex-1 break-words text-[14px] font-medium leading-snug text-ink md:truncate">
          {topic.title || '未命名话题'}
        </span>
      </div>

      <div className="v2-meta-row shrink-0 text-[12px] text-ink-3">
        {topic.number ? (
          <span className="font-mono text-[12px] font-medium text-brand-ink tabular-nums">
            T{topic.number}
          </span>
        ) : null}
        <Badge tone={look.tone}>{look.word}</Badge>
        {pendingCount > 0 ? (
          <Badge tone="warn">
            <MessageSquareWarning className="size-3" />
            <span>问题卡 {pendingCount}</span>
          </Badge>
        ) : null}
        {topic.updated_at > 0 ? (
          <span className="text-[11px] tabular-nums">{formatRelativeTime(topic.updated_at)}</span>
        ) : null}
      </div>
    </button>
  );
});

function VirtualizedTopicsList({ topicIds }: { topicIds: readonly string[] }): React.ReactElement {
  const scrollRef = React.useRef<HTMLDivElement | null>(null);
  const virtualizer = useVirtualizer({
    count: topicIds.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 64,
    initialOffset: () => scrollRef.current?.scrollTop ?? 0,
    overscan: 8,
  });

  return (
    <div
      ref={scrollRef}
      data-all-topics-virtualized="true"
      className="max-h-[72vh] overflow-y-auto pr-0.5"
    >
      <div className="relative w-full" style={{ height: `${virtualizer.getTotalSize()}px` }}>
        {virtualizer.getVirtualItems().map((vRow) => {
          const tid = topicIds[vRow.index];
          if (!tid) return null;
          return (
            <div
              key={tid}
              data-index={vRow.index}
              ref={virtualizer.measureElement}
              style={{ transform: `translateY(${vRow.start}px)` }}
              className="absolute top-0 left-0 w-full pb-2"
            >
              <TaskListRow topicId={tid} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function AllTopicsPage(): React.ReactElement {
  const store = useStore();
  const allIds = useAllTopicIds();
  const allTopics = useEntitiesByIds('topic', allIds);
  const pendingQuestionIds = usePendingQuestionIds();
  const placeholder = useNarrowPlaceholder();
  const ime = useImeGuard();

  // 订阅 turn 与 question 索引变化，让状态计数和筛选在主进程离线时也即时刷新
  const [toneTick, setToneTick] = React.useState(0);
  React.useEffect(() => {
    const bump = (): void => setToneTick((n) => n + 1);
    const u1 = store.subscribeKey('index:runs', bump);
    const u2 = store.subscribeKey('index:questions', bump);
    const u3 = store.subscribeKey('cursor', bump);
    return () => {
      u1();
      u2();
      u3();
    };
  }, [store]);

  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get('q') ?? '';
  const statusFilter = parseStatusParam(searchParams.get('status'));
  const [searchDraft, setSearchDraft] = React.useState(query);

  React.useEffect(() => {
    if (!ime.composingRef.current) {
      setSearchDraft(query);
    }
  }, [ime.composingRef, query]);

  const updateParams = (patch: { q?: string; status?: TaskStatusFilter }): void => {
    const next = new URLSearchParams(searchParams);
    if (patch.q !== undefined) {
      if (patch.q) next.set('q', patch.q);
      else next.delete('q');
    }
    if (patch.status !== undefined) {
      if (patch.status === 'all') next.delete('status');
      else next.set('status', patch.status);
    }
    setSearchParams(next, { replace: true });
  };

  const resolveTone = React.useCallback(
    (topic: { id: string }) => store.getTopicTone(topic.id),
    [store],
  );

  const counts = React.useMemo(() => {
    void toneTick;
    return countTopicTones(allTopics, resolveTone);
  }, [allTopics, resolveTone, toneTick]);

  const filtered = React.useMemo(() => {
    void toneTick;
    return filterTasksList(allTopics, resolveTone, { query, status: statusFilter });
  }, [allTopics, query, resolveTone, statusFilter, toneTick]);

  const filteredIds = React.useMemo(() => filtered.map((t) => t.id), [filtered]);

  const filterScrollRef = React.useRef<HTMLDivElement | null>(null);
  const [filterFade, setFilterFade] = React.useState<{ left: boolean; right: boolean }>({
    left: false,
    right: false,
  });

  const syncFilterFade = React.useCallback(() => {
    const el = filterScrollRef.current;
    if (!el) return;
    const maxScroll = Math.max(0, el.scrollWidth - el.clientWidth);
    const nextLeft = el.scrollLeft > 4;
    const nextRight = maxScroll - el.scrollLeft > 4;
    setFilterFade((prev) =>
      prev.left === nextLeft && prev.right === nextRight
        ? prev
        : { left: nextLeft, right: nextRight },
    );
  }, []);

  React.useLayoutEffect(() => {
    syncFilterFade();
    const el = filterScrollRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(syncFilterFade);
    ro.observe(el);
    return () => ro.disconnect();
  }, [counts, syncFilterFade]);

  return (
    <div data-all-topics-page="true" className="flex flex-col gap-4 pb-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="m-0 text-[20px] font-semibold text-ink">任务列表</h1>
          <Badge tone="neutral">{counts.all} 个</Badge>
          {pendingQuestionIds.length > 0 ? (
            <Badge tone="warn">待处理问题卡 {pendingQuestionIds.length}</Badge>
          ) : null}
        </div>
      </div>

      <FailedOpsRetryBar onRetrySuccess={clearDraftAfterRetriedOp} />

      {/* 搜索框 + 状态筛选条（窄屏横向平滑滚，绝不裁切文字） */}
      <div className="flex flex-col gap-2.5">
        <Input
          variant="search"
          value={searchDraft}
          onChange={(e) => {
            const val = e.target.value;
            setSearchDraft(val);
            if (!ime.composingRef.current) {
              updateParams({ q: val });
            }
          }}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={(e) => {
            ime.onCompositionEnd();
            const val = e.currentTarget.value;
            setSearchDraft(val);
            updateParams({ q: val });
          }}
          placeholder={placeholder}
          aria-label="搜索任务列表"
        />

        <div className="v2-scroll-fade-wrap">
          {filterFade.left ? (
            <span
              aria-hidden="true"
              data-filter-fade-edge="left"
              className="v2-scroll-fade-edge v2-scroll-fade-edge-left"
            />
          ) : null}
          <div
            ref={filterScrollRef}
            onScroll={syncFilterFade}
            data-topics-filter-bar="true"
            data-fade-left={filterFade.left ? 'true' : 'false'}
            data-fade-right={filterFade.right ? 'true' : 'false'}
            className="v2-scroll-fade-x flex items-center gap-1.5 py-0.5 pr-8"
            role="group"
            aria-label="按状态筛选"
          >
            {STATUS_FILTERS.map((item) => {
              const active = statusFilter === item.value;
              const count = counts[item.value];
              return (
                <button
                  key={item.value}
                  type="button"
                  aria-pressed={active}
                  data-status-filter={item.value}
                  onClick={() => updateParams({ status: item.value })}
                  className={cn(
                    'v2-focus v2-hit inline-flex h-8 shrink-0 cursor-pointer items-center gap-1 whitespace-nowrap rounded-full border px-3 text-[12px] font-medium transition-colors max-md:min-h-11 pointer-coarse:min-h-(--v2-hit)',
                    active
                      ? 'border-brand-line bg-brand-tint text-brand-ink'
                      : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
                  )}
                >
                  <span>{item.label}</span>
                  {count > 0 ? (
                    <span className="font-mono text-[11px] opacity-80 tabular-nums">{count}</span>
                  ) : null}
                </button>
              );
            })}
          </div>
          {filterFade.right ? (
            <span
              aria-hidden="true"
              data-filter-fade-edge="right"
              className="v2-scroll-fade-edge v2-scroll-fade-edge-right"
            />
          ) : null}
        </div>
      </div>

      {filteredIds.length === 0 ? (
        <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
          {allTopics.length === 0
            ? '当前还没有同步到任务记录；在飞书或旧页面发一句话后，这里会自动实时出现。'
            : '当前筛选条件下没有匹配的话题，可切回「全部」或清空关键词重试。'}
        </div>
      ) : filteredIds.length > VIRTUALIZE_THRESHOLD ? (
        <VirtualizedTopicsList topicIds={filteredIds} />
      ) : (
        <div className="flex flex-col gap-2">
          {filteredIds.map((tid) => (
            <TaskListRow key={tid} topicId={tid} />
          ))}
        </div>
      )}
    </div>
  );
}
