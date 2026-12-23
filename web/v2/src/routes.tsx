/**
 * Covey v2 第一步显式路由注册表：
 * - 任务列表（/ 与 /topics）
 * - 任务详情（/topics/num/:num 按号直达 + /topics/:id）
 * - 配对登录（/login 与 /pair，仅支持一次性配对码与配对链接）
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
import { KeyRound, Laptop, Terminal } from 'lucide-react';
import type { AuthMeResponse } from '@v2/shared';
import {
  extractPairTokenFromSearch,
  formatHubErrorMessage,
  type AuthClient,
  type HubClient,
} from '@v2/net';
import { useConnMeta, useTopicIdByNumber } from '@v2/store';
import { AppShell } from '@v2/shell';
import { Button, cn, Input, Skeleton } from '@v2/ui';
import {
  FailedOpsRetryBar,
  FeatureWorkspaceProvider,
  useImeGuard,
  useWorkspace,
} from '@v2/features/runtime';
import { clearDraftAfterRetriedOp } from '@v2/features/topic/composerDrafts';
import {
  buildTopicPath,
  parseTopicNumberParam,
  sanitizeReturnTo,
} from './routeTable';

export {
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
  authMe: AuthMeResponse | null;
  onAuthenticated: (session?: { device_id?: string; label?: string }) => Promise<void>;
  onLogout: () => Promise<void>;
  onManualResync: () => void;
  swUpdateReady: boolean;
  onApplySwUpdate: () => void;
}

const LazyAllTopicsPage = React.lazy(() =>
  import('@v2/features/cockpit').then((m) => ({ default: m.AllTopicsPage })),
);
const LazyTopicPage = React.lazy(() =>
  import('@v2/features/topic').then((m) => ({ default: m.TopicPage })),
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
        setError(formatHubErrorMessage(err, '未能解析该任务编号'));
      });
    return () => ctrl.abort();
  }, [engine, hubClient, localId, lookupPhase, navigate, parsed, readyToLookup, retryToken, suffix]);

  if (parsed === null) {
    return (
      <div className="rounded-card border border-line bg-surface p-5 text-[14px] text-ink-2">
        任务编号格式不正确（{rawNum ?? '空'}）。
      </div>
    );
  }
  if (localId) {
    return <Navigate to={`${buildTopicPath(localId)}${suffix}`} replace />;
  }
  return (
    <div className="flex flex-col gap-3">
      <FailedOpsRetryBar onRetrySuccess={clearDraftAfterRetriedOp} />
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 text-[14px] text-ink-2">
        <div>{error ? `找不到 T${parsed}：${error}` : `正在按号解析 T${parsed}…`}</div>
        {error ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" onClick={() => setRetryToken((n) => n + 1)}>
              重新查询
            </Button>
            <Button variant="quiet" size="sm" onClick={() => navigate('/')}>
              回到任务列表
            </Button>
          </div>
        ) : null}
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
  onAuthenticated,
  isPairRoute,
}: {
  authClient: AuthClient;
  onAuthenticated: (session?: { device_id?: string; label?: string }) => Promise<void>;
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
  const [deviceLabel, setDeviceLabel] = React.useState('');
  const [status, setStatus] = React.useState<AuthStatusNotice | null>(null);
  const [busy, setBusy] = React.useState(false);
  const ime = useImeGuard();
  const submittedPairTokenRef = React.useRef<string | null>(null);

  const finishAuth = React.useCallback(
    async (session?: { device_id?: string; label?: string }) => {
      await onAuthenticated(session);
      navigate(returnTo, { replace: true });
    },
    [navigate, onAuthenticated, returnTo],
  );

  React.useEffect(() => {
    if (!isPairRoute) return;
    const token = extractPairTokenFromSearch(location.search);
    if (!token || submittedPairTokenRef.current === token) return;
    submittedPairTokenRef.current = token;

    setBusy(true);
    setStatus({ tone: 'info', text: '正在核销一次性配对链接…' });
    // 先清理地址栏中的一次性令牌，避免 StrictMode 重复核销及令牌滞留浏览器历史。
    const cleanPairPath =
      returnTo !== '/' ? `/pair?returnTo=${encodeURIComponent(returnTo)}` : '/pair';
    navigate(cleanPairPath, { replace: true });

    authClient
      .loginWithPairToken(token)
      .then((res) => finishAuth(res))
      .catch((err) => {
        setStatus({
          tone: 'error',
          text: formatHubErrorMessage(err, '配对失败，请重新生成一次性配对码'),
        });
      })
      .finally(() => setBusy(false));
  }, [authClient, finishAuth, isPairRoute, location.search, navigate, returnTo]);

  const handlePairSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (busy || !pairCode.trim()) return;
    setBusy(true);
    setStatus(null);
    try {
      const label = deviceLabel.trim() || undefined;
      const res = await authClient.loginWithPairToken(pairCode, label);
      await finishAuth(res);
    } catch (err) {
      setStatus({
        tone: 'error',
        text: formatHubErrorMessage(err, '配对码无效或已过期，请重新生成'),
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-v2-root="true"
      className="flex min-h-dvh items-center justify-center bg-page p-4 text-ink"
    >
      <div className="flex w-full max-w-[440px] flex-col gap-5 rounded-card border border-line-strong bg-surface p-6 shadow-raised">
        <div className="flex items-center gap-3">
          <span className="inline-flex size-9 shrink-0 items-center justify-center rounded-[10px] bg-brand text-[15px] font-semibold text-brand-fg">
            C
          </span>
          <div className="min-w-0">
            <h1 className="m-0 text-[18px] font-semibold text-ink">配对登录 Covey</h1>
            <p className="m-0 mt-0.5 text-[12px] text-ink-3">
              通过本地端口 http://localhost:18650/ 同源直连工作台
            </p>
          </div>
        </div>

        <form onSubmit={(e) => void handlePairSubmit(e)} className="flex flex-col gap-3">
          <div className="flex flex-col gap-1.5">
            <label
              htmlFor="v2-pair-input"
              className="flex items-center gap-1.5 text-[12px] font-medium text-ink-2"
            >
              <KeyRound className="size-3.5 text-ink-3" />
              <span>一次性配对码</span>
            </label>
            <Input
              id="v2-pair-input"
              value={pairCode}
              autoComplete="one-time-code"
              onChange={(e) => setPairCode(e.target.value)}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              onKeyDown={(e) => {
                ime.guardFormEnter(e);
              }}
              placeholder="粘贴开发机终端生成的配对码"
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <label
              htmlFor="v2-pair-label"
              className="flex items-center gap-1.5 text-[12px] font-medium text-ink-2"
            >
              <Laptop className="size-3.5 text-ink-3" />
              <span>设备备注（可选）</span>
            </label>
            <Input
              id="v2-pair-label"
              value={deviceLabel}
              onChange={(e) => setDeviceLabel(e.target.value)}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              onKeyDown={(e) => {
                ime.guardFormEnter(e);
              }}
              placeholder="如：办公笔记本"
            />
          </div>

          <Button
            type="submit"
            variant="brand"
            size="lg"
            disabled={busy || !pairCode.trim()}
            className="mt-1 w-full"
          >
            {busy ? '正在核销配对码…' : '配对并进入任务列表'}
          </Button>
        </form>

        {status ? (
          <p
            role={status.tone === 'error' ? 'alert' : 'status'}
            className={cn(
              'm-0 rounded-ctl border px-3 py-2 text-[13px]',
              status.tone === 'error'
                ? 'border-err-line bg-err-tint text-err-ink'
                : 'border-brand-line bg-brand-tint text-brand-ink',
            )}
          >
            {status.text}
          </p>
        ) : null}

        <div className="flex flex-col gap-2 rounded-ctl border border-line bg-page p-3.5 text-[12px] leading-relaxed text-ink-2">
          <div className="flex items-center gap-1.5 font-semibold text-ink">
            <Terminal className="size-3.5 text-brand-ink" />
            <span>怎么获取配对链接或配对码</span>
          </div>
          <ol className="m-0 flex flex-col gap-1.5 pl-4">
            <li>
              在自己电脑终端建立转发：
              <code className="ml-1 rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink">
                ssh -N -L 18650:127.0.0.1:18650 &lt;开发机&gt;
              </code>
            </li>
            <li>
              在开发机生成 5 分钟有效的一次性配对链接，直接打开
              <code className="mx-1 rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink">
                http://localhost:18650/pair?token=...
              </code>
              或把配对码粘贴到上方。
            </li>
            <li>配对成功后浏览器写入同源会话凭证（30 天有效），下次打开自动进入任务列表。</li>
          </ol>
        </div>
      </div>
    </div>
  );
}

export function V2Routes({
  hubClient,
  authClient,
  authMe,
  onAuthenticated,
  onLogout,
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
              authMe={authMe}
              onLogout={onLogout}
              onManualResync={onManualResync}
              swUpdateReady={swUpdateReady}
              onApplySwUpdate={onApplySwUpdate}
            />
          </FeatureWorkspaceProvider>
        }
      >
        <Route path="/" element={withLazyView(<LazyAllTopicsPage />)} />
        <Route path="/topics" element={withLazyView(<LazyAllTopicsPage />)} />
        <Route path="/topics/num/:num" element={<TopicByNumberRedirect hubClient={hubClient} />} />
        <Route path="/topics/:id" element={withLazyView(<LazyTopicPage />)} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
