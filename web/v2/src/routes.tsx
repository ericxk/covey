/**
 * Covey v2 显式路由注册表：
 * 承载主壳路由、按号直达话题解析（/topics/num/:num）、登录与设备配对页，
 * 各业务视图可按路由槽位直接替换挂载，无需改动路径约定。
 */
import * as React from 'react';
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useParams,
} from 'react-router-dom';
import { Bell, KeyRound, ShieldCheck, Smartphone } from 'lucide-react';
import { STATE_LOOK, type AuthCapabilities } from '@v2/shared';
import {
  extractPairTokenFromSearch,
  isWebAuthnAvailable,
  type AuthClient,
  type HubClient,
  type PushClient,
} from '@v2/net';
import {
  useActiveRunIds,
  useAllTopicIds,
  useConnMeta,
  useCursorMeta,
  useDeskTopicIds,
  usePendingQuestionIds,
  useProject,
  useProjectIds,
  useQuestion,
  useStore,
  useTopic,
  useTopicIdByNumber,
} from '@v2/store';
import { AppShell } from '@v2/shell';
import { Badge, Button, cn, Input, TopicTag } from '@v2/ui';
import {
  buildProjectPath,
  buildTopicPath,
  parseTopicNumberParam,
  sanitizeReturnTo,
} from './routeTable';

export {
  buildProjectPath,
  buildSettingsPath,
  buildTopicNumberPath,
  buildTopicPath,
  matchV2Route,
  parseTopicNumberParam,
  sanitizeReturnTo,
  V2_ROUTE_DEFS,
} from './routeTable';
export type {
  RouteStage,
  V2RouteDef,
  V2RouteId,
  V2RouteMatch,
} from './routeTable';

export interface V2RoutesProps {
  hubClient: HubClient;
  authClient: AuthClient;
  pushClient: PushClient;
  authCaps: AuthCapabilities | null;
  onAuthenticated: () => Promise<void>;
  onManualResync: () => void;
  swUpdateReady: boolean;
  onApplySwUpdate: () => void;
}

function QuestionSummaryRow({ questionId }: { questionId: string }): React.ReactElement | null {
  const q = useQuestion(questionId);
  const store = useStore();
  if (!q) return null;
  return (
    <div className="flex items-center justify-between gap-3 rounded-ctl border border-line bg-surface px-4 py-3 shadow-hairline">
      <div className="min-w-0 flex-1">
        <div className="truncate text-[14px] font-semibold text-ink">{q.title}</div>
        {q.summary ? <div className="mt-0.5 truncate text-[12px] text-ink-2">{q.summary}</div> : null}
      </div>
      <Button
        variant="brand"
        size="sm"
        onClick={() =>
          store.openRightRail('topic_ctx', q.topic_id, { title: '问题来源上下文' })
        }
      >
        查看出处
      </Button>
    </div>
  );
}

function ProjectSummaryCard({ projectId }: { projectId: string }): React.ReactElement | null {
  const project = useProject(projectId);
  const navigate = useNavigate();
  const store = useStore();
  if (!project) return null;
  const look = STATE_LOOK[project.tone] ?? STATE_LOOK.idle;

  return (
    <button
      type="button"
      onClick={() => {
        const path = buildProjectPath(project.id);
        store.openWorkTab({
          id: `project:${project.id}`,
          path,
          title: project.title,
          kind: 'project',
          preview: false,
        });
        navigate(path);
      }}
      className="v2-focus flex cursor-pointer flex-col gap-2 rounded-card border border-line bg-surface p-4 text-left shadow-card transition-colors hover:border-line-strong"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-[14px] font-semibold text-ink">{project.title}</span>
        <Badge tone={look.tone}>{look.word}</Badge>
      </div>
      <div className="flex items-center gap-3 text-[12px] text-ink-3 tabular-nums">
        <span>待处理 {project.pending_count}</span>
        <span>在做 {project.running_count}</span>
        <span>{project.mode === 'group' ? '手动分组' : '负责人专项'}</span>
      </div>
      {project.lead_attention ? (
        <div className="truncate rounded-chip bg-warn-tint px-2 py-1 text-[12px] text-warn-ink">
          {project.lead_attention}
        </div>
      ) : null}
    </button>
  );
}

