/**
 * 三角色统一运行监视抽屉（SessionRuntimeDrawer）：
 * - 复用唯一 RightRailHost（slot === 'runtime'），公共 4 区（活跃运行轮 + 定向停止、会话健康、消耗摘要、守候与长命令）；
 * - 1 秒时钟严格下沉至运行中条目叶组件，0 运行轮次时零定时器；
 * - 管家正在运行项仅在活跃运行轮渲染一次并统一数字 job_id，所有停钮接入防双击锁。
 */
import * as React from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  Activity,
  Check,
  Clock,
  Cpu,
  Gauge,
  Loader2,
  Square,
  Terminal,
  Timer,
} from 'lucide-react';
import { toast } from 'sonner';
import {
  useActiveRunIds,
  useConnMeta,
  useProjectTopicIds,
  useTopic,
  useTurn,
  useTurnLive,
} from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { buildTopicPath } from '../../routeTable';
import { useSharedSecondClock } from './clock';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
} from './liveStages';
import { isButlerTopicId } from './sharedLogic';
import { useEntitiesByIds } from './storeHooks';
import {
  useIsStopping,
  useWorkspace,
  useWorkspaceScope,
} from './WorkspaceContext';

/** 叶级 1 秒耗时指示：仅运行中条目挂载并订阅全局共享单时钟。 */
function ActiveRunElapsed({
  live,
  startedAt,
}: {
  live: Parameters<typeof computeLiveSilence>[0];
  startedAt: number;
}): React.ReactElement {
  const nowSec = useSharedSecondClock(true);
  const silence = computeLiveSilence(live, startedAt, nowSec);
  return (
    <div className="v2-meta-row text-[11px] text-ink-3 tabular-nums">
      <span className="inline-flex items-center gap-1">
        <Clock className="size-3" />
        已跑 {formatDurationSeconds(silence.elapsedSec)}
      </span>
      {silence.autoStopRemainingSec !== null ? (
        <span>自动止损剩余 {formatDurationSeconds(silence.autoStopRemainingSec)}</span>
      ) : null}
    </div>
  );
}

function ActiveRunItem({
  turnId,
  onStop,
}: {
  turnId: string;
  onStop: (topicId: string, jobId: string, jobKey: string) => void;
}): React.ReactElement | null {
  const turn = useTurn(turnId);
  const live = useTurnLive(turn?.job_key);
  const topic = useTopic(turn?.topic_id);
  const { engine } = useWorkspace();
  const resolvedJobId = turn ? engine.resolveTurnJobId(turn) : '';
  const stopKey = resolvedJobId || turn?.job_key || turn?.topic_id || turnId;
  const stopping = useIsStopping(stopKey);

  if (!turn) return null;

  const effLive = live?.live_state ?? turn.live_state ?? null;
  const stageMeta = getLiveStageMeta(effLive?.stage ?? turn.status);
  const roleLabel = isButlerTopicId(turn.topic_id, engine.getButlerTopicId())
    ? turn.track === 0
      ? '管家 · 当前对话'
      : `管家 · 并行事项 ${turn.track}`
    : topic?.number
      ? `T${topic.number}`
      : turn.topic_id;

  return (
    <div
      data-runtime-run={turn.id}
      className="flex flex-col gap-2 rounded-ctl border border-line bg-page p-3"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone={stageMeta.tone}>
              <Loader2 className="v2-spin size-3" />
              <span>{stageMeta.shortLabel}</span>
            </Badge>
            <span className="truncate text-[13px] font-semibold text-ink">{roleLabel}</span>
          </div>
          <p className="mt-1 mb-0 text-[12px] text-ink-2">
            {effLive?.label || stageMeta.label}
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          disabled={stopping}
          data-runtime-stop={resolvedJobId || turn.id}
          onClick={() => onStop(turn.topic_id, resolvedJobId, turn.job_key)}
        >
          <Square className="size-3 fill-current" />
          <span>{stopping ? '正在停…' : '停止'}</span>
        </Button>
      </div>
      <ActiveRunElapsed live={effLive} startedAt={turn.started_at} />
    </div>
  );
}

