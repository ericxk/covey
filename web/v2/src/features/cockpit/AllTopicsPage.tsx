/**
 * 全部话题页（AllTopicsPage，/topics）：
 * - 搜索关键词、状态筛选与在手范围双向同步至 URL（useSearchParams），刷新与分享不丢失；
 * - 订阅 EntityStore 实体列表（零全局 useWorkspaceVersion 误订阅），大列表按需虚拟滚动保流畅；
 * - 统一状态圆点配色（对齐 LeftTree）与手机两行通栏标题。
 */
import * as React from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useVirtualizer } from '@tanstack/react-virtual';
import { PanelRight, Pin } from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK } from '@v2/shared';
import { useAllTopicIds, useStore, useTopic } from '@v2/store';
import { Badge, Button, cn, Input } from '@v2/ui';
import { isInteractiveClickTarget } from '@v2/features/links';
import { buildTopicPath } from '../../routeTable';
import { formatRelativeTime } from '../runtime/liveStages';
import { getTopicStatusDotClass, useImeGuard } from '../runtime/sharedHelpers';
import { FailedOpsRetryBar, NewTopicButton } from '../runtime/SharedBars';
import { useEntitiesByIds, useTopicDesksByIds } from '../runtime/storeHooks';
import { useWorkspace } from '../runtime/WorkspaceContext';
import {
  filterTopicsList,
  type TopicDeskFilter,
  type TopicStatusFilter,
} from './cockpitLogic';

const STATUS_FILTERS: readonly { value: TopicStatusFilter; label: string }[] = [
  { value: 'all', label: '全部状态' },
  { value: 'waiting', label: '等你' },
  { value: 'stopped', label: '停住了' },
  { value: 'running', label: '在做' },
  { value: 'result', label: '有结果' },
  { value: 'done', label: '做完' },
];

const DESK_FILTERS: readonly { value: TopicDeskFilter; label: string }[] = [
  { value: 'all', label: '全部范围' },
  { value: 'desk', label: '我在手' },
  { value: 'lead', label: '后台托管' },
  { value: 'closed', label: '已结案' },
];

const VIRTUALIZE_THRESHOLD = 40;

function parseStatusParam(raw: string | null): TopicStatusFilter {
  if (
    raw === 'waiting' ||
    raw === 'stopped' ||
    raw === 'running' ||
    raw === 'result' ||
    raw === 'done'
  ) {
    return raw;
  }
  return 'all';
}

function parseDeskParam(raw: string | null): TopicDeskFilter {
  if (raw === 'desk' || raw === 'lead' || raw === 'closed') return raw;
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
  return narrow ? '搜 T 号或关键词…' : '搜索 T 号、话题标题或话题要点…';
}

