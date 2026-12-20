/**
 * Covey v2 应用根组件：
 * 串联认证能力探测 -> /api/v1/bootstrap -> 单条 /api/v1/ws 游标增量流 -> 归一化 EntityStore -> 路由表。
 */
import * as React from 'react';
import { BrowserRouter, useLocation, useNavigate } from 'react-router-dom';
import type { AuthCapabilities } from '@v2/shared';
import {
  createAuthClient,
  createHubClient,
  createPushClient,
  HubWsClient,
  registerServiceWorker,
} from '@v2/net';
import { EntityStore, StoreProvider, type ThemeMode } from '@v2/store';
import { V2Routes } from './routes';

function readInitialTheme(): ThemeMode {
  if (typeof document !== 'undefined' && document.documentElement.dataset.theme === 'dark') {
    return 'dark';
  }
  return 'light';
}

function RuntimeApp(): React.ReactElement {
  const navigate = useNavigate();
  const location = useLocation();

  const store = React.useMemo(() => new EntityStore(readInitialTheme()), []);
  const pathnameRef = React.useRef(location.pathname);
  pathnameRef.current = location.pathname;

  const hubClient = React.useMemo(
    () =>
      createHubClient({
        onUnauthorized: () => {
          if (pathnameRef.current !== '/login' && pathnameRef.current !== '/pair') {
            navigate('/login', { replace: true });
          }
        },
      }),
    [navigate],
  );
  const authClient = React.useMemo(() => createAuthClient(hubClient), [hubClient]);
  const pushClient = React.useMemo(() => createPushClient(hubClient), [hubClient]);

  const [authCaps, setAuthCaps] = React.useState<AuthCapabilities | null>(null);
  const [swUpdateReady, setSwUpdateReady] = React.useState(false);
  const swApplyRef = React.useRef<(() => void) | null>(null);
  const wsRef = React.useRef<HubWsClient | null>(null);

  const bootstrapAndConnect = React.useCallback(async (): Promise<void> => {
    const payload = await hubClient.getBootstrap();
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
          navigate('/login', { replace: true });
        },
      });
    }

    wsRef.current.start({
      generation: payload.generation,
      afterSeq: payload.head_seq,
    });
  }, [hubClient, navigate, store]);

  React.useEffect(() => {
    if (typeof window === 'undefined' || !import.meta.env.PROD) return undefined;
    void registerServiceWorker({
      onUpdateReady: (applyUpdate) => {
        swApplyRef.current = applyUpdate;
        setSwUpdateReady(true);
      },
      onNavigate: (url) => {
        navigate(url);
      },
    }).catch(() => {
      /* 非 HTTPS 或受限环境跳过 SW 注册 */
    });
    return undefined;
  }, [navigate]);

  React.useEffect(() => {
    const ctrl = new AbortController();
    const isAuthRoute = location.pathname === '/login' || location.pathname === '/pair';

    authClient
      .getCapabilities(ctrl.signal)
      .then((caps) => {
        if (ctrl.signal.aborted) return;
        setAuthCaps(caps);
        if (caps.authenticated) {
          return bootstrapAndConnect();
        }
        if (!isAuthRoute) {
          navigate('/login', { replace: true });
        }
        return undefined;
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        store.setConnState('offline');
      });

    return () => {
      ctrl.abort();
      wsRef.current?.stop();
    };
  }, [authClient, bootstrapAndConnect, navigate, store]);

  const handleManualResync = React.useCallback(() => {
    if (wsRef.current) {
      void wsRef.current.manualResync();
    } else {
      void bootstrapAndConnect();
    }
  }, [bootstrapAndConnect]);

  const handleApplySwUpdate = React.useCallback(() => {
    swApplyRef.current?.();
    window.location.reload();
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
    <BrowserRouter>
      <RuntimeApp />
    </BrowserRouter>
  );
}
