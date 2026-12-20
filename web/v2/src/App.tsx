/**
 * Covey v2 应用根组件：
 * 串联认证能力探测 -> /api/v1/bootstrap -> 单条 /api/v1/ws 游标增量流 -> 归一化 EntityStore -> 路由表；
 * 通过 navigateRef 稳定根回调，保证普通 SPA 切路由绝不断开 WS、不重拉 bootstrap、不重注 SW。
 */
import * as React from 'react';
import { ErrorBoundary, type FallbackProps } from 'react-error-boundary';
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom';
import type { AuthCapabilities } from '@v2/shared';
import {
  createAuthClient,
  createHubClient,
  createPushClient,
  HubRequestError,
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

function createAbortError(): Error {
  const err = new Error('请求已取消');
  err.name = 'AbortError';
  return err;
}

function isAbortOrUnauthorized(err: unknown): boolean {
  if (err instanceof Error && err.name === 'AbortError') return true;
  if (err instanceof HubRequestError && err.status === 401) return true;
  return false;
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

interface BootstrapFlight {
  ctrl: AbortController;
  waiters: number;
  promise: Promise<void>;
}

function RuntimeApp(): React.ReactElement {
  const navigate = useNavigate();
  const location = useLocation();

  const store = React.useMemo(() => new EntityStore(readInitialTheme()), []);
  const mountedRef = React.useRef(true);
  // react-router 在 <BrowserRouter> 下的 useNavigate() 随 pathname 变动，经 ref 隔离避免普通切页重拉 WS/SW。
  const navigateRef = React.useRef(navigate);
  navigateRef.current = navigate;

  const fullPathRef = React.useRef(`${location.pathname}${location.search}${location.hash}`);
  fullPathRef.current = `${location.pathname}${location.search}${location.hash}`;
  const pathnameRef = React.useRef(location.pathname);
  pathnameRef.current = location.pathname;

  const wsRef = React.useRef<HubWsClient | null>(null);
  const bootstrapFlightRef = React.useRef<BootstrapFlight | null>(null);
  const resyncAbortRef = React.useRef<AbortController | null>(null);

  const abortBootstrap = React.useCallback((): void => {
    const active = bootstrapFlightRef.current;
    if (!active) return;
    bootstrapFlightRef.current = null;
    active.ctrl.abort();
  }, []);

  const abortResync = React.useCallback((): void => {
    const active = resyncAbortRef.current;
    if (!active) return;
    resyncAbortRef.current = null;
    active.abort();
  }, []);

  const redirectToLogin = React.useCallback((): void => {
    abortBootstrap();
    abortResync();
    wsRef.current?.stop();
    store.clearOps();
    if (pathnameRef.current === '/login' || pathnameRef.current === '/pair') return;
    const safeReturnTo = sanitizeReturnTo(fullPathRef.current);
    const loginUrl =
      safeReturnTo !== '/' ? `/login?returnTo=${encodeURIComponent(safeReturnTo)}` : '/login';
    navigateRef.current(loginUrl, { replace: true });
  }, [abortBootstrap, abortResync, store]);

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
      if (outerSignal?.aborted) {
        return Promise.reject(createAbortError());
      }

      let flight = bootstrapFlightRef.current;
      if (!flight || flight.ctrl.signal.aborted) {
        const ctrl = new AbortController();
        const nextFlight: BootstrapFlight = {
          ctrl,
          waiters: 0,
          promise: Promise.resolve(),
        };
        nextFlight.promise = (async (): Promise<void> => {
          try {
            const payload = await hubClient.getBootstrap(ctrl.signal);
            if (ctrl.signal.aborted || !mountedRef.current) {
              throw createAbortError();
            }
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
                  abortResync();
                  const rCtrl = new AbortController();
                  resyncAbortRef.current = rCtrl;
                  try {
                    const fresh = await hubClient.getBootstrap(rCtrl.signal);
                    if (rCtrl.signal.aborted || !mountedRef.current) {
                      throw createAbortError();
                    }
                    store.applyBootstrap(fresh);
                    return { generation: fresh.generation, afterSeq: fresh.head_seq };
                  } finally {
                    if (resyncAbortRef.current === rCtrl) {
                      resyncAbortRef.current = null;
                    }
                  }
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

            if (ctrl.signal.aborted || !mountedRef.current) {
              throw createAbortError();
            }
            wsRef.current.start({
              generation: payload.generation,
              afterSeq: payload.head_seq,
            });
          } finally {
            if (bootstrapFlightRef.current === nextFlight) {
              bootstrapFlightRef.current = null;
            }
          }
        })();
        bootstrapFlightRef.current = nextFlight;
        flight = nextFlight;
      }

      const activeFlight = flight;
      activeFlight.waiters += 1;

      return new Promise<void>((resolve, reject) => {
        let settled = false;

        const finishWaiter = (): void => {
          if (settled) return;
          settled = true;
          outerSignal?.removeEventListener('abort', onOuterAbort);
          activeFlight.waiters = Math.max(0, activeFlight.waiters - 1);
        };

        const onOuterAbort = (): void => {
          if (settled) return;
          finishWaiter();
          // 仅当全部独立等待者都退出时才中止底层请求，避免影响其他并行调用方。
          if (activeFlight.waiters === 0 && bootstrapFlightRef.current === activeFlight) {
            bootstrapFlightRef.current = null;
            activeFlight.ctrl.abort();
          }
          reject(createAbortError());
        };

        if (outerSignal) {
          outerSignal.addEventListener('abort', onOuterAbort, { once: true });
        }

        activeFlight.promise.then(
          () => {
            if (settled) return;
            finishWaiter();
            resolve();
          },
          (err) => {
            if (settled) return;
            finishWaiter();
            reject(err);
          },
        );
      });
    },
    [abortResync, hubClient, redirectToLogin, store],
  );

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortBootstrap();
      abortResync();
      wsRef.current?.stop();
      store.dispose();
    };
  }, [abortBootstrap, abortResync, store]);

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
        navigateRef.current(sanitizeReturnTo(url));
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
  }, []);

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
        if (ctrl.signal.aborted || isAbortOrUnauthorized(err)) return;
        const message = err instanceof Error ? err.message : '无法连接至本地 Hub 服务';
        store.setConnState('offline', { error: message });
      });

    return () => {
      ctrl.abort();
      abortResync();
      wsRef.current?.stop();
    };
  }, [abortResync, authClient, bootstrapAndConnect, redirectToLogin, store]);

  const handleManualResync = React.useCallback(() => {
    if (wsRef.current) {
      void wsRef.current.manualResync().catch((err) => {
        if (isAbortOrUnauthorized(err)) return;
        store.setConnState('offline', {
          error: err instanceof Error ? err.message : '重新连接失败',
        });
      });
    } else {
      void bootstrapAndConnect().catch((err) => {
        if (isAbortOrUnauthorized(err)) return;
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