function WatcherCancelButton({
  watcherId,
  kind,
  onCancel,
}: {
  watcherId: string;
  kind: 'bg' | 'revisit';
  onCancel: () => void;
}): React.ReactElement {
  const stopping = useIsStopping(`watcher:${watcherId}`);
  return (
    <Button variant="quiet" size="sm" disabled={stopping} onClick={onCancel}>
      {stopping ? '处理中…' : kind === 'bg' ? '停止' : '取消'}
    </Button>
  );
}

function ProjectDelegatedExtension({ projectId }: { projectId: string }): React.ReactElement {
  const navigate = useNavigate();
  const topicIds = useProjectTopicIds(projectId);
  const topics = useEntitiesByIds('topic', topicIds);
  const delegated = React.useMemo(
    () => topics.filter((t) => t.custody === 'lead'),
    [topics],
  );

  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
        <span>后台托管话题</span>
        <span className="font-mono tabular-nums">{delegated.length}</span>
      </div>
      {delegated.length === 0 ? (
        <p className="m-0 rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
          当前没有后台托管中的专项话题。
        </p>
      ) : (
        delegated.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => navigate(buildTopicPath(t.id))}
            className="v2-focus flex cursor-pointer items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-left text-[12px] hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
          >
            <span className="min-w-0 flex-1 truncate font-medium text-ink">
              {t.number ? `T${t.number} ` : ''}
              {t.title}
            </span>
            <Badge tone={t.tone === 'waiting' ? 'warn' : 'brand'}>托管</Badge>
          </button>
        ))
      )}
    </section>
  );
}

