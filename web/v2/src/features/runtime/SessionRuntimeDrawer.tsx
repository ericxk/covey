/**
 * 三角色统一运行监视抽屉（SessionRuntimeDrawer）：
 * 复用唯一 RightRailHost（slot === 'runtime'），提供公共 4 区（活跃运行轮 + 定向停止、
 * 会话健康、本会话消耗、守候与长命令）与按角色按需装配的扩展区（话题步骤 / 专项托管线 / 管家并行支线）。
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
  useStore,
  useTopic,
  useTurn,
  useTurnLive,
} from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { buildTopicPath } from '../../routeTable';
import {
  computeLiveSilence,
  formatDurationSeconds,
  getLiveStageMeta,
} from './liveStages';
import { useWorkspace, useWorkspaceVersion } from './WorkspaceContext';

function useSecondClock(): number {
  const [nowSec, setNowSec] = React.useState(() => Math.floor(Date.now() / 1000));
  React.useEffect(() => {
    const id = window.setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => window.clearInterval(id);
  }, []);
  return nowSec;
}

function ActiveRunItem({
  turnId,
  nowSec,
  onStop,
}: {
  turnId: string;
  nowSec: number;
  onStop: (topicId: string, jobId: string, jobKey: string) => void;
}): React.ReactElement | null {
  const turn = useTurn(turnId);
  const live = useTurnLive(turn?.job_key);
  const topic = useTopic(turn?.topic_id);
  if (!turn) return null;

  const effLive = live?.live_state ?? turn.live_state ?? null;
  const stageMeta = getLiveStageMeta(effLive?.stage ?? turn.status);
  const silence = computeLiveSilence(effLive, turn.started_at, nowSec);
  const roleLabel =
    turn.topic_id === 'butler'
      ? turn.track === 0
        ? '管家 · 主线'
        : `管家 · 支线 ${turn.track}`
      : topic?.number
        ? `T${topic.number}`
        : turn.topic_id;

  return (
    <div
      data-runtime-run={turn.id}
      className={cn(
        'flex flex-col gap-2 rounded-ctl border p-3',
        silence.isQuietWarn ? 'border-warn-line bg-warn-tint/40' : 'border-line bg-page',
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone={silence.isQuietWarn ? 'warn' : stageMeta.tone}>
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
          data-runtime-stop={turn.id}
          onClick={() => onStop(turn.topic_id, turn.id, turn.job_key)}
        >
          <Square className="size-3 fill-current" />
          <span>停止</span>
        </Button>
      </div>
      <div className="v2-meta-row text-[11px] text-ink-3 tabular-nums">
        <span className="inline-flex items-center gap-1">
          <Clock className="size-3" />
          已跑 {formatDurationSeconds(silence.elapsedSec)}
        </span>
        {silence.autoStopRemainingSec !== null ? (
          <span>自动止损剩余 {formatDurationSeconds(silence.autoStopRemainingSec)}</span>
        ) : null}
      </div>
    </div>
  );
}

function ProjectDelegatedExtension({ projectId }: { projectId: string }): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const topicIds = useProjectTopicIds(projectId);
  const delegated = topicIds
    .map((tid) => store.getEntity('topic', tid))
    .filter((t) => Boolean(t && t.custody === 'lead'));

  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
        <span>后台托管执行线</span>
        <span className="font-mono tabular-nums">{delegated.length}</span>
      </div>
      {delegated.length === 0 ? (
        <p className="m-0 rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
          当前没有后台托管中的子话题。
        </p>
      ) : (
        delegated.map((t) =>
          t ? (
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
          ) : null,
        )
      )}
    </section>
  );
}

export function SessionRuntimeDrawer({ targetId }: { targetId: string }): React.ReactElement {
  useWorkspaceVersion();
  const location = useLocation();
  const conn = useConnMeta();
  const activeRuns = useActiveRunIds();
  const { engine } = useWorkspace();
  const nowSec = useSecondClock();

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

  const health = engine.getSessionHealth(scopeKey);
  const watchers = engine.getWatchers(activeTopicId);
  const butlerTracks = engine.getButlerTracks();
  const topicExtra = activeTopicId ? engine.getTopicExtra(activeTopicId) : null;

  const handleStopRun = async (topicId: string, jobId: string, jobKey: string): Promise<void> => {
    try {
      await engine.stopRunByJobId(topicId, jobId, jobKey);
      toast.success('已按单路发出停止指令');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '停止失败');
    }
  };

  const handleCancelWatcher = async (id: string, kind: 'bg' | 'revisit'): Promise<void> => {
    try {
      await engine.cancelWatcher(id, kind);
      toast.success(kind === 'bg' ? '已停止本机长命令' : '已取消自动回看');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '操作失败');
    }
  };

  return (
    <div data-session-runtime-drawer="true" className="flex flex-col gap-5">
      {/* 公共区 1：活跃运行轮（含 7 态 + 1 秒秒表 + 定向停止） */}
      <section className="flex flex-col gap-2">
        <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
          <span className="inline-flex items-center gap-1.5">
            <Activity className="size-3.5" />
            <span>正在运行的轮次</span>
          </span>
          <span className="font-mono tabular-nums">{activeRuns.length}</span>
        </div>
        {activeRuns.length === 0 ? (
          <div className="rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3">
            当前没有在跑的轮次，实时连接状态：{conn.connState === 'live' ? '在线' : conn.connState}。
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {activeRuns.map((runId) => (
              <ActiveRunItem
                key={runId}
                turnId={runId}
                nowSec={nowSec}
                onStop={(tid, jid, jkey) => void handleStopRun(tid, jid, jkey)}
              />
            ))}
          </div>
        )}
      </section>

      {/* 公共区 2：会话健康水位 */}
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

      {/* 公共区 3：本会话消耗摘要 */}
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
                  <Button
                    variant="quiet"
                    size="sm"
                    onClick={() => void handleCancelWatcher(item.id, item.kind as 'bg' | 'revisit')}
                  >
                    {item.kind === 'bg' ? '停止' : '取消'}
                  </Button>
                ) : null}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* 角色扩展区：按当前页面能力按需装配 */}
      {isButlerRoute ? (
        <section className="flex flex-col gap-2">
          <div className="flex items-center justify-between text-[12px] font-semibold text-ink-3">
            <span className="inline-flex items-center gap-1.5">
              <Cpu className="size-3.5" />
              <span>管家同时在做的事</span>
            </span>
            <span className="font-mono tabular-nums">{butlerTracks.length}</span>
          </div>
          {butlerTracks.map((tr) => (
            <div
              key={tr.jobId}
              className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <Badge tone={tr.status === 'running' ? 'brand' : 'neutral'}>{tr.label}</Badge>
                  <span className="truncate font-medium text-ink">{tr.summary}</span>
                </div>
              </div>
              {tr.status === 'running' ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => void handleStopRun('butler', tr.jobId, tr.jobKey)}
                >
                  停此项
                </Button>
              ) : (
                <Badge tone="neutral">已停止</Badge>
              )}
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
