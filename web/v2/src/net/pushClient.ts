/**
 * Service Worker 注册与 VAPID Web Push 客户端：
 * - 精准识别 iOS Safari 非 standalone 模式并输出安装到主屏幕的中文引导；
 * - 仅在用户点击手势回调中调用 Notification.requestPermission()，绝不静默弹窗；
 * - 支持 SW 新版本温和提示（SKIP_WAITING）与通知深链跳转监听。
 */
import { API_PREFIX, type PushSubscriptionRecord } from '@v2/shared';
import { base64UrlToBytes, bytesToBase64Url } from './authClient';
import type { HubClient } from './hubClient';

const PUSH_PREFIX = `${API_PREFIX}/push`;

export type PushEnvironmentState =
  | 'ios_install_required'
  | 'unsupported'
  | 'denied'
  | 'prompt'
  | 'granted';

export interface PushEnvironmentInfo {
  state: PushEnvironmentState;
  isIos: boolean;
  isStandalone: boolean;
  guideSteps: readonly string[];
}

export interface PushEnvSnapshot {
  userAgent: string;
  maxTouchPoints: number;
  standaloneMedia: boolean;
  navigatorStandalone: boolean;
  hasServiceWorker: boolean;
  hasPushManager: boolean;
  notificationPermission: NotificationPermission | null;
}

const IOS_INSTALL_GUIDE: readonly string[] = [
  '轻点浏览器底部的「分享」按钮',
  '向下滑动并选择「添加到主屏幕」',
  '从主屏幕打开 Covey 后，再点一次「开启推送」',
];

function readBrowserEnv(): PushEnvSnapshot {
  if (typeof window === 'undefined' || typeof navigator === 'undefined') {
    return {
      userAgent: '',
      maxTouchPoints: 0,
      standaloneMedia: false,
      navigatorStandalone: false,
      hasServiceWorker: false,
      hasPushManager: false,
      notificationPermission: null,
    };
  }
  const nav = navigator as Navigator & { standalone?: boolean };
  return {
    userAgent: nav.userAgent ?? '',
    maxTouchPoints: nav.maxTouchPoints ?? 0,
    standaloneMedia:
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(display-mode: standalone)').matches,
    navigatorStandalone: Boolean(nav.standalone),
    hasServiceWorker: 'serviceWorker' in navigator,
    hasPushManager: 'PushManager' in window,
    notificationPermission:
      typeof Notification !== 'undefined' ? Notification.permission : null,
  };
}

/** 探测当前设备是否具备 Web Push 条件；iOS Safari 非主屏幕模式返回 ios_install_required。 */
export function detectPushEnvironment(snapshot?: PushEnvSnapshot): PushEnvironmentInfo {
  const env = snapshot ?? readBrowserEnv();
  const isIos =
    /iPhone|iPad|iPod/iu.test(env.userAgent) ||
    (/Macintosh/iu.test(env.userAgent) && env.maxTouchPoints > 1);
  const isStandalone = env.standaloneMedia || env.navigatorStandalone;

  if (isIos && !isStandalone) {
    return {
      state: 'ios_install_required',
      isIos: true,
      isStandalone: false,
      guideSteps: IOS_INSTALL_GUIDE,
    };
  }

  if (!env.hasServiceWorker || !env.hasPushManager || env.notificationPermission === null) {
    return {
      state: 'unsupported',
      isIos,
      isStandalone,
      guideSteps: [],
    };
  }

  if (env.notificationPermission === 'denied') {
    return {
      state: 'denied',
      isIos,
      isStandalone,
      guideSteps: ['请在系统或浏览器的站点设置里重新允许通知权限'],
    };
  }

  return {
    state: env.notificationPermission === 'granted' ? 'granted' : 'prompt',
    isIos,
    isStandalone,
    guideSteps: [],
  };
}

export interface SwRegistrationHandle {
  registration: ServiceWorkerRegistration;
  applyUpdate: () => void;
}

