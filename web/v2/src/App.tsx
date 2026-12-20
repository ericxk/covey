/**
 * Covey v2 应用根组件：
 * 串联认证能力探测 -> /api/v1/bootstrap -> 单条 /api/v1/ws 游标增量流 -> 归一化 EntityStore -> 路由表，
 * 具备 AbortSignal 防竞态清理、同源单斜杠 returnTo 深链回跳、ErrorBoundary 兜底与 SW 安全更新。
 */
import * as React from 'react';
import { ErrorBoundary, type FallbackProps } from 'react-error-boundary';
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom';
import type { AuthCapabilities } from '@v2/shared';
import {
  createAuthClient,
  createHubClient,
  createPushClient,
  HubWsClient,
  registerServiceWorker,
  type SwRegistrationHandle,
} from '@v2/net';
import { EntityStore, StoreProvider, type ThemeMode } from '@v2/store';
import { Button } from '@v2/ui';
import { sanitizeReturnTo } from './routeTable';
import { V2Routes } from './routes';

function readInitialTheme(): ThemeMode {
  if (typeof document !== 'undefined' && document.documentElement.dataset.theme === 'dark') {
    return 'dark';
  }
  return 'light';
}

function RootErrorFallback({ error, resetErrorBoundary }: FallbackProps): React.ReactElement {
  const detail = error instanceof Error ? error.message : String(error ?? '未知异常');
  return (
    <div
      data-v2-root="true"
      className="flex min-h-dvh items-center justify-center bg-page p-6 text-ink"
    >
      <div className="flex w-full max-w-[440px] flex-col gap-3 rounded-card border border-line-strong bg-surface p-6 shadow-raised">
        <h1 className="m-0 text-[17px] font-semibold text-ink">工作台界面遇到异常</h1>
        <p className="m-0 text-[13px] text-ink-2">
          渲染过程发生错误，但你在服务端的数据不受影响：{detail}
        </p>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button variant="brand" size="sm" onClick={resetErrorBoundary}>
            重试加载
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => {
              if (typeof window !== 'undefined') window.location.reload();
            }}
          >
            刷新页面
          </Button>
        </div>
      </div>
    </div>
  );
}

