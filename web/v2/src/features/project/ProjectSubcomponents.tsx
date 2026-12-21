/**
 * 专项页局部窄订阅子组件：
 * - ProjectTopicRailBar：将 useRightRail() 与 useTopicIdByNumber() 下沉至速查带内部，避免开关侧栏重绘整页；
 * - ProjectQuestionItem：按 qid 窄订阅单个 QuestionEntity，消除渲染期 store.getEntity()；
 * - ProjectChildTopicRow：按 topicId 窄订阅单个 TopicEntity，复用统一托管切换。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { ArrowRightLeft, PanelRight } from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK } from '@v2/shared';
import { useQuestion, useRightRail, useTopic, useTopicIdByNumber } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { isInteractiveClickTarget } from '@v2/features/links';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatRelativeTime } from '../runtime/liveStages';
import { useTopicCustodyToggle } from '../runtime/sharedHelpers';
import type { ProjectDetail } from '../runtime/types';
import { useWorkspace } from '../runtime/WorkspaceContext';

function RailPillButton({
  pill,
  activeSlot,
  activeTargetId,
  activeTopicNumber,
  onOpenTopicRail,
}: {
  pill: ProjectDetail['railTopicNumbers'][number];
  activeSlot: string | null;
  activeTargetId: string;
  activeTopicNumber?: number;
  onOpenTopicRail: (topicId: string, num: number, title: string, splitMode: boolean) => void;
}): React.ReactElement {
  const navigate = useNavigate();
  const indexedId = useTopicIdByNumber(pill.number);
  const targetId = pill.topicId ?? indexedId;
  const isActive =
    activeSlot === 'topic_ctx' &&
    ((Boolean(targetId) && activeTargetId === targetId) || activeTopicNumber === pill.number);

  return (
    <button
      type="button"
      data-rail-pill={pill.number}
      aria-pressed={isActive}
      onClick={() => {
        if (targetId) {
          onOpenTopicRail(targetId, pill.number, pill.shortTitle, false);
        } else {
          navigate(`/topics/num/${pill.number}`);
        }
      }}
      className={cn(
        'v2-focus inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 text-[12px] transition-colors pointer-coarse:min-h-(--v2-hit)',
        isActive
          ? 'border-brand-line bg-brand-tint font-medium text-brand-ink'
          : 'border-line bg-page text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
      )}
    >
      <span className="font-mono font-medium text-brand-ink tabular-nums">T{pill.number}</span>
      <span className="max-w-[120px] truncate">{pill.shortTitle}</span>
      <span className="rounded-[4px] bg-surface px-1 py-0.5 text-[10px] text-ink-3">
        {pill.tag}
      </span>
    </button>
  );
}

export function ProjectTopicRailBar({
  pills,
  onOpenTopicRail,
  onHeightChange,
}: {
  pills: ProjectDetail['railTopicNumbers'];
  onOpenTopicRail: (topicId: string, num: number, title: string, splitMode: boolean) => void;
  onHeightChange?: (heightPx: number) => void;
}): React.ReactElement | null {
  const rail = useRightRail();
  const barRef = React.useRef<HTMLDivElement | null>(null);

  React.useLayoutEffect(() => {
    const el = barRef.current;
    if (!el || !onHeightChange) return undefined;
    const sync = (): void => {
      const h = Math.round(el.getBoundingClientRect().height);
      if (h > 0) onHeightChange(h);
    };
    sync();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(sync);
    ro.observe(el);
    return () => ro.disconnect();
  }, [onHeightChange, pills.length]);

  if (pills.length === 0) return null;
  const activeNum =
    typeof rail.meta?.topicNumber === 'number' ? rail.meta.topicNumber : undefined;

  return (
    <div
      ref={barRef}
      data-topic-rail-bar="true"
      className="sticky top-0 z-20 flex min-h-[42px] items-center gap-2 rounded-ctl border border-line bg-surface/95 px-3 py-1.5 shadow-hairline backdrop-blur-xs"
    >
      <span className="shrink-0 text-[12px] font-semibold text-ink-3">本轮涉及话题</span>
      <div className="v2-scroll-fade-x flex min-w-0 flex-1 items-center gap-1.5 pr-6">
        {pills.map((pill) => (
          <RailPillButton
            key={pill.number}
            pill={pill}
            activeSlot={rail.slot}
            activeTargetId={rail.targetId}
            activeTopicNumber={activeNum}
            onOpenTopicRail={onOpenTopicRail}
          />
        ))}
      </div>
    </div>
  );
}

export const ProjectQuestionItem = React.memo(function ProjectQuestionItem({
  questionId,
  projectId,
}: {
  questionId: string;
  projectId: string;
}): React.ReactElement | null {
  const q = useQuestion(questionId);
  if (!q || q.project_id !== projectId) return null;
  return <QuestionCard questionId={questionId} />;
});

export const GroupChildTopicRow = React.memo(function GroupChildTopicRow({
  topicId,
  onOpenPage,
}: {
  topicId: string;
  onOpenPage: (topicId: string, num: number | null, title: string) => void;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  const { engine } = useWorkspace();
  if (!topic) return null;
  const tLook = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;

  return (
    <div
      onClick={(e) => {
        if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
        onOpenPage(topic.id, topic.number, topic.title);
      }}
      className="flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 hover:border-line-strong md:flex-row md:items-center md:justify-between"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1 md:flex-row md:items-center md:gap-2.5">
        <span className="text-[14px] font-medium leading-snug text-ink md:flex-1 md:truncate">
          {topic.title}
        </span>
        <div className="v2-meta-row text-[12px] text-ink-3">
          {topic.number ? <span className="font-mono text-brand-ink">T{topic.number}</span> : null}
          <Badge tone={tLook.tone}>{tLook.word}</Badge>
          <span>{formatRelativeTime(topic.updated_at)}</span>
        </div>
      </div>
      <Button
        variant="quiet"
        size="sm"
        onClick={() =>
          void engine.moveTopicToProject(topic.id, null).catch((err) => {
            toast.error(err instanceof Error ? err.message : '移出分组失败');
          })
        }
      >
        移出分组
      </Button>
    </div>
  );
});

export const ManagedChildTopicRow = React.memo(function ManagedChildTopicRow({
  topicId,
  onOpenPage,
  onOpenRail,
}: {
  topicId: string;
  onOpenPage: (topicId: string, num: number | null, title: string) => void;
  onOpenRail: (topicId: string, num: number, title: string, splitMode: boolean) => void;
}): React.ReactElement | null {
  const topic = useTopic(topicId);
  const { busyTopicId, toggleCustody } = useTopicCustodyToggle();
  if (!topic) return null;
  const tLook = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;

  return (
    <div
      onClick={(e) => {
        if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
        onOpenPage(topic.id, topic.number, topic.title);
      }}
      className="flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 hover:border-line-strong md:flex-row md:items-center md:justify-between"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-1.5 md:flex-row md:items-center md:gap-2.5">
        <span className="text-[14px] font-medium leading-snug text-ink md:flex-1 md:truncate">
          {topic.title}
        </span>
        <div className="v2-meta-row shrink-0 text-[12px] text-ink-3">
          {topic.number ? (
            <span className="font-mono font-medium text-brand-ink">T{topic.number}</span>
          ) : null}
          <Badge tone={tLook.tone}>{tLook.word}</Badge>
          <Badge tone={topic.custody === 'lead' ? 'neutral' : 'brand'}>
            {topic.custody === 'lead' ? '后台托管' : '我在手'}
          </Badge>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button
          variant="quiet"
          size="sm"
          disabled={busyTopicId === topic.id}
          onClick={() => void toggleCustody(topic.id, topic.custody)}
        >
          <ArrowRightLeft className="size-3.5" />
          <span>{topic.custody === 'lead' ? '我来接管' : '交回托管'}</span>
        </Button>
        <Button
          variant="quiet"
          size="sm"
          onClick={() => onOpenRail(topic.id, topic.number ?? 1, topic.title, false)}
        >
          <PanelRight className="size-3.5" />
          <span>侧栏看</span>
        </Button>
      </div>
    </div>
  );
});