export async function registerServiceWorker(opts?: {
  onUpdateReady?: (applyUpdate: () => void) => void;
  onNavigate?: (url: string) => void;
}): Promise<SwRegistrationHandle | null> {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) {
    return null;
  }

  if (opts?.onNavigate) {
    navigator.serviceWorker.addEventListener('message', (event: MessageEvent) => {
      const data = event.data as { type?: string; url?: string } | null;
      if (data && data.type === 'COVEY_NAVIGATE' && typeof data.url === 'string') {
        opts.onNavigate?.(data.url);
      }
    });
  }

  const registration = await navigator.serviceWorker.register('/sw.js', { scope: '/' });

  const applyUpdate = (): void => {
    registration.waiting?.postMessage({ type: 'SKIP_WAITING' });
  };

  if (registration.waiting) {
    opts?.onUpdateReady?.(applyUpdate);
  }

  registration.addEventListener('updatefound', () => {
    const installing = registration.installing;
    if (!installing) return;
    installing.addEventListener('statechange', () => {
      if (installing.state === 'installed' && navigator.serviceWorker.controller) {
        opts?.onUpdateReady?.(applyUpdate);
      }
    });
  });

  return { registration, applyUpdate };
}

export interface PushClient {
  getEnvironment(): PushEnvironmentInfo;
  enableFromUserGesture(opts?: { label?: string }): Promise<PushSubscriptionRecord>;
  unsubscribe(subscriptionId: string): Promise<{ ok: boolean }>;
  sendTest(): Promise<{ ok: boolean }>;
}

export function createPushClient(hub: HubClient): PushClient {
  return {
    getEnvironment(): PushEnvironmentInfo {
      return detectPushEnvironment();
    },

    /** 必须在用户点击手势回调内调用，以符合 iOS/Safari 与现代浏览器的权限触发约束。 */
    async enableFromUserGesture(opts?: { label?: string }): Promise<PushSubscriptionRecord> {
      const env = detectPushEnvironment();
      if (env.state === 'ios_install_required') {
        throw new Error('iOS Safari 需要先通过「分享 → 添加到主屏幕」安装后再开启推送通知');
      }
      if (env.state === 'unsupported') {
        throw new Error('当前浏览器不支持 Web Push 通知');
      }
      if (env.state === 'denied') {
        throw new Error('通知权限已被拒绝，请在浏览器设置里重新开启');
      }

      const permission =
        Notification.permission === 'granted'
          ? 'granted'
          : await Notification.requestPermission();
      if (permission !== 'granted') {
        throw new Error('未获得通知权限，推送未开启');
      }

      const handle = await registerServiceWorker();
      if (!handle) {
        throw new Error('无法注册 Service Worker');
      }
      const readyReg = await navigator.serviceWorker.ready;
      const { public_key: publicKey } = await hub.request<{ public_key: string }>(
        `${PUSH_PREFIX}/vapid-public-key`,
        { method: 'GET' },
      );

      let subscription = await readyReg.pushManager.getSubscription();
      if (!subscription) {
        subscription = await readyReg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: base64UrlToBytes(publicKey),
        });
      }

      const p256dh = subscription.getKey('p256dh');
      const auth = subscription.getKey('auth');
      if (!p256dh || !auth) {
        throw new Error('浏览器未返回推送加密密钥，请重试');
      }

      const platform = env.isIos ? 'ios_pwa' : 'web';
      return hub.request<PushSubscriptionRecord>(`${PUSH_PREFIX}/subscriptions`, {
        method: 'POST',
        body: {
          endpoint: subscription.endpoint,
          p256dh: bytesToBase64Url(p256dh),
          auth: bytesToBase64Url(auth),
          platform,
          label: opts?.label,
        },
      });
    },

    async unsubscribe(subscriptionId: string): Promise<{ ok: boolean }> {
      if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
        const reg = await navigator.serviceWorker.getRegistration('/');
        const existing = await reg?.pushManager.getSubscription();
        await existing?.unsubscribe();
      }
      return hub.request<{ ok: boolean }>(
        `${PUSH_PREFIX}/subscriptions/${encodeURIComponent(subscriptionId)}`,
        { method: 'DELETE' },
      );
    },

    sendTest(): Promise<{ ok: boolean }> {
      return hub.request<{ ok: boolean }>(`${PUSH_PREFIX}/test`, {
        method: 'POST',
        body: {},
      });
    },
  };
}
