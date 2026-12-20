/* Covey v2 Service Worker：仅缓存静态 App Shell 资源与处理 Web Push，严禁拦截或缓存 /api/* 与 /auth/*。 */

const CACHE_PREFIX = 'covey-v2-shell-';
const CACHE_NAME = `${CACHE_PREFIX}v2`;
const SHELL_URLS = ['/', '/manifest.webmanifest', '/favicon.svg', '/icon-192.png'];
const BYPASS_SEGMENTS = ['/api', '/auth', '/pair', '/_tunnel', '/_internal'];
const AUTH_NAVIGATE_SEGMENTS = ['/login', '/pair'];
const STATIC_EXT_RE = /\.(?:png|svg|ico|woff2?|webmanifest|js|mjs|css|json|map|txt|xml)$/i;
const CACHEABLE_UNHASHED_EXT_RE = /\.(?:png|svg|ico|woff2?|webmanifest)$/i;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/u;

function normalizePath(pathname) {
  if (typeof pathname !== 'string' || !pathname) return '/';
  let decoded = pathname;
  try {
    decoded = decodeURIComponent(pathname);
  } catch {
    decoded = pathname;
  }
  const collapsed = decoded.replace(/\\+/g, '/').replace(/\/{2,}/g, '/');
  return (collapsed.startsWith('/') ? collapsed : `/${collapsed}`).toLowerCase();
}

function matchesSegment(normPath, segments) {
  return segments.some((seg) => normPath === seg || normPath.startsWith(`${seg}/`));
}

function isBypassPath(pathname) {
  const norm = normalizePath(pathname);
  return matchesSegment(norm, BYPASS_SEGMENTS);
}

function isImmutableAssetPath(pathname) {
  return normalizePath(pathname).startsWith('/assets/');
}

function isUnhashedStaticPath(pathname) {
  const norm = normalizePath(pathname);
  if (norm === '/') return false;
  if (SHELL_URLS.includes(norm)) return true;
  return CACHEABLE_UNHASHED_EXT_RE.test(norm);
}

function isHtmlResponse(response) {
  const ct = (response.headers?.get('content-type') || '').toLowerCase();
  return ct.includes('text/html');
}

function isSafeNavigateCacheTarget(pathname, response) {
  if (!response.ok || response.type !== 'basic' || response.redirected) return false;
  if (!isHtmlResponse(response)) return false;
  const norm = normalizePath(pathname);
  if (matchesSegment(norm, AUTH_NAVIGATE_SEGMENTS)) return false;
  if (STATIC_EXT_RE.test(norm)) return false;
  return true;
}

function safeSameOriginUrl(raw) {
  if (typeof raw !== 'string') return '/';
  const trimmed = raw.trim();
  if (!trimmed || trimmed.includes('\\') || CONTROL_CHAR_RE.test(trimmed)) return '/';
  try {
    const parsed = new URL(trimmed, self.location.origin);
    if (parsed.protocol !== self.location.protocol || parsed.origin !== self.location.origin) {
      return '/';
    }
    if (
      !parsed.pathname.startsWith('/') ||
      parsed.pathname.startsWith('//') ||
      parsed.pathname.startsWith('/\\') ||
      parsed.pathname.includes('\\')
    ) {
      return '/';
    }
    const candidate = `${parsed.pathname}${parsed.search}${parsed.hash}`;
    const rechecked = new URL(candidate, self.location.origin);
    if (
      rechecked.protocol !== self.location.protocol ||
      rechecked.origin !== self.location.origin ||
      rechecked.pathname.startsWith('//')
    ) {
      return '/';
    }
    return `${rechecked.pathname}${rechecked.search}${rechecked.hash}`;
  } catch {
    return '/';
  }
}

function putInCache(key, response) {
  const copy = response.clone();
  return caches
    .open(CACHE_NAME)
    .then((cache) => cache.put(key, copy))
    .catch(() => undefined);
}

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) =>
      Promise.allSettled(
        SHELL_URLS.map(async (url) => {
          try {
            const res = await fetch(new Request(url, { cache: 'reload' }));
            if (!res.ok || res.type !== 'basic' || res.redirected) return;
            if (url === '/' && !isHtmlResponse(res)) return;
            if (url !== '/' && isHtmlResponse(res)) return;
            await cache.put(url, res);
          } catch {
            /* 离线预热失败静默跳过，由运行时网络优先补全 */
          }
        }),
      ),
    ),
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys
            .filter((key) => key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME)
            .map((key) => caches.delete(key)),
        ),
      )
      .then(() => self.clients.claim()),
  );
});

