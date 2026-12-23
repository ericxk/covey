/**
 * Covey v2 应用根组件：
 * 串联 GET /api/v1/auth/me -> GET /api/v1/bootstrap -> 单条 /api/v1/ws（仅订阅 bot:<id>）
 * -> 归一化 EntityStore -> 第一步三组路由；
 * 通过 navigateRef 稳定根回调，保证普通 SPA 切路由绝不断开 WS、不重拉 bootstrap、不重注 SW。
 */
import * as React from 'react';
import { ErrorBoundary, type FallbackProps } from 'react-error-boundary';
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom';
import type { AuthMeResponse } from '@v2/shared';
import {
  createAuthClient,
  createHubClient,
  extractBotIdFromSearch,
  extractPairTokenFromSearch,
  HubRequestError,
  HubWsClient,
  registerServiceWorker,
  type SwRegistrationHandle,
} from '@v2/net';
import { EntityStore, StoreProvider } from '@v2/store';
import {
  applyDensityToDocument,
  applyThemeToDocument,
  readStoredDensityMode,
  readStoredThemePreference,
  resolveEffectiveTheme,
} from '@v2/shell';
import { Button } from '@v2/ui';
import { sanitizeReturnTo } from './routeTable';
import { V2Routes } from './routes';

const WORKSPACE_BOT_STORAGE_KEY = 'covey.v2.workspace_bot_id';

function readStoredBotId(): string {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      return window.sessionStorage.getItem(WORKSPACE_BOT_STORAGE_KEY)?.trim() ?? '';
    }
  } catch {
    /* 隐私模式或受限环境跳过 */
  }
  return '';
}

function writeStoredBotId(botId: string | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return;
    const clean = botId?.trim() ?? '';
    if (clean) {
      window.sessionStorage.setItem(WORKSPACE_BOT_STORAGE_KEY, clean);
    } else {
      window.sessionStorage.removeItem(WORKSPACE_BOT_STORAGE_KEY);
    }
  } catch {
    /* ignore */
  }
}