function TopicRowCard({ topicId }: { topicId: string }): React.ReactElement | null {
  const topic = useTopic(topicId);
  const navigate = useNavigate();
  const store = useStore();
  if (!topic) return null;
  const look = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;

  return (
    <div className="flex items-center justify-between gap-3 rounded-ctl border border-line bg-surface px-3.5 py-2.5">
      <button
        type="button"
        onClick={() => {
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
        }}
        className="v2-focus flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 border-0 bg-transparent p-0 text-left"
      >
        <TopicTag number={topic.number} />
        <span className="min-w-0 flex-1 truncate text-[14px] font-medium text-ink">
          {topic.title || '未命名话题'}
        </span>
        <Badge tone={look.tone}>{look.word}</Badge>
      </button>
      <Button
        variant="quiet"
        size="sm"
        onClick={() =>
          store.openRightRail('topic_ctx', topic.id, {
            title: topic.number ? `T${topic.number} 上下文` : '话题上下文',
          })
        }
      >
        侧栏看
      </Button>
    </div>
  );
}

const CONN_STATE_LABELS: Record<string, string> = {
  live: '已连接',
  connecting: '连接中',
  reconnecting: '重连中',
  grace: '更新重连中',
  resyncing: '重同步中',
  halted: '同步已暂停',
  offline: '离线',
  idle: '未连接',
};

