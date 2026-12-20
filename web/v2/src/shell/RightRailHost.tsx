/**
 * 全局右侧唯一单槽宿主（RightRailHost）：
 * - 统一互斥 5 个槽位：topic_ctx / runtime / notes / panel / branch；
 * - 桌面端支持浮层抽屉（440px）与宽屏并排对照（430px）一键切换；
 * - 按 Esc 仅关闭浮层抽屉，不误关并排对照；手机端（<768px）自动转为贴底 Sheet。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { Columns2, ExternalLink, Layers, X } from 'lucide-react';
import { STATE_LOOK } from '@v2/shared';
import {
  useActiveRunIds,
  useConnMeta,
  useCursorMeta,
  useRightRail,
  useStore,
  useTopic,
  useTurn,
  useTurnLive,
} from '@v2/store';
import {
  Badge,
  Button,
  cn,
  IconButton,
  RouteCloseGuard,
  Sheet,
  SheetContent,
  TopicTag,
} from '@v2/ui';
import { buildTopicPath } from '../routeTable';

const SLOT_TITLES: Record<Exclude<ReturnType<typeof useRightRail>['slot'], null>, string> = {
  topic_ctx: '话题上下文',
  runtime: '运行监视',
  notes: '精读笔记',
  panel: '插件面板',
  branch: '静默共创',
};

function useViewportKind(): { isMobile: boolean; isWide: boolean } {
  const read = (): { isMobile: boolean; isWide: boolean } => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
      return { isMobile: false, isWide: true };
    }
    return {
      isMobile: !window.matchMedia('(min-width: 768px)').matches,
      isWide: window.matchMedia('(min-width: 1024px)').matches,
    };
  };
  const [vp, setVp] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mqMob = window.matchMedia('(min-width: 768px)');
    const mqWide = window.matchMedia('(min-width: 1024px)');
    const sync = (): void => setVp({ isMobile: !mqMob.matches, isWide: mqWide.matches });
    mqMob.addEventListener('change', sync);
    mqWide.addEventListener('change', sync);
    return () => {
      mqMob.removeEventListener('change', sync);
      mqWide.removeEventListener('change', sync);
    };
  }, []);
  return vp;
}

function TopicCtxBody({
  topicId,
  closeOverlayOnNavigate,
}: {
  topicId: string;
  closeOverlayOnNavigate: boolean;
}): React.ReactElement {
  const topic = useTopic(topicId);
  const navigate = useNavigate();
  const store = useStore();

  if (!topic) {
    return (
      <div className="rounded-card border border-line bg-page p-4 text-[13px] text-ink-2">
        尚未在本地实体库找到该话题（{topicId}），切到整页后会自动拉取。
      </div>
    );
  }

  const stateLook = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <TopicTag number={topic.number} />
        <Badge tone={stateLook.tone}>{stateLook.word}</Badge>
        <Badge tone="neutral">{topic.custody === 'lead' ? '负责人托管' : '我在手'}</Badge>
      </div>
      <h3 className="m-0 text-[15px] font-semibold text-ink">{topic.title}</h3>
      {topic.summary ? (
        <p className="m-0 rounded-ctl border border-line bg-page p-3 text-[13px] leading-relaxed text-ink-2">
          {topic.summary}
        </p>
      ) : (
        <p className="m-0 text-[13px] text-ink-3">暂无话题要点，打开完整话题页查看全部轮次。</p>
      )}
      <div className="pt-1">
        <Button
          variant="brand"
          size="sm"
          onClick={() => {
            const path = buildTopicPath(topic.id);
            store.openWorkTab({
              id: `topic:${topic.id}`,
              path,
              title: topic.title || '话题',
              kind: 'topic',
              preview: false,
              topicNumber: topic.number,
            });
            if (closeOverlayOnNavigate) store.closeRightRail();
            navigate(path);
          }}
        >
          <ExternalLink className="size-3.5" />
          打开话题整页
        </Button>
      </div>
    </div>
  );
}

function ActiveRunRow({ turnId }: { turnId: string }): React.ReactElement | null {
  const turn = useTurn(turnId);
  const live = useTurnLive(turn?.job_key);
  if (!turn) return null;
  const stage = live?.live_state.stage ?? turn.live_state?.stage ?? turn.status;
  return (
    <div className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[13px]">
      <div className="min-w-0 flex-1">
        <div className="truncate font-medium text-ink">{turn.job_key}</div>
        <div className="text-[12px] text-ink-3">
          槽 #{turn.track} · 阶段 {stage}
        </div>
      </div>
      <Badge tone="brand">在做</Badge>
    </div>
  );
}

const CONN_LABELS: Record<string, string> = {
  live: '已连接',
  connecting: '连接中',
  reconnecting: '重连中',
  grace: '更新重连中',
  resyncing: '重同步中',
  halted: '同步已暂停',
  offline: '离线',
  idle: '未连接',
};

function RuntimeBody(): React.ReactElement {
  const conn = useConnMeta();
  const cursor = useCursorMeta();
  const activeRuns = useActiveRunIds();

  return (
    <div className="flex flex-col gap-3">
      <div className="rounded-ctl border border-line bg-page p-3 text-[13px]">
        <div className="flex items-center justify-between gap-2">
          <span className="text-ink-3">实时连接</span>
          <span className="text-[12px] font-medium text-ink">
            {CONN_LABELS[conn.connState] ?? conn.connState}
          </span>
        </div>
        <div className="mt-1.5 flex items-center justify-between gap-2">
          <span className="text-ink-3">当前游标</span>
          <span className="font-mono text-[12px] tabular-nums text-ink-2">
            {cursor.generation
              ? `${cursor.generation.slice(0, 8)} #${cursor.seq}`
              : `未建立 #${cursor.seq}`}
          </span>
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
          <span>正在执行的轮次</span>
          <span className="font-mono tabular-nums">{activeRuns.length}</span>
        </div>
        {activeRuns.length === 0 ? (
          <p className="m-0 rounded-ctl border border-line bg-page p-3 text-[13px] text-ink-3">
            当前没有在跑的轮次。
          </p>
        ) : (
          activeRuns.map((id) => <ActiveRunRow key={id} turnId={id} />)
        )}
      </div>
    </div>
  );
}

function SlotBody({
  slot,
  targetId,
  closeOverlayOnNavigate,
}: {
  slot: Exclude<ReturnType<typeof useRightRail>['slot'], null>;
  targetId: string;
  closeOverlayOnNavigate: boolean;
}): React.ReactElement {
  if (slot === 'topic_ctx') {
    return <TopicCtxBody topicId={targetId} closeOverlayOnNavigate={closeOverlayOnNavigate} />;
  }
  if (slot === 'runtime') return <RuntimeBody />;
  return (
    <div className="rounded-ctl border border-line bg-page p-4 text-[13px] text-ink-2">
      右侧单槽已就绪（{SLOT_TITLES[slot]} · 目标 {targetId || '未指定'}），等待业务视图接入。
    </div>
  );
}

export function RightRailHost(): React.ReactElement | null {
  const store = useStore();
  const rail = useRightRail();
  const { isMobile, isWide } = useViewportKind();
  const [lastActive, setLastActive] = React.useState<{
    slot: Exclude<ReturnType<typeof useRightRail>['slot'], null>;
    targetId: string;
    title: string;
  } | null>(null);

  React.useEffect(() => {
    if (rail.slot !== null) {
      setLastActive({
        slot: rail.slot,
        targetId: rail.targetId,
        title: rail.title || SLOT_TITLES[rail.slot],
      });
    }
  }, [rail.slot, rail.targetId, rail.title]);

  if (isMobile) {
    const activeSlot = rail.slot !== null ? rail.slot : lastActive?.slot ?? null;
    const activeTarget = rail.slot !== null ? rail.targetId : lastActive?.targetId ?? '';
    const activeTitle =
      rail.slot !== null ? rail.title || SLOT_TITLES[rail.slot] : lastActive?.title ?? '详情';
    if (activeSlot === null) return null;
    return (
      <>
        <RouteCloseGuard open={rail.slot !== null} onClose={() => store.closeRightRail()} />
        <Sheet
          open={rail.slot !== null}
          onOpenChange={(open) => {
            if (!open) store.closeRightRail();
          }}
        >
          <SheetContent title={activeTitle} closable>
            <SlotBody slot={activeSlot} targetId={activeTarget} closeOverlayOnNavigate />
          </SheetContent>
        </Sheet>
      </>
    );
  }

  if (rail.slot === null) return null;

  const title = rail.title || SLOT_TITLES[rail.slot];
  const effectiveSplit = rail.splitMode && isWide;

  return (
    <>
      <RouteCloseGuard open={!effectiveSplit} onClose={() => store.closeRightRail()} />
      {!effectiveSplit ? (
        <div
          aria-hidden="true"
          onClick={() => store.closeRightRail()}
          className="absolute inset-0 z-(--v2-z-sheet) bg-(--v2-scrim) transition-opacity duration-(--v2-dur-color)"
        />
      ) : null}
      <section
        role={!effectiveSplit ? 'dialog' : undefined}
        aria-modal={!effectiveSplit ? true : undefined}
        aria-label={title}
        data-rail-slot={rail.slot}
        data-rail-mode={effectiveSplit ? 'split' : 'drawer'}
        className={cn(
          'flex min-h-0 flex-col border-l border-line-strong bg-surface text-ink',
          effectiveSplit
            ? 'relative z-(--v2-z-sticky) w-[430px] shrink-0'
            : 'absolute top-0 right-0 bottom-0 z-(--v2-z-modal) w-[440px] max-w-full shadow-overlay',
        )}
      >
        <div className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-line px-3.5">
          <div className="min-w-0 flex-1 truncate text-[14px] font-semibold text-ink">{title}</div>
          <div className="flex shrink-0 items-center gap-1">
            {isWide ? (
              <IconButton
                label={effectiveSplit ? '切换为浮层抽屉' : '切换为并排对照'}
                size="sm"
                variant={effectiveSplit ? 'ghost' : 'quiet'}
                onClick={() => store.setRightRailSplitMode(!rail.splitMode)}
              >
                {effectiveSplit ? <Layers /> : <Columns2 />}
              </IconButton>
            ) : null}
            <IconButton label="关闭右侧栏" size="sm" onClick={() => store.closeRightRail()}>
              <X />
            </IconButton>
          </div>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">
          <SlotBody
            slot={rail.slot}
            targetId={rail.targetId}
            closeOverlayOnNavigate={!effectiveSplit}
          />
        </div>
      </section>
    </>
  );
}