function createInitialStore(): EntityStore {
  const pref = readStoredThemePreference();
  const resolved = resolveEffectiveTheme(pref);
  const density = readStoredDensityMode();
  applyThemeToDocument(pref, resolved, { persist: false });
  applyDensityToDocument(density, { persist: false });
  return new EntityStore(resolved, {
    initialThemePreference: pref,
    initialDensity: density,
  });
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
          页面渲染遇到问题，你在服务端的数据不受影响：{detail}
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

interface BotSubscriptionHandle {
  channel: string;
  unsub: () => void;
}

function RuntimeApp(): React.ReactElement {
  const navigate = useNavigate();
  const location = useLocation();

  const store = React.useMemo(() => createInitialStore(), []);
  const mountedRef = React.useRef(true);
  // react-router 在 <BrowserRouter> 下的 useNavigate() 随 pathname 变动，经 ref 隔离避免普通切页重拉 WS/SW。
  const navigateRef = React.useRef(navigate);
  navigateRef.current = navigate;

  const fullPathRef = React.useRef(`${location.pathname}${location.search}${location.hash}`);
  fullPathRef.current = `${location.pathname}${location.search}${location.hash}`;
  const pathnameRef = React.useRef(location.pathname);
  pathnameRef.current = location.pathname;
  const searchRef = React.useRef(location.search);
  searchRef.current = location.search;

  const wsRef = React.useRef<HubWsClient | null>(null);
  const botSubRef = React.useRef<BotSubscriptionHandle | null>(null);
  const bootstrapFlightRef = React.useRef<BootstrapFlight | null>(null);
  const resyncAbortRef = React.useRef<AbortController | null>(null);

  const [authMe, setAuthMe] = React.useState<AuthMeResponse | null>(null);
  const [swUpdateReady, setSwUpdateReady] = React.useState(false);
  const swApplyRef = React.useRef<(() => void) | null>(null);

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

  const clearBotSubscription = React.useCallback((): void => {
    botSubRef.current?.unsub();
    botSubRef.current = null;
  }, []);

  const ensureBotSubscription = React.useCallback((ws: HubWsClient, botId: string | undefined): void => {
    const cleanBotId = botId?.trim();
    if (!cleanBotId) return;
    const channel = `bot:${cleanBotId}`;
    if (botSubRef.current?.channel === channel) return;
    botSubRef.current?.unsub();
    botSubRef.current = {
      channel,
      unsub: ws.subscribe(channel),
    };
  }, []);

  const redirectToLogin = React.useCallback((): void => {
    abortBootstrap();
    abortResync();
    clearBotSubscription();
    wsRef.current?.stop();
    store.clearOps();
    setAuthMe(null);
    if (pathnameRef.current === '/login' || pathnameRef.current === '/pair') return;
    const safeReturnTo = sanitizeReturnTo(fullPathRef.current);
    const loginUrl =
      safeReturnTo !== '/' ? `/login?returnTo=${encodeURIComponent(safeReturnTo)}` : '/login';
    navigateRef.current(loginUrl, { replace: true });
  }, [abortBootstrap, abortResync, clearBotSubscription, store]);

  const initialBotIdRef = React.useRef<string>(
    extractBotIdFromSearch(searchRef.current) ?? readStoredBotId(),
  );
  const hubClient = React.useMemo(
    () =>
      createHubClient({
        botId: initialBotIdRef.current || undefined,
        onUnauthorized: () => {
          redirectToLogin();
        },
      }),
    [redirectToLogin],
  );
  const authClient = React.useMemo(() => createAuthClient(hubClient), [hubClient]);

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
            if (!hubClient.getBotId()) {
              const lockedOrUrlBotId =
                extractBotIdFromSearch(searchRef.current) ?? readStoredBotId();
              if (lockedOrUrlBotId) {
                initialBotIdRef.current = lockedOrUrlBotId;
                hubClient.setBotId(lockedOrUrlBotId);
              }
            }
            const payload = await hubClient.getBootstrap(ctrl.signal);
            if (ctrl.signal.aborted || !mountedRef.current) {
              throw createAbortError();
            }
            const workspaceBotId = hubClient.getBotId() || payload.bot_id?.trim() || '';
            if (workspaceBotId) {
              if (hubClient.getBotId() !== workspaceBotId) {
                hubClient.setBotId(workspaceBotId);
              }
              writeStoredBotId(workspaceBotId);
            }
            store.applyBootstrap(
              workspaceBotId && !payload.bot_id ? { ...payload, bot_id: workspaceBotId } : payload,
            );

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
                onBridge: (frame) => store.applyBridge(frame),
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
                    const lockedBotId =
                      hubClient.getBotId() || store.getCursorMeta().botId.trim();
                    if (lockedBotId && !hubClient.getBotId()) {
                      hubClient.setBotId(lockedBotId);
                    }
                    const prevGeneration = store.getCursorMeta().generation;
                    const fresh = await hubClient.getBootstrap(rCtrl.signal);
                    if (rCtrl.signal.aborted || !mountedRef.current) {
                      throw createAbortError();
                    }
                    const freshBotId = fresh.bot_id?.trim() || '';
                    if (lockedBotId && freshBotId && freshBotId !== lockedBotId) {
                      throw new Error(
                        fresh.generation === prevGeneration
                          ? `同代重取返回了不同机器人（当前固定为 ${lockedBotId}，收到 ${freshBotId}），已阻止静默切换`
                          : `当前工作区固定在机器人 ${lockedBotId}，重同步返回了 ${freshBotId}，已阻止静默切换`,
                      );
                    }
                    const effectiveBotId = lockedBotId || freshBotId;
                    if (effectiveBotId) {
                      if (!hubClient.getBotId()) {
                        hubClient.setBotId(effectiveBotId);
                      }
                      writeStoredBotId(effectiveBotId);
                    }
                    store.applyBootstrap(
                      effectiveBotId && !fresh.bot_id
                        ? { ...fresh, bot_id: effectiveBotId }
                        : fresh,
                    );
                    if (wsRef.current) {
                      ensureBotSubscription(wsRef.current, effectiveBotId);
                    }
                    return {
                      ...(effectiveBotId ? { botId: effectiveBotId } : {}),
                      generation: fresh.generation,
                      afterSeq: fresh.head_seq,
                    };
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
                    error: '连接已被新的会话接管，点击重新连接可恢复本页同步',
                  });
                },
              });
            }

            if (ctrl.signal.aborted || !mountedRef.current) {
              throw createAbortError();
            }
            // 第一步只订阅单一 bot:<bot_id> 频道，绝不按话题另建订阅。
            ensureBotSubscription(wsRef.current, workspaceBotId);
            wsRef.current.start({
              ...(workspaceBotId ? { botId: workspaceBotId } : {}),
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
    [abortResync, ensureBotSubscription, hubClient, redirectToLogin, store],
  );

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      abortBootstrap();
      abortResync();
      clearBotSubscription();
      wsRef.current?.stop();
      store.dispose();
    };
  }, [abortBootstrap, abortResync, clearBotSubscription, store]);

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
      .getMe(ctrl.signal)
      .then((me) => {
        if (ctrl.signal.aborted || !mountedRef.current) return undefined;
        if (me?.authenticated) {
          setAuthMe(me);
          if (
            pathnameRef.current === '/login' ||
            (pathnameRef.current === '/pair' && !extractPairTokenFromSearch(searchRef.current))
          ) {
            const target = sanitizeReturnTo(
              new URLSearchParams(searchRef.current).get('returnTo'),
            );
            navigateRef.current(target, { replace: true });
          }
          return bootstrapAndConnect(ctrl.signal);
        }
        if (pathnameRef.current !== '/login' && pathnameRef.current !== '/pair') {
          redirectToLogin();
        }
        return undefined;
      })
      .catch((err) => {
        if (ctrl.signal.aborted || isAbortOrUnauthorized(err)) return;
        const message = err instanceof Error ? err.message : '无法连接至本地直连服务';
        store.setConnState('offline', { error: message });
      });

    return () => {
      ctrl.abort();
      abortResync();
      clearBotSubscription();
      wsRef.current?.stop();
    };
  }, [abortResync, authClient, bootstrapAndConnect, clearBotSubscription, redirectToLogin, store]);

  const handleAuthenticated = React.useCallback(
    async (session?: { device_id?: string; label?: string }): Promise<void> => {
      if (session?.device_id) {
        setAuthMe({
          authenticated: true,
          device_id: session.device_id,
          label: session.label ?? '',
          expires_at: 0,
        });
      }
      try {
        const me = await authClient.getMe();
        if (mountedRef.current && me?.authenticated) {
          setAuthMe(me);
        }
      } catch {
        /* 刚完成配对时若 /auth/me 瞬时抖动，后续 bootstrap 仍校验 Cookie */
      }
      await bootstrapAndConnect();
    },
    [authClient, bootstrapAndConnect],
  );

  const handleLogout = React.useCallback(async (): Promise<void> => {
    try {
      await authClient.logout();
    } catch {
      /* 即使网络异常也先退出本地视图 */
    }
    abortBootstrap();
    abortResync();
    clearBotSubscription();
    wsRef.current?.stop();
    initialBotIdRef.current = '';
    hubClient.setBotId(null);
    writeStoredBotId(null);
    store.clearOps();
    setAuthMe(null);
    navigateRef.current('/login', { replace: true });
  }, [abortBootstrap, abortResync, authClient, clearBotSubscription, hubClient, store]);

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
        authMe={authMe}
        onAuthenticated={handleAuthenticated}
        onLogout={handleLogout}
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