function CockpitShellView(): React.ReactElement {
  const conn = useConnMeta();
  const cursor = useCursorMeta();
  const pendingQuestions = usePendingQuestionIds();
  const projectIds = useProjectIds();
  const deskTopicIds = useDeskTopicIds();
  const activeRuns = useActiveRunIds();

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="m-0 text-[20px] font-semibold text-ink">驾驶舱</h1>
          <p className="mt-1 mb-0 text-[13px] text-ink-3">
            {conn.bootstrapped
              ? `已同步游标 #${cursor.seq} · 在做 ${activeRuns.length} · 待你拍板 ${pendingQuestions.length}`
              : '工作台已就绪，正在等待实时状态连接'}
          </p>
        </div>
        <Badge tone={conn.connState === 'live' ? 'ok' : 'neutral'}>
          {CONN_STATE_LABELS[conn.connState] ?? conn.connState}
        </Badge>
      </div>

      <section className="flex flex-col gap-2.5">
        <h2 className="m-0 text-[14px] font-semibold text-ink">待处理审批与问题卡</h2>
        {pendingQuestions.length === 0 ? (
          <div className="rounded-card border border-line bg-surface p-4 text-[13px] text-ink-3">
            当前没有等你拍板的问题卡。
          </div>
        ) : (
          pendingQuestions.map((qid) => <QuestionSummaryRow key={qid} questionId={qid} />)
        )}
      </section>

      <section className="flex flex-col gap-2.5">
        <h2 className="m-0 text-[14px] font-semibold text-ink">我的专项</h2>
        {projectIds.length === 0 ? (
          <div className="rounded-card border border-line bg-surface p-4 text-[13px] text-ink-3">
            暂无活跃专项，可前往管家开新专项或等待增量推送。
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {projectIds.map((pid) => (
              <ProjectSummaryCard key={pid} projectId={pid} />
            ))}
          </div>
        )}
      </section>

      <section className="flex flex-col gap-2.5">
        <h2 className="m-0 text-[14px] font-semibold text-ink">我的在手话题</h2>
        {deskTopicIds.length === 0 ? (
          <div className="rounded-card border border-line bg-surface p-4 text-[13px] text-ink-3">
            暂无在手话题。
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {deskTopicIds.slice(0, 20).map((tid) => (
              <TopicRowCard key={tid} topicId={tid} />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

function AllTopicsShellView(): React.ReactElement {
  const allIds = useAllTopicIds();
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between">
        <h1 className="m-0 text-[20px] font-semibold text-ink">全部话题</h1>
        <Badge tone="neutral">{allIds.length} 个</Badge>
      </div>
      {allIds.length === 0 ? (
        <div className="rounded-card border border-line bg-surface p-4 text-[13px] text-ink-3">
          当前实体库暂无话题记录。
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {allIds.map((tid) => (
            <TopicRowCard key={tid} topicId={tid} />
          ))}
        </div>
      )}
    </div>
  );
}

function TopicByNumberRedirect({ hubClient }: { hubClient: HubClient }): React.ReactElement {
  const { num: rawNum } = useParams<{ num: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const conn = useConnMeta();
  const parsed = parseTopicNumberParam(rawNum);
  const localId = useTopicIdByNumber(parsed);
  const [error, setError] = React.useState<string | null>(null);
  const suffix = `${location.search}${location.hash}`;

  React.useEffect(() => {
    setError(null);
    if (localId || parsed === null) return undefined;
    // 冷启动等待首屏 bootstrap 完成再决定是否按号拉取，避免命中已下发话题时多发一次请求。
    if (!conn.bootstrapped && conn.connState !== 'offline' && conn.connState !== 'halted') {
      return undefined;
    }
    const ctrl = new AbortController();
    hubClient
      .getTopicByNumber(parsed, ctrl.signal)
      .then((topic) => {
        if (ctrl.signal.aborted) return;
        if (!topic || typeof topic.id !== 'string' || !topic.id.trim()) {
          throw new Error('服务端未返回有效的话题标识');
        }
        navigate(`${buildTopicPath(topic.id)}${suffix}`, { replace: true });
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : '未能解析该话题编号');
      });
    return () => ctrl.abort();
  }, [conn.bootstrapped, conn.connState, hubClient, localId, navigate, parsed, rawNum, suffix]);

  if (parsed === null) {
    return (
      <div className="rounded-card border border-line bg-surface p-5 text-[14px] text-ink-2">
        话题编号格式不正确（{rawNum ?? '空'}）。
      </div>
    );
  }
  if (localId) {
    return <Navigate to={`${buildTopicPath(localId)}${suffix}`} replace />;
  }
  return (
    <div className="rounded-card border border-line bg-surface p-5 text-[14px] text-ink-2">
      {error ? `找不到 T${parsed}：${error}` : `正在按号解析 T${parsed}…`}
    </div>
  );
}

function TopicShellView(): React.ReactElement {
  const { id } = useParams<{ id: string }>();
  const topic = useTopic(id);
  const store = useStore();
  return (
    <div className="flex flex-col gap-4 rounded-card border border-line bg-surface p-5 shadow-card">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <TopicTag number={topic?.number} />
          <h1 className="m-0 text-[18px] font-semibold text-ink">
            {topic?.title ?? `话题 ${id ?? ''}`}
          </h1>
        </div>
        {id ? (
          <Button
            variant="secondary"
            size="sm"
            onClick={() => store.openRightRail('branch', id, { title: '静默共创', splitMode: true })}
          >
            打开共创右分屏
          </Button>
        ) : null}
      </div>
      <p className="m-0 text-[13px] text-ink-2">
        {topic?.summary || '话题对话主视图将由后续业务包接入，当前路由与实体订阅已就绪。'}
      </p>
    </div>
  );
}

function ProjectShellView(): React.ReactElement {
  const { id } = useParams<{ id: string }>();
  const project = useProject(id);
  return (
    <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
      <h1 className="m-0 text-[18px] font-semibold text-ink">
        {project?.title ?? `专项 ${id ?? ''}`}
      </h1>
      <p className="m-0 text-[13px] text-ink-2">
        专项负责人对话流与顶部话题速查带将在本路由位接力挂载。
      </p>
    </div>
  );
}

function SimpleSlotView({ title, hint }: { title: string; hint: string }): React.ReactElement {
  return (
    <div className="flex flex-col gap-2 rounded-card border border-line bg-surface p-5 shadow-card">
      <h1 className="m-0 text-[18px] font-semibold text-ink">{title}</h1>
      <p className="m-0 text-[13px] text-ink-2">{hint}</p>
    </div>
  );
}

function SettingsCoreSlotView({
  authClient,
  pushClient,
  authCaps,
}: {
  authClient: AuthClient;
  pushClient: PushClient;
  authCaps: AuthCapabilities | null;
}): React.ReactElement {
  const { section } = useParams<{ section?: string }>();
  const pushEnv = pushClient.getEnvironment();
  const [notice, setNotice] = React.useState<string>('');
  const [busy, setBusy] = React.useState(false);

  const handleEnablePush = async (): Promise<void> => {
    setBusy(true);
    setNotice('');
    try {
      await pushClient.enableFromUserGesture({ label: 'Covey Web' });
      setNotice('推送通知已开启');
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const handleBindPasskey = async (): Promise<void> => {
    setBusy(true);
    setNotice('');
    try {
      await authClient.registerPasskey('本机通行密钥');
      setNotice('通行密钥已绑定');
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-col gap-4">
      <h1 className="m-0 text-[20px] font-semibold text-ink">
        设置{section ? ` · ${section}` : ''}
      </h1>

      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <div className="flex items-center gap-2 text-[15px] font-semibold text-ink">
          <KeyRound className="size-4 text-brand-ink" />
          <span>通行密钥与设备</span>
        </div>
        <p className="m-0 text-[13px] text-ink-2">
          绑定 Face ID / Touch ID 通行密钥后，无需飞书即可一键登录工作台。
        </p>
        <div>
          <Button
            variant="brand"
            size="sm"
            disabled={busy || !isWebAuthnAvailable() || authCaps?.passkey_supported === false}
            onClick={() => void handleBindPasskey()}
          >
            绑定本机通行密钥
          </Button>
        </div>
      </div>

      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <div className="flex items-center gap-2 text-[15px] font-semibold text-ink">
          <Bell className="size-4 text-brand-ink" />
          <span>Web Push 通知</span>
        </div>
        {pushEnv.state === 'ios_install_required' ? (
          <div className="rounded-ctl border border-line bg-page p-3 text-[13px] text-ink-2">
            <div className="flex items-center gap-1.5 font-medium text-ink">
              <Smartphone className="size-4" />
              <span>iOS Safari 需先添加到主屏幕才能开启系统推送</span>
            </div>
            <ol className="mt-2 mb-0 flex flex-col gap-1 pl-5">
              {pushEnv.guideSteps.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          </div>
        ) : (
          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="secondary"
              size="sm"
              disabled={busy || pushEnv.state === 'unsupported' || pushEnv.state === 'denied'}
              onClick={() => void handleEnablePush()}
            >
              {pushEnv.state === 'granted' ? '重新同步推送订阅' : '开启推送通知'}
            </Button>
            <span className="text-[12px] text-ink-3">当前权限状态：{pushEnv.state}</span>
          </div>
        )}
        {notice ? <p className="m-0 text-[13px] text-brand-ink">{notice}</p> : null}
      </div>
    </div>
  );
}

interface AuthStatusNotice {
  tone: 'info' | 'error';
  text: string;
}

function AuthPageView({
  authClient,
  authCaps,
  onAuthenticated,
  isPairRoute,
}: {
  authClient: AuthClient;
  authCaps: AuthCapabilities | null;
  onAuthenticated: () => Promise<void>;
  isPairRoute: boolean;
}): React.ReactElement {
  const location = useLocation();
  const navigate = useNavigate();
  const returnTo = React.useMemo(
    () => sanitizeReturnTo(new URLSearchParams(location.search).get('returnTo')),
    [location.search],
  );
  const [pairCode, setPairCode] = React.useState(
    () => extractPairTokenFromSearch(location.search) ?? '',
  );
  const [password, setPassword] = React.useState('');
  const [approvalCode, setApprovalCode] = React.useState<string | null>(null);
  const [pollingApproval, setPollingApproval] = React.useState(false);
  const [status, setStatus] = React.useState<AuthStatusNotice | null>(null);
  const [busy, setBusy] = React.useState(false);

  const submittedPairTokenRef = React.useRef<string | null>(null);
  const approvalAbortRef = React.useRef<AbortController | null>(null);

  const stopApprovalPolling = React.useCallback((clearCode = true): void => {
    approvalAbortRef.current?.abort();
    approvalAbortRef.current = null;
    setPollingApproval(false);
    if (clearCode) setApprovalCode(null);
  }, []);

  React.useEffect(() => {
    return () => {
      approvalAbortRef.current?.abort();
      approvalAbortRef.current = null;
    };
  }, []);

  const finishAuth = React.useCallback(async () => {
    stopApprovalPolling(false);
    await onAuthenticated();
    navigate(returnTo, { replace: true });
  }, [navigate, onAuthenticated, returnTo, stopApprovalPolling]);

  React.useEffect(() => {
    if (!isPairRoute) return;
    const token = extractPairTokenFromSearch(location.search);
    if (!token || submittedPairTokenRef.current === token) return;
    submittedPairTokenRef.current = token;

    setBusy(true);
    setStatus({ tone: 'info', text: '正在核销一次性配对链接…' });
    // 通过 React Router 清理地址栏中的一次性令牌，避免 StrictMode 重复核销及令牌滞留历史记录。
    const cleanPairPath =
      returnTo !== '/' ? `/pair?returnTo=${encodeURIComponent(returnTo)}` : '/pair';
    navigate(cleanPairPath, { replace: true });

    authClient
      .loginWithPairToken(token)
      .then(() => finishAuth())
      .catch((err) => {
        setStatus({
          tone: 'error',
          text: err instanceof Error ? err.message : '配对失败，请重新生成配对码',
        });
      })
      .finally(() => setBusy(false));
  }, [authClient, finishAuth, isPairRoute, location.search, navigate, returnTo]);

  const handlePasskeyLogin = async (): Promise<void> => {
    stopApprovalPolling();
    setBusy(true);
    setStatus(null);
    try {
      await authClient.loginWithPasskey();
      await finishAuth();
    } catch (err) {
      setStatus({
        tone: 'error',
        text: err instanceof Error ? err.message : '通行密钥登录失败',
      });
    } finally {
      setBusy(false);
    }
  };

  const handlePairSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    stopApprovalPolling();
    setBusy(true);
    setStatus(null);
    try {
      await authClient.loginWithPairToken(pairCode);
      await finishAuth();
    } catch (err) {
      setStatus({
        tone: 'error',
        text: err instanceof Error ? err.message : '配对码无效或已过期',
      });
    } finally {
      setBusy(false);
    }
  };

  const handlePasswordSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    stopApprovalPolling();
    setBusy(true);
    setStatus(null);
    try {
      await authClient.loginWithPassword(password);
      setPassword('');
      await finishAuth();
    } catch (err) {
      setStatus({
        tone: 'error',
        text: err instanceof Error ? err.message : '口令验证失败，请重试',
      });
    } finally {
      setBusy(false);
    }
  };

  const handleCancelApproval = (): void => {
    stopApprovalPolling();
    setStatus({ tone: 'info', text: '已取消等待审批码确认' });
  };

  const handleRequestApproval = async (): Promise<void> => {
    stopApprovalPolling(false);
    const ctrl = new AbortController();
    approvalAbortRef.current = ctrl;

    setBusy(true);
    setStatus(null);
    try {
      const req = await authClient.requestApprovalCode();
      if (ctrl.signal.aborted || approvalAbortRef.current !== ctrl) return;
      setApprovalCode(req.code);
      setPollingApproval(true);
      setBusy(false);
      setStatus({
        tone: 'info',
        text: `请在终端运行批准命令或在已登录设备上确认此 ${req.code.length} 位审批码，正在等待批准…`,
      });

      const result = await authClient.waitForApproval(req.request_id, {
        signal: ctrl.signal,
        expiresAt: req.expires_at,
      });
      if (ctrl.signal.aborted || approvalAbortRef.current !== ctrl) return;
      setPollingApproval(false);

      if (result.status === 'approved') {
        setBusy(true);
        setStatus({ tone: 'info', text: '审批已通过，正在进入工作台…' });
        await finishAuth();
      } else if (result.status === 'denied') {
        setApprovalCode(null);
        setStatus({ tone: 'error', text: '审批请求已被拒绝，请重新申请' });
      } else {
        setApprovalCode(null);
        setStatus({ tone: 'error', text: '审批码已过期，请重新申请' });
      }
    } catch (err) {
      if (ctrl.signal.aborted || approvalAbortRef.current !== ctrl) return;
      setPollingApproval(false);
      setApprovalCode(null);
      setStatus({
        tone: 'error',
        text: err instanceof Error ? err.message : '获取或轮询审批码失败',
      });
    } finally {
      if (approvalAbortRef.current === ctrl) {
        approvalAbortRef.current = null;
        setBusy(false);
      }
    }
  };

  const showPair = authCaps?.pair_enabled !== false;
  const showApproval = authCaps?.approval_code_enabled !== false;
  const showPassword = authCaps?.password_enabled === true;

  return (
    <div
      data-v2-root="true"
      className="flex min-h-dvh items-center justify-center bg-page p-4 text-ink"
    >
      <div className="flex w-full max-w-[400px] flex-col gap-5 rounded-card border border-line-strong bg-surface p-6 shadow-raised">
        <div className="flex items-center gap-2.5">
          <span className="inline-flex size-8 items-center justify-center rounded-[9px] bg-brand text-[14px] font-semibold text-brand-fg">
            C
          </span>
          <div>
            <h1 className="m-0 text-[17px] font-semibold text-ink">登录 Covey</h1>
            <p className="m-0 text-[12px] text-ink-3">同源直连工作台 · 通行密钥与设备认证</p>
          </div>
        </div>

        <Button
          variant="brand"
          size="lg"
          disabled={busy || !isWebAuthnAvailable() || authCaps?.passkey_supported === false}
          onClick={() => void handlePasskeyLogin()}
          className="w-full"
        >
          <ShieldCheck className="size-4" />
          使用通行密钥登录
        </Button>

        {showPair ? (
          <form onSubmit={(e) => void handlePairSubmit(e)} className="flex flex-col gap-2.5">
            <label htmlFor="v2-pair-input" className="text-[12px] font-medium text-ink-2">
              一次性配对码
            </label>
            <div className="flex gap-2">
              <Input
                id="v2-pair-input"
                value={pairCode}
                onChange={(e) => setPairCode(e.target.value)}
                placeholder="输入终端生成的配对码"
              />
              <Button type="submit" variant="secondary" disabled={busy || !pairCode.trim()}>
                配对
              </Button>
            </div>
          </form>
        ) : null}

        {showPassword ? (
          <form
            onSubmit={(e) => void handlePasswordSubmit(e)}
            className="flex flex-col gap-2.5 border-t border-line pt-4"
          >
            <label htmlFor="v2-password-input" className="text-[12px] font-medium text-ink-2">
              主口令登录
            </label>
            <div className="flex gap-2">
              <Input
                id="v2-password-input"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="输入本地主口令"
              />
              <Button type="submit" variant="secondary" disabled={busy || !password}>
                登录
              </Button>
            </div>
          </form>
        ) : null}

        {showApproval ? (
          <div className="flex flex-col gap-2 border-t border-line pt-4">
            <div className="flex items-center gap-2">
              <Button
                variant="quiet"
                size="sm"
                disabled={busy}
                onClick={() => void handleRequestApproval()}
                className="flex-1"
              >
                {pollingApproval ? '重新申请审批码' : '申请审批码登录'}
              </Button>
              {pollingApproval ? (
                <Button variant="secondary" size="sm" onClick={handleCancelApproval}>
                  取消等待
                </Button>
              ) : null}
            </div>
            {approvalCode ? (
              <div className="rounded-ctl bg-inset px-3 py-3 text-center font-mono text-[24px] font-semibold tracking-[0.2em] text-ink">
                {approvalCode}
              </div>
            ) : null}
          </div>
        ) : null}

        {status ? (
          <p
            role={status.tone === 'error' ? 'alert' : 'status'}
            className={cn(
              'm-0 text-[13px]',
              status.tone === 'error' ? 'text-err-ink' : 'text-ink-2',
            )}
          >
            {status.text}
          </p>
        ) : null}
      </div>
    </div>
  );
}

export function V2Routes({
  hubClient,
  authClient,
  pushClient,
  authCaps,
  onAuthenticated,
  onManualResync,
  swUpdateReady,
  onApplySwUpdate,
}: V2RoutesProps): React.ReactElement {
  return (
    <Routes>
      <Route
        path="/login"
        element={
          <AuthPageView
            authClient={authClient}
            authCaps={authCaps}
            onAuthenticated={onAuthenticated}
            isPairRoute={false}
          />
        }
      />
      <Route
        path="/pair"
        element={
          <AuthPageView
            authClient={authClient}
            authCaps={authCaps}
            onAuthenticated={onAuthenticated}
            isPairRoute
          />
        }
      />
      <Route
        element={
          <AppShell
            hubClient={hubClient}
            onManualResync={onManualResync}
            swUpdateReady={swUpdateReady}
            onApplySwUpdate={onApplySwUpdate}
          />
        }
      >
        <Route path="/" element={<CockpitShellView />} />
        <Route
          path="/butler"
          element={
            <SimpleSlotView
              title="管家"
              hint="管家对话与同时在做的事视图将在本路由位接力挂载。"
            />
          }
        />
        <Route path="/topics" element={<AllTopicsShellView />} />
        <Route path="/topics/num/:num" element={<TopicByNumberRedirect hubClient={hubClient} />} />
        <Route path="/topics/:id" element={<TopicShellView />} />
        <Route path="/projects/:id" element={<ProjectShellView />} />
        <Route
          path="/browser"
          element={
            <SimpleSlotView
              title="网页签"
              hint="常驻浏览器同源直连（/api/v1/browser/ws）将在本路由位接力挂载。"
            />
          }
        />
        <Route
          path="/settings"
          element={
            <SettingsCoreSlotView
              authClient={authClient}
              pushClient={pushClient}
              authCaps={authCaps}
            />
          }
        />
        <Route
          path="/settings/:section"
          element={
            <SettingsCoreSlotView
              authClient={authClient}
              pushClient={pushClient}
              authCaps={authCaps}
            />
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