function RuntimeApp(): React.ReactElement {
  const navigate = useNavigate();
  const location = useLocation();

  const store = React.useMemo(() => new EntityStore(readInitialTheme()), []);
  const mountedRef = React.useRef(true);
  const fullPathRef = React.useRef(`${location.pathname}${location.search}${location.hash}`);
  fullPathRef.current = `${location.pathname}${location.search}${location.hash}`;
  const pathnameRef = React.useRef(location.pathname);
  pathnameRef.current = location.pathname;

  const wsRef = React.useRef<HubWsClient | null>(null);
  const bootstrapInFlightRef = React.useRef<{
    promise: Promise<void>;
    ctrl: AbortController;
  } | null>(null);

  const abortBootstrap = React.useCallback((): void => {
    const active = bootstrapInFlightRef.current;
    if (!active) return;
    bootstrapInFlightRef.current = null;
    active.ctrl.abort();
  }, []);

  const redirectToLogin = React.useCallback((): void => {
    abortBootstrap();
    wsRef.current?.stop();
    store.clearOps();
    if (pathnameRef.current === '/login' || pathnameRef.current === '/pair') return;
    const safeReturnTo = sanitizeReturnTo(fullPathRef.current);
    const loginUrl =
      safeReturnTo !== '/' ? `/login?returnTo=${encodeURIComponent(safeReturnTo)}` : '/login';
    navigate(loginUrl, { replace: true });
  }, [abortBootstrap, navigate, store]);

  const hubClient = React.useMemo(
    () =>
      createHubClient({
        onUnauthorized: () => {
          redirectToLogin();
        },
      }),
    [redirectToLogin],
  );
  const authClient = React.useMemo(() => createAuthClient(hubClient), [hubClient]);
  const pushClient = React.useMemo(() => createPushClient(hubClient), [hubClient]);

  const [authCaps, setAuthCaps] = React.useState<AuthCapabilities | null>(null);
  const [swUpdateReady, setSwUpdateReady] = React.useState(false);
  const swApplyRef = React.useRef<(() => void) | null>(null);

  const bootstrapAndConnect = React.useCallback(
    (outerSignal?: AbortSignal): Promise<void> => {
      if (outerSignal?.aborted) return Promise.resolve();
      const existing = bootstrapInFlightRef.current;
      if (existing && !existing.ctrl.signal.aborted) {
        return existing.promise;
      }

      const ctrl = new AbortController();
      const onOuterAbort = (): void => {
        if (bootstrapInFlightRef.current?.ctrl === ctrl) {
          bootstrapInFlightRef.current = null;
        }
        ctrl.abort();
      };
      if (outerSignal) {
        outerSignal.addEventListener('abort', onOuterAbort, { once: true });
      }

      const promise = (async (): Promise<void> => {
        try {
          const payload = await hubClient.getBootstrap(ctrl.signal);
          if (ctrl.signal.aborted || !mountedRef.current) return;
          store.applyBootstrap(payload);
          if (payload.auth_caps) setAuthCaps(payload.auth_caps);

          if (!wsRef.current) {
            wsRef.current = new HubWsClient({
              onStateChange: (state, meta) => {
                store.setConnState(state, {
                  graceUntil: meta.graceUntil,
                  attempts: meta.attempts,
                  error: meta.error,
                });
              },
              onHelloOk: (frame) => store.applyHelloOk(frame),
              onDelta: (frame) => {
                store.applyDelta(frame);
              },
              onTurnLive: (frame) => store.applyTurnLive(frame),
              onTurnStep: (frame) => store.applyTurnStep(frame),
              onResync: async () => {
                const fresh = await hubClient.getBootstrap();
                store.applyBootstrap(fresh);
                return { generation: fresh.generation, afterSeq: fresh.head_seq };
              },
              onAuthExpired: () => {
                redirectToLogin();
              },
              onReplaced: () => {
                store.setConnState('offline', {
                  error: '连接已被新会话接管，点击重新连接可恢复本页同步',
                });
              },
            });
          }

          if (ctrl.signal.aborted || !mountedRef.current) return;
          wsRef.current.start({
            generation: payload.generation,
            afterSeq: payload.head_seq,
          });
        } finally {
          outerSignal?.removeEventListener('abort', onOuterAbort);
          if (bootstrapInFlightRef.current?.ctrl === ctrl) {
            bootstrapInFlightRef.current = null;
          }
        }
      })();

      bootstrapInFlightRef.current = { promise, ctrl };
      return promise;
    },
    [hubClient, redirectToLogin, store],
  );

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortBootstrap();
      wsRef.current?.stop();
      store.dispose();
    };
  }, [abortBootstrap, store]);

  React.useEffect(() => {
    if (typeof window === 'undefined' || !import.meta.env.PROD) return undefined;
    let disposed = false;
    let handle: SwRegistrationHandle | null = null;

    void registerServiceWorker({
      onUpdateReady: (applyUpdate) => {
        if (disposed) return;
        swApplyRef.current = applyUpdate;
        setSwUpdateReady(true);
      },
      onNavigate: (url) => {
        if (disposed) return;
        navigate(sanitizeReturnTo(url));
      },
    })
      .then((regHandle) => {
        if (disposed) {
          regHandle?.dispose();
          return;
        }
        handle = regHandle;
      })
      .catch(() => {
        /* 非 HTTPS 或受限环境跳过 SW 注册 */
      });

    return () => {
      disposed = true;
      handle?.dispose();
      handle = null;
    };
  }, [navigate]);

  React.useEffect(() => {
    const ctrl = new AbortController();

    authClient
      .getCapabilities(ctrl.signal)
      .then((caps) => {
        if (ctrl.signal.aborted) return undefined;
        setAuthCaps(caps);
        if (caps.authenticated) {
          return bootstrapAndConnect(ctrl.signal);
        }
        if (pathnameRef.current !== '/login' && pathnameRef.current !== '/pair') {
          redirectToLogin();
        }
        return undefined;
      })
      .catch((err) => {
        if (ctrl.signal.aborted) return;
        const message = err instanceof Error ? err.message : '无法连接至本地 Hub 服务';
        store.setConnState('offline', { error: message });
      });

    return () => {
      ctrl.abort();
      abortBootstrap();
      wsRef.current?.stop();
    };
  }, [abortBootstrap, authClient, bootstrapAndConnect, redirectToLogin, store]);

  const handleManualResync = React.useCallback(() => {
    if (wsRef.current) {
      void wsRef.current.manualResync().catch((err) => {
        store.setConnState('offline', {
          error: err instanceof Error ? err.message : '重新连接失败',
        });
      });
    } else {
      void bootstrapAndConnect().catch((err) => {
        store.setConnState('offline', {
          error: err instanceof Error ? err.message : '重新连接失败',
        });
      });
    }
  }, [bootstrapAndConnect, store]);

  const handleApplySwUpdate = React.useCallback(() => {
    swApplyRef.current?.();
  }, []);

  return (
    <StoreProvider store={store}>
      <V2Routes
        hubClient={hubClient}
        authClient={authClient}
        pushClient={pushClient}
        authCaps={authCaps}
        onAuthenticated={bootstrapAndConnect}
        onManualResync={handleManualResync}
        swUpdateReady={swUpdateReady}
        onApplySwUpdate={handleApplySwUpdate}
      />
    </StoreProvider>
  );
}

export function App(): React.ReactElement {
  return (
    <ErrorBoundary FallbackComponent={RootErrorFallback}>
      <BrowserRouter>
        <RuntimeApp />
      </BrowserRouter>
    </ErrorBoundary>
  );
}