const AllTopicItemRow = React.memo(function AllTopicItemRow({
  topicId,
}: {
  topicId: string;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();
  if (!topic) return null;

  const look = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;
  const dotColor = getTopicStatusDotClass(topic.tone);

  const openTopic = (): void => {
    const path = buildTopicPath(topic.id);
    store.openWorkTab({
      id: `topic:${topic.id}`,
      path,
      title: topic.title || '话题',
      kind: 'topic',
      preview: true,
      topicNumber: topic.number,
    });
    navigate(path);
  };

  return (
    <div
      data-all-topic-row={topic.id}
      onClick={(e) => {
        if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
        openTopic();
      }}
      className="flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 transition-colors hover:border-line-strong hover:bg-hover/30 md:flex-row md:items-center md:justify-between md:gap-3 md:py-2.5"
    >
      {/* 手机两行布局让标题占满通栏，桌面保留左侧等宽状态圆点 */}
      <div className="flex min-w-0 flex-1 items-start gap-2.5 md:items-center">
        <span
          className={cn(
            'mt-1.5 hidden size-[7px] shrink-0 rounded-full md:mt-0 md:inline-block',
            dotColor,
          )}
          aria-hidden="true"
        />
        <div className="flex min-w-0 flex-1 flex-col gap-1.5 md:flex-row md:items-center md:gap-2.5">
          <button
            type="button"
            onClick={openTopic}
            className="v2-focus min-w-0 cursor-pointer border-0 bg-transparent p-0 text-left text-[14px] font-medium leading-snug text-ink pointer-coarse:flex pointer-coarse:min-h-(--v2-hit) pointer-coarse:items-center md:flex-1 md:truncate"
          >
            {topic.title || '未命名话题'}
          </button>

          <div className="v2-meta-row shrink-0 text-[12px] text-ink-3">
            {topic.number ? (
              <span className="font-mono text-[12px] font-medium text-brand-ink tabular-nums">
                T{topic.number}
              </span>
            ) : null}
            <Badge tone={look.tone}>{look.word}</Badge>
            {topic.unread ? (
              <span className="size-1.5 shrink-0 rounded-full bg-brand" aria-label="未读" />
            ) : null}
            <Badge tone="neutral">{topic.custody === 'lead' ? '托管' : '我在手'}</Badge>
            <span className="text-[11px] tabular-nums">{formatRelativeTime(topic.updated_at)}</span>
          </div>
        </div>
      </div>

      <div className="flex shrink-0 items-center gap-1">
        <Button
          variant="quiet"
          size="sm"
          title={topic.pinned_at ? '取消置顶' : '置顶话题'}
          onClick={() =>
            void engine.togglePin(topic.id, !topic.pinned_at).catch((err) => {
              toast.error(err instanceof Error ? err.message : '切换置顶失败');
            })
          }
        >
          <Pin className={cn('size-3.5', topic.pinned_at && 'text-brand-ink')} />
          <span className="md:hidden">{topic.pinned_at ? '取消置顶' : '置顶'}</span>
        </Button>
        <Button
          variant="quiet"
          size="sm"
          onClick={() =>
            store.openRightRail('topic_ctx', topic.id, {
              title: topic.number ? `T${topic.number} · ${topic.title}` : topic.title,
              meta: { topicNumber: topic.number },
            })
          }
        >
          <PanelRight className="size-3.5" />
          <span>侧栏看</span>
        </Button>
      </div>
    </div>
  );
});

function VirtualizedTopicsList({ topicIds }: { topicIds: readonly string[] }): React.ReactElement {
  const scrollRef = React.useRef<HTMLDivElement | null>(null);
  const virtualizer = useVirtualizer({
    count: topicIds.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 68,
    overscan: 8,
  });

  return (
    <div
      ref={scrollRef}
      data-all-topics-virtualized="true"
      className="max-h-[70vh] overflow-y-auto pr-0.5"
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
              <AllTopicItemRow topicId={tid} />
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function AllTopicsPage(): React.ReactElement {
  const allIds = useAllTopicIds();
  const allTopics = useEntitiesByIds('topic', allIds);
  const deskMap = useTopicDesksByIds(allIds);
  const placeholder = useNarrowPlaceholder();
  const ime = useImeGuard();

  const [searchParams, setSearchParams] = useSearchParams();
  const query = searchParams.get('q') ?? '';
  const statusFilter = parseStatusParam(searchParams.get('status'));
  const deskFilter = parseDeskParam(searchParams.get('desk'));
  const [searchDraft, setSearchDraft] = React.useState(query);

  React.useEffect(() => {
    if (!ime.composingRef.current) {
      setSearchDraft(query);
    }
  }, [ime.composingRef, query]);

  const updateParams = (patch: {
    q?: string;
    status?: TopicStatusFilter;
    desk?: TopicDeskFilter;
  }): void => {
    const next = new URLSearchParams(searchParams);
    if (patch.q !== undefined) {
      if (patch.q) next.set('q', patch.q);
      else next.delete('q');
    }
    if (patch.status !== undefined) {
      if (patch.status === 'all') next.delete('status');
      else next.set('status', patch.status);
    }
    if (patch.desk !== undefined) {
      if (patch.desk === 'all') next.delete('desk');
      else next.set('desk', patch.desk);
    }
    setSearchParams(next, { replace: true });
  };

  const filtered = React.useMemo(
    () =>
      filterTopicsList(
        allTopics,
        (tid) => deskMap.get(tid),
        { query, status: statusFilter, desk: deskFilter },
      ),
    [allTopics, deskFilter, deskMap, query, statusFilter],
  );

  const filteredIds = React.useMemo(() => filtered.map((t) => t.id), [filtered]);

  return (
    <div data-all-topics-page="true" className="flex flex-col gap-4 pb-8">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h1 className="m-0 text-[20px] font-semibold text-ink">全部话题</h1>
          <Badge tone="neutral">{allTopics.length} 个</Badge>
        </div>
        <NewTopicButton />
      </div>

      <FailedOpsRetryBar />

      {/* 搜索框 + 窄屏横向可滚筛选条（绝不 overflow-hidden 硬切半字） */}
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
          aria-label="搜索全部话题"
        />

        <div
          data-topics-filter-bar="true"
          className="v2-scroll-fade-x flex items-center gap-1.5 py-0.5 pr-6"
          role="group"
          aria-label="按状态筛选"
        >
          {STATUS_FILTERS.map((item) => {
            const active = statusFilter === item.value;
            return (
              <button
                key={item.value}
                type="button"
                aria-pressed={active}
                onClick={() => updateParams({ status: item.value })}
                className={cn(
                  'v2-focus inline-flex h-8 shrink-0 cursor-pointer items-center whitespace-nowrap rounded-full border px-3 text-[12px] font-medium transition-colors pointer-coarse:min-h-(--v2-hit)',
                  active
                    ? 'border-brand-line bg-brand-tint text-brand-ink'
                    : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
                )}
              >
                {item.label}
              </button>
            );
          })}
          <span className="mx-1 h-4 w-px shrink-0 bg-line" aria-hidden="true" />
          {DESK_FILTERS.map((item) => {
            const active = deskFilter === item.value;
            return (
              <button
                key={item.value}
                type="button"
                aria-pressed={active}
                onClick={() => updateParams({ desk: item.value })}
                className={cn(
                  'v2-focus inline-flex h-8 shrink-0 cursor-pointer items-center whitespace-nowrap rounded-full border px-3 text-[12px] font-medium transition-colors pointer-coarse:min-h-(--v2-hit)',
                  active
                    ? 'border-brand-line bg-brand-tint text-brand-ink'
                    : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
                )}
              >
                {item.label}
              </button>
            );
          })}
        </div>
      </div>

      {filteredIds.length === 0 ? (
        <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
          {allTopics.length === 0
            ? '当前还没有话题，点右上角「+ 新话题」即可新建。'
            : '当前筛选条件下没有匹配的话题，可放宽状态筛选或清空关键词重试。'}
        </div>
      ) : filteredIds.length > VIRTUALIZE_THRESHOLD ? (
        <VirtualizedTopicsList topicIds={filteredIds} />
      ) : (
        <div className="flex flex-col gap-2">
          {filteredIds.map((tid) => (
            <AllTopicItemRow key={tid} topicId={tid} />
          ))}
        </div>
      )}
    </div>
  );
}