export function SessionRuntimeDrawer({ targetId }: { targetId: string }): React.ReactElement {
  const location = useLocation();
  const conn = useConnMeta();
  const activeRuns = useActiveRunIds();
  const { engine } = useWorkspace();

  // 根据当前路由识别三角色，按需装配扩展区
  const isButlerRoute = location.pathname === '/butler';
  const projectMatch = /^\/projects\/([^/]+)/u.exec(location.pathname);
  const topicMatch = /^\/topics\/([^/]+)/u.exec(location.pathname);
  const activeProjectId = projectMatch ? decodeURIComponent(projectMatch[1]) : null;
  const activeTopicId =
    topicMatch && topicMatch[1] !== 'num' ? decodeURIComponent(topicMatch[1]) : null;

  const scopeKey = isButlerRoute
    ? 'butler'
    : activeProjectId
      ? `project:${activeProjectId}`
      : activeTopicId || (targetId && targetId !== 'global' ? targetId : 'global');

  useWorkspaceScope(`health:${scopeKey}`);
  useWorkspaceScope('watchers');
  const butlerTracksVersion = useWorkspaceScope('butler:tracks');
  useWorkspaceScope(activeTopicId ? `extra:${activeTopicId}` : 'extra:none');
  const [windowTick, setWindowTick] = React.useState(0);

  const health = engine.getSessionHealth(scopeKey);
  const watchers = engine.getWatchers(activeTopicId);
  const activeRunEntities = useEntitiesByIds('turn', activeRuns);
  const activeJobKeySet = React.useMemo(
    () => new Set(activeRunEntities.map((r) => r.job_key)),
    [activeRunEntities],
  );
  // 管家扩展区仅展示未在上方「正在做的任务」中出现的近期可续项，避免重复列两次；感知 butler:tracks 变更与到期收起
  const butlerNonRunningTracks = React.useMemo(() => {
    void butlerTracksVersion;
    void windowTick;
    if (!isButlerRoute) return [];
    const now = Math.floor(Date.now() / 1000);
    return engine
      .getButlerTracks()
      .filter(
        (tr) =>
          !activeJobKeySet.has(tr.jobKey) &&
          tr.status !== 'running' &&
          (tr.resumableUntil === undefined || tr.resumableUntil > now),
      );
  }, [activeJobKeySet, butlerTracksVersion, engine, isButlerRoute, windowTick]);

  // 30 分钟可续窗口精准单次定时收起
  const earliestExpirySec = React.useMemo(() => {
    let earliest: number | null = null;
    for (const tr of butlerNonRunningTracks) {
      if (tr.resumableUntil !== undefined) {
        if (earliest === null || tr.resumableUntil < earliest) {
          earliest = tr.resumableUntil;
        }
      }
    }
    return earliest;
  }, [butlerNonRunningTracks]);

  React.useEffect(() => {
    if (earliestExpirySec === null || typeof window === 'undefined') return undefined;
    const nowMs = Date.now();
    const delayMs = Math.max(50, earliestExpirySec * 1000 - nowMs + 50);
    const id = window.setTimeout(() => {
      setWindowTick((n) => n + 1);
    }, Math.min(delayMs, 2_147_483_647));
    return () => window.clearTimeout(id);
  }, [earliestExpirySec]);

  const topicExtra = activeTopicId ? engine.getTopicExtra(activeTopicId) : null;

  const handleStopRun = async (topicId: string, jobId: string, jobKey: string): Promise<void> => {
    try {
      await engine.stopRunByJobId(topicId, jobId, jobKey);
      toast.success('已发出单独停止指令');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '停止失败');
    }
  };

  const handleCancelWatcher = async (
    id: string,
    kind: 'bg' | 'revisit',
    topicId?: string | null,
    bgId?: string,
    setAt?: number,
  ): Promise<void> => {
    try {
      await engine.cancelWatcher(id, kind, { topicId, bgId, setAt });
      toast.success(kind === 'bg' ? '已停止本机长命令' : '已取消自动回看');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '操作失败');
    }
  };

  return (
    <div data-session-runtime-drawer="true" className="flex flex-col gap-5">
      {/* 公共区 1：活跃运行轮（单一信源，仅运行中条目启 1 秒叶级时钟） */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
          <span className="inline-flex items-center gap-1.5">
            <Activity className="size-3.5" />
            <span>正在做的任务</span>
          </span>
          <span className="font-mono tabular-nums">{activeRuns.length}</span>
        </div>
        {activeRuns.length === 0 ? (
          <div className="rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
            当前没有在跑的任务，实时连接状态：{conn.connState === 'live' ? '在线' : conn.connState}。
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {activeRuns.map((runId) => (
              <ActiveRunItem
                key={runId}
                turnId={runId}
                onStop={(tid, jid, jkey) => void handleStopRun(tid, jid, jkey)}
              />
            ))}
          </div>
        )}
      </section>

      {/* 公共区 2 & 3：会话健康水位与消耗摘要（无后端上报时展示诚实空态，绝不编造假数） */}
      {health ? (
        <>
          <section className="flex flex-col gap-2 rounded-ctl border border-line bg-page p-3">
            <div className="flex items-center justify-between gap-2 text-[12px]">
              <span className="inline-flex items-center gap-1.5 font-semibold text-ink">
                <Gauge className="size-3.5 text-brand-ink" />
                <span>会话健康水位</span>
              </span>
              <span className="font-mono text-ink-2 tabular-nums">
                {health.usedTokensLabel} / {health.maxTokensLabel}（{health.contextPct}%）
              </span>
            </div>
            <div className="h-2 w-full overflow-hidden rounded-full bg-inset">
              <div
                className={cn(
                  'h-full rounded-full transition-[width] duration-(--v2-dur-size)',
                  health.contextPct >= 80
                    ? 'bg-err'
                    : health.contextPct >= 65
                      ? 'bg-warn'
                      : 'bg-brand',
                )}
                style={{ width: `${Math.min(100, Math.max(4, health.contextPct))}%` }}
              />
            </div>
            <div className="v2-meta-row text-[12px] text-ink-3">
              <span>
                {health.harness} / {health.model}
              </span>
              <span>距自动压缩约剩 {100 - health.contextPct}%</span>
            </div>
          </section>

          <section className="grid grid-cols-3 gap-2">
            <div className="rounded-ctl border border-line bg-page p-2.5">
              <div className="text-[11px] text-ink-3">缓存命中</div>
              <div className="mt-1 font-mono text-[15px] font-semibold text-ink tabular-nums">
                {health.cacheHitPct}%
              </div>
            </div>
            <div className="rounded-ctl border border-line bg-page p-2.5">
              <div className="text-[11px] text-ink-3">输出速度</div>
              <div className="mt-1 font-mono text-[15px] font-semibold text-ink tabular-nums">
                {health.speedTokPerSec} t/s
              </div>
            </div>
            <div className="rounded-ctl border border-line bg-page p-2.5">
              <div className="text-[11px] text-ink-3">最近耗时</div>
              <div className="mt-1 text-[13px] font-semibold text-ink tabular-nums">
                {health.durationLabel}
              </div>
            </div>
          </section>
        </>
      ) : (
        <section className="rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
          <div className="flex items-center gap-1.5 font-semibold text-ink-2">
            <Gauge className="size-3.5 text-ink-3" />
            <span>会话健康水位</span>
          </div>
          <p className="mt-1 mb-0">
            本会话尚未产生最新一轮用量回报，首轮结束后会自动显示上下文水位与耗时。
          </p>
        </section>
      )}

      {/* 公共区 4：守候与后台项（长命令 / 自动回看 / 周期任务） */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
          <span className="inline-flex items-center gap-1.5">
            <Timer className="size-3.5" />
            <span>长命令与定时守候</span>
          </span>
          <span className="font-mono tabular-nums">{watchers.length}</span>
        </div>
        {watchers.length === 0 ? (
          <p className="m-0 rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
            当前没有挂起的长命令或定时回看。
          </p>
        ) : (
          <div className="flex flex-col gap-2">
            {watchers.map((item) => (
              <div
                key={item.id}
                className="flex items-start justify-between gap-2 rounded-ctl border border-line bg-page p-3"
              >
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5 text-[12px] font-medium text-ink">
                    {item.kind === 'bg' ? (
                      <Terminal className="size-3.5 shrink-0 text-brand-ink" />
                    ) : (
                      <Clock className="size-3.5 shrink-0 text-ink-3" />
                    )}
                    <span className="break-words">{item.title}</span>
                  </div>
                  <div className="v2-meta-row mt-1 text-[11px] text-ink-3">
                    <span>{item.statusText}</span>
                    {item.scheduleHint ? (
                      <span className="font-medium text-ink-2">{item.scheduleHint}</span>
                    ) : null}
                  </div>
                </div>
                {item.canStop && (item.kind === 'bg' || item.kind === 'revisit') ? (
                  <WatcherCancelButton
                    watcherId={item.id}
                    kind={item.kind}
                    onCancel={() =>
                      void handleCancelWatcher(
                        item.id,
                        item.kind as 'bg' | 'revisit',
                        item.topicId,
                        item.bgId,
                        item.setAt,
                      )
                    }
                  />
                ) : null}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* 管家近期已停可续事项（不重复展示已在上方「正在运行的轮次」中的运行项） */}
      {isButlerRoute && butlerNonRunningTracks.length > 0 ? (
        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
            <span className="inline-flex items-center gap-1.5">
              <Cpu className="size-3.5" />
              <span>近期已停并行事项（30 分钟内可续）</span>
            </span>
            <span className="font-mono tabular-nums">{butlerNonRunningTracks.length}</span>
          </div>
          {butlerNonRunningTracks.map((tr) => (
            <div
              key={tr.jobKey}
              className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <Badge tone="neutral">{tr.label}</Badge>
                  <span className="truncate font-medium text-ink">{tr.summary}</span>
                </div>
              </div>
              <Badge tone="neutral">已停止</Badge>
            </div>
          ))}
        </section>
      ) : null}

      {activeProjectId ? <ProjectDelegatedExtension projectId={activeProjectId} /> : null}

      {topicExtra && topicExtra.steps.length > 0 ? (
        <section className="flex flex-col gap-2">
          <div className="text-[12px] font-semibold text-ink-3">当前话题步骤计划</div>
          <div className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page p-3">
            {topicExtra.steps.map((step, idx) => (
              <div key={step.title} className="flex items-center gap-2 text-[12px]">
                {step.status === 'done' ? (
                  <Check className="size-3.5 shrink-0 text-ok-ink" />
                ) : step.status === 'doing' ? (
                  <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" />
                ) : (
                  <span className="inline-flex size-3.5 shrink-0 items-center justify-center font-mono text-[10px] text-ink-3">
                    {idx + 1}
                  </span>
                )}
                <span className={cn(step.status === 'done' ? 'text-ink-3' : 'text-ink')}>
                  {step.title}
                </span>
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
