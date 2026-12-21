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
import type { AuthCapabilities } from '@v2/shared';
import {
  extractPairTokenFromSearch,
  isWebAuthnAvailable,
  type AuthClient,
  type HubClient,
  type PushClient,
} from '@v2/net';
import { useConnMeta, useTopicIdByNumber } from '@v2/store';
import { AppShell } from '@v2/shell';
import { Button, cn, Input, Skeleton } from '@v2/ui';
import {
  FailedOpsRetryBar,
  FeatureWorkspaceProvider,
  NewTopicDialog,
  RightRailFeaturePortal,
  useImeGuard,
  useWorkspace,
} from '@v2/features/runtime';
import {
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

const LazyCockpitPage = React.lazy(() =>
  import('@v2/features/cockpit').then((m) => ({ default: m.CockpitPage })),
);
const LazyAllTopicsPage = React.lazy(() =>
  import('@v2/features/cockpit').then((m) => ({ default: m.AllTopicsPage })),
);
const LazyTopicPage = React.lazy(() =>
  import('@v2/features/topic').then((m) => ({ default: m.TopicPage })),
);
const LazyProjectPage = React.lazy(() =>
  import('@v2/features/project').then((m) => ({ default: m.ProjectPage })),
);
const LazyButlerPage = React.lazy(() =>
  import('@v2/features/butler').then((m) => ({ default: m.ButlerPage })),
);

function RouteLoadingFallback(): React.ReactElement {
  return (
    <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5">
      <Skeleton className="h-6 w-40" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-16 w-full" />
    </div>
  );
}

function withLazyView(node: React.ReactNode): React.ReactElement {
  return <React.Suspense fallback={<RouteLoadingFallback />}>{node}</React.Suspense>;
}

function TopicByNumberRedirect({ hubClient }: { hubClient: HubClient }): React.ReactElement {
  const { num: rawNum } = useParams<{ num: string }>();
  const location = useLocation();
  const navigate = useNavigate();
  const conn = useConnMeta();
  const { engine } = useWorkspace();
  const parsed = parseTopicNumberParam(rawNum);
  const localId = useTopicIdByNumber(parsed);
  const [error, setError] = React.useState<string | null>(null);
  const [retryToken, setRetryToken] = React.useState(0);
  const suffix = `${location.search}${location.hash}`;
  const readyToLookup =
    conn.bootstrapped || conn.connState === 'offline' || conn.connState === 'halted';
  const lookupPhase = conn.bootstrapped ? 'bootstrapped' : readyToLookup ? 'degraded' : 'waiting';

  React.useEffect(() => {
    setError(null);
    if (localId || parsed === null || !readyToLookup) return undefined;
    const ctrl = new AbortController();
    hubClient
      .getTopicByNumber(parsed, ctrl.signal)
      .then((topic) => {
        if (ctrl.signal.aborted) return;
        if (!topic || typeof topic.id !== 'string' || !topic.id.trim()) {
          throw new Error('服务端未返回有效的话题标识');
        }
        engine.cacheFetchedTopic(topic);
        navigate(`${buildTopicPath(topic.id)}${suffix}`, {
          replace: true,
          state: { prefetchedTopic: topic },
        });
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        setError(err instanceof Error ? err.message : '未能解析该话题编号');
      });
    return () => ctrl.abort();
  }, [engine, hubClient, localId, lookupPhase, navigate, parsed, readyToLookup, retryToken, suffix]);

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
    <div className="flex flex-col gap-3">
      <FailedOpsRetryBar />
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 text-[14px] text-ink-2">
        <div>{error ? `找不到 T${parsed}：${error}` : `正在按号解析 T${parsed}…`}</div>
        {error ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" onClick={() => setRetryToken((n) => n + 1)}>
              重新查询
            </Button>
            <Button variant="quiet" size="sm" onClick={() => navigate('/')}>
              回到驾驶舱
            </Button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

function SimpleSlotView({ title, hint }: { title: string; hint: string }): React.ReactElement {
  return (
    <div className="flex flex-col gap-3">
      <FailedOpsRetryBar />
      <div className="flex flex-col gap-2 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">{title}</h1>
        <p className="m-0 text-[13px] text-ink-2">{hint}</p>
      </div>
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
      <FailedOpsRetryBar />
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
  const ime = useImeGuard();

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
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  ime.guardFormEnter(e);
                }}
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
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  ime.guardFormEnter(e);
                }}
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
          <FeatureWorkspaceProvider hubClient={hubClient}>
            <AppShell
              hubClient={hubClient}
              onManualResync={onManualResync}
              swUpdateReady={swUpdateReady}
              onApplySwUpdate={onApplySwUpdate}
            />
            <RightRailFeaturePortal />
            <NewTopicDialog />
          </FeatureWorkspaceProvider>
        }
      >
        <Route path="/" element={withLazyView(<LazyCockpitPage />)} />
        <Route path="/butler" element={withLazyView(<LazyButlerPage />)} />
        <Route path="/topics" element={withLazyView(<LazyAllTopicsPage />)} />
        <Route path="/topics/num/:num" element={<TopicByNumberRedirect hubClient={hubClient} />} />
        <Route path="/topics/:id" element={withLazyView(<LazyTopicPage />)} />
        <Route path="/projects/:id" element={withLazyView(<LazyProjectPage />)} />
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