self.addEventListener('message', (event) => {
  const data = event.data;
  if (data && typeof data === 'object' && data.type === 'SKIP_WAITING') {
    const waitingPromise = Promise.resolve(self.skipWaiting());
    if (typeof event.waitUntil === 'function') {
      event.waitUntil(waitingPromise);
    }
  }
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;
  if (request.headers.has('range')) return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (isBypassPath(url.pathname)) return;

  // 页面导航：网络优先，仅当同源非重定向 HTML 主壳时更新 '/' 离线兜底缓存。
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (isSafeNavigateCacheTarget(url.pathname, response)) {
            const write = putInCache('/', response);
            if (typeof event.waitUntil === 'function') event.waitUntil(write);
          }
          return response;
        })
        .catch(async () => {
          const cached = await caches.match('/', { cacheName: CACHE_NAME });
          if (cached) return cached;
          return new Response(
            '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Covey · 离线</title></head><body style="margin:0;padding:32px;font-family:-apple-system,BlinkMacSystemFont,sans-serif;background:#F7F7F5;color:#18181B"><h1 style="font-size:18px;margin:0 0 8px">网络暂时断开</h1><p style="font-size:14px;color:#474B53;margin:0">请检查网络连接后刷新页面以恢复同步。</p></body></html>',
            { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } },
          );
        }),
    );
    return;
  }

  // 带内容哈希的构建产物：缓存优先，严禁将 SPA 回退的 text/html 写入静态槽位。
  if (isImmutableAssetPath(url.pathname)) {
    event.respondWith(
      caches.match(request, { cacheName: CACHE_NAME }).then((cached) => {
        if (cached) return cached;
        return fetch(request).then((response) => {
          if (response.ok && response.type === 'basic' && !response.redirected && !isHtmlResponse(response)) {
            const write = putInCache(request, response);
            if (typeof event.waitUntil === 'function') event.waitUntil(write);
          }
          return response;
        });
      }),
    );
    return;
  }

  // 无哈希清单与图标：网络优先，离线时回退当前版本缓存，确保更新及时生效。
  if (isUnhashedStaticPath(url.pathname)) {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response.ok && response.type === 'basic' && !response.redirected && !isHtmlResponse(response)) {
            const write = putInCache(request, response);
            if (typeof event.waitUntil === 'function') event.waitUntil(write);
          }
          return response;
        })
        .catch(async () => {
          const cached = await caches.match(request, { cacheName: CACHE_NAME });
          if (cached) return cached;
          return new Response('', { status: 503 });
        }),
    );
  }
});

self.addEventListener('push', (event) => {
  let payload = { title: 'Covey', body: '有新的进展等待处理', url: '/', tag: 'covey-notice' };
  if (event.data) {
    try {
      const parsed = event.data.json();
      if (parsed && typeof parsed === 'object') {
        payload = {
          title: typeof parsed.title === 'string' && parsed.title ? parsed.title : payload.title,
          body: typeof parsed.body === 'string' ? parsed.body : payload.body,
          url: safeSameOriginUrl(parsed.url),
          tag: typeof parsed.tag === 'string' && parsed.tag ? parsed.tag : payload.tag,
        };
      }
    } catch {
      const text = event.data.text();
      if (text) payload.body = text;
    }
  }

  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      icon: '/icon-192.png',
      badge: '/favicon.png',
      tag: payload.tag,
      data: { url: payload.url },
    }),
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const targetPath = safeSameOriginUrl(event.notification.data?.url);
  const absoluteHref = new URL(targetPath, self.location.origin).href;

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(async (windowClients) => {
      const sameOriginClients = [];
      for (const client of windowClients) {
        try {
          if (new URL(client.url).origin === self.location.origin && 'focus' in client) {
            sameOriginClients.push(client);
          }
        } catch {
          /* 忽略格式异常的客户端地址 */
        }
      }
      // 优先选择已聚焦或受控窗口
      sameOriginClients.sort((a, b) => Number(Boolean(b.focused)) - Number(Boolean(a.focused)));
      for (const client of sameOriginClients) {
        try {
          if (typeof client.postMessage === 'function') {
            client.postMessage({ type: 'COVEY_NAVIGATE', url: targetPath });
          }
          await client.focus();
          return;
        } catch {
          /* 聚焦失败则继续尝试下一窗口或新开窗口 */
        }
      }
      return self.clients.openWindow(absoluteHref);
    }),
  );
});
