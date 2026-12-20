// Service Worker Node VM 行为测试：验证同源跳转防逃逸、段边界放行、防缓存投毒、桶隔离与 SKIP_WAITING。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const V2_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');
const SW_SOURCE = readFileSync(join(V2_ROOT, 'public', 'sw.js'), 'utf8');

function createSwHarness({ fetchImpl, clientsList = [], initialCaches = {} } = {}) {
  const listeners = new Map();
  const openedWindows = [];
  const shownNotifications = [];
  let skipWaitingCalls = 0;

  const buckets = new Map();
  for (const [name, entries] of Object.entries(initialCaches)) {
    buckets.set(name, new Map(Object.entries(entries)));
  }

  function getBucket(name) {
    let map = buckets.get(name);
    if (!map) {
      map = new Map();
      buckets.set(name, map);
    }
    return map;
  }

  const cachesMock = {
    async open(name) {
      const map = getBucket(name);
      return {
        async put(req, res) {
          const key = typeof req === 'string' ? req : req.url;
          map.set(key, res);
        },
        async add(req) {
          const key = typeof req === 'string' ? req : req.url;
          const res = await fetchMock(req);
          map.set(key, res);
        },
      };
    },
    async keys() {
      return Array.from(buckets.keys());
    },
    async delete(name) {
      return buckets.delete(name);
    },
    async match(req, opts = {}) {
      const key = typeof req === 'string' ? req : req.url;
      if (opts && opts.cacheName) {
        return buckets.get(opts.cacheName)?.get(key);
      }
      for (const map of buckets.values()) {
        if (map.has(key)) return map.get(key);
      }
      return undefined;
    },
  };

  const fetchMock = async (req) => {
    if (!fetchImpl) throw new Error('unexpected network fetch');
    return fetchImpl(req);
  };

  const selfMock = {
    location: new URL('https://covey.example.com/sw.js'),
    addEventListener(type, fn) {
      listeners.set(type, fn);
    },
    skipWaiting() {
      skipWaitingCalls += 1;
      return Promise.resolve();
    },
    registration: {
      async showNotification(title, options) {
        shownNotifications.push({ title, options });
      },
    },
    clients: {
      async claim() {},
      async matchAll() {
        return clientsList;
      },
      async openWindow(url) {
        openedWindows.push(url);
        return { url };
      },
    },
  };

  const sandbox = {
    self: selfMock,
    caches: cachesMock,
    fetch: fetchMock,
    URL,
    Request,
    Response,
    Headers,
    Promise,
    console,
  };
  vm.runInNewContext(SW_SOURCE, sandbox, { filename: 'sw.js' });

  async function dispatchFetch(url, { method = 'GET', mode = 'cors', headers = {} } = {}) {
    const fn = listeners.get('fetch');
    assert.ok(fn, 'sw.js 必须注册 fetch 监听');
    const req = {
      url,
      method,
      mode,
      headers: new Headers(headers),
    };
    let responsePromise = null;
    const waitPromises = [];
    fn({
      request: req,
      respondWith(p) {
        responsePromise = Promise.resolve(p);
      },
      waitUntil(p) {
        waitPromises.push(Promise.resolve(p));
      },
    });
    if (!responsePromise) {
      return { intercepted: false, response: null, waitUntilCount: waitPromises.length };
    }
    const response = await responsePromise;
    await Promise.all(waitPromises);
    return { intercepted: true, response, waitUntilCount: waitPromises.length };
  }

  async function dispatchPush(payload) {
    const fn = listeners.get('push');
    assert.ok(fn);
    const waits = [];
    fn({
      data: {
        json: () => payload,
        text: () => JSON.stringify(payload),
      },
      waitUntil(p) {
        waits.push(Promise.resolve(p));
      },
    });
    await Promise.all(waits);
  }

  async function dispatchNotificationClick(dataUrl) {
    const fn = listeners.get('notificationclick');
    assert.ok(fn);
    const waits = [];
    fn({
      notification: {
        close() {},
        data: { url: dataUrl },
      },
      waitUntil(p) {
        waits.push(Promise.resolve(p));
      },
    });
    await Promise.all(waits);
  }

  async function dispatchMessage(data) {
    const fn = listeners.get('message');
    assert.ok(fn);
    const waits = [];
    fn({
      data,
      waitUntil(p) {
        waits.push(Promise.resolve(p));
      },
    });
    await Promise.all(waits);
    return waits.length;
  }

  return {
    buckets,
    openedWindows,
    shownNotifications,
    getSkipWaitingCalls: () => skipWaitingCalls,
    dispatchFetch,
    dispatchPush,
    dispatchNotificationClick,
    dispatchMessage,
  };
}

function makeResponse(body, { status = 200, contentType = 'text/html; charset=utf-8', type = 'basic', redirected = false } = {}) {
  const res = new Response(body, {
    status,
    headers: { 'Content-Type': contentType },
  });
  Object.defineProperty(res, 'type', { value: type });
  Object.defineProperty(res, 'redirected', { value: redirected });
  return res;
}

test('sw.js 同源跳转防协议相对双斜杠与反斜杠逃逸，openWindow 始终传绝对同源 URL', async () => {
  const harness = createSwHarness();
  const hostileUrls = [
    'https://covey.example.com//evil.com/phish',
    'https://covey.example.com//covey.example.com//evil.com/phish',
    '//evil.com/phish',
    '/\\evil.com/phish',
    'https://covey.example.com/\\evil.com/phish',
    'https://evil.com/phish',
    'javascript:alert(1)',
  ];

  for (const raw of hostileUrls) {
    await harness.dispatchPush({ title: '测试', body: '内容', url: raw });
    const latest = harness.shownNotifications.at(-1);
    assert.equal(latest.options.data.url, '/', `push 必须拦截恶意 URL: ${raw}`);

    await harness.dispatchNotificationClick(raw);
    const opened = harness.openedWindows.at(-1);
    assert.equal(opened, 'https://covey.example.com/', `openWindow 不得逃逸同源: ${raw}`);
    assert.equal(new URL(opened).origin, 'https://covey.example.com');
  }

  await harness.dispatchNotificationClick('/topics/t_12?tab=turns#latest');
  assert.equal(
    harness.openedWindows.at(-1),
    'https://covey.example.com/topics/t_12?tab=turns#latest',
  );
});

test('sw.js notificationclick 优先聚焦受控同源窗口并在 focus/url 异常时兜底 openWindow', async () => {
  const posted = [];
  const brokenClient = {
    url: 'not-a-valid-url',
    focused: true,
    focus: async () => {},
  };
  const failingClient = {
    url: 'https://covey.example.com/topics/1',
    focused: true,
    postMessage: (m) => posted.push(m),
    focus: async () => {
      throw new Error('focus blocked');
    },
  };
  const healthyClient = {
    url: 'https://covey.example.com/',
    focused: false,
    postMessage: (m) => posted.push({ ok: true, ...m }),
    focus: async () => {},
  };

  const harness = createSwHarness({ clientsList: [brokenClient, failingClient, healthyClient] });
  await harness.dispatchNotificationClick('/topics/t_8');
  assert.equal(harness.openedWindows.length, 0);
  assert.ok(posted.some((m) => m.ok && m.type === 'COVEY_NAVIGATE' && m.url === '/topics/t_8'));
});

test('sw.js 按路径规范化与段边界放行敏感前缀，且不误伤 /pair-extra', async () => {
  const harness = createSwHarness({
    fetchImpl: async () => makeResponse('<html>ok</html>'),
  });

  const mustBypass = [
    'https://covey.example.com/api',
    'https://covey.example.com/api/v1/bootstrap',
    'https://covey.example.com//api/v1/bootstrap',
    'https://covey.example.com/%61pi/v1/bootstrap',
    'https://covey.example.com/API/v1/bootstrap',
    'https://covey.example.com/auth',
    'https://covey.example.com/auth/login',
    'https://covey.example.com/pair',
    'https://covey.example.com/pair/abc',
    'https://covey.example.com/_tunnel',
    'https://covey.example.com/_tunnel/stream',
    'https://covey.example.com/_internal',
    'https://covey.example.com/_internal/health',
  ];

  for (const url of mustBypass) {
    const res = await harness.dispatchFetch(url, { mode: 'navigate' });
    assert.equal(res.intercepted, false, `敏感路径必须直通放行: ${url}`);
  }

  const normalPairExtra = await harness.dispatchFetch('https://covey.example.com/pair-extra', {
    mode: 'navigate',
  });
  assert.equal(normalPairExtra.intercepted, true, '/pair-extra 不应被 /pair 前缀误放行');
});

test('sw.js 严禁重定向/非 HTML/登录页污染根缓存，严禁 /assets 缓存 text/html，且限定 CACHE_NAME 读取', async () => {
  let nextResp = null;
  let shouldThrow = false;
  const staleHtml = makeResponse('<html>STALE_OLD_BUCKET</html>');
  const harness = createSwHarness({
    initialCaches: {
      'covey-v2-shell-legacy': { '/': staleHtml },
    },
    fetchImpl: async () => {
      if (shouldThrow) throw new Error('offline');
      return nextResp;
    },
  });

  // 1) 重定向、JSON、登录页均不得写入 '/' 缓存
  nextResp = makeResponse('<html>sso</html>', { redirected: true });
  await harness.dispatchFetch('https://covey.example.com/topics/1', { mode: 'navigate' });

  nextResp = makeResponse('{"ok":true}', { contentType: 'application/json' });
  await harness.dispatchFetch('https://covey.example.com/topics/1', { mode: 'navigate' });

  nextResp = makeResponse('<html>login</html>');
  await harness.dispatchFetch('https://covey.example.com/login', { mode: 'navigate' });

  assert.equal(harness.buckets.get('covey-v2-shell-v2')?.has('/'), undefined);

  // 2) 断网时不得跨桶命中旧缓存 covey-v2-shell-legacy
  shouldThrow = true;
  const offlineRes = await harness.dispatchFetch('https://covey.example.com/', { mode: 'navigate' });
  assert.equal(offlineRes.response.status, 503);
  const offlineBody = await offlineRes.response.text();
  assert.doesNotMatch(offlineBody, /STALE_OLD_BUCKET/);

  // 3) 正常 HTML 导航通过 waitUntil 写入当前桶，随后断网可命中
  shouldThrow = false;
  nextResp = makeResponse('<html>FRESH_APP_SHELL</html>');
  const okNav = await harness.dispatchFetch('https://covey.example.com/topics/1', { mode: 'navigate' });
  assert.ok(okNav.waitUntilCount >= 1);

  shouldThrow = true;
  const cachedNav = await harness.dispatchFetch('https://covey.example.com/topics/2', { mode: 'navigate' });
  assert.equal(cachedNav.response.status, 200);
  assert.match(await cachedNav.response.text(), /FRESH_APP_SHELL/);

  // 4) /assets/* 遇到 SPA fallback 的 200 text/html 严禁缓存；正常 JS 才缓存
  shouldThrow = false;
  nextResp = makeResponse('<html>fallback</html>', { contentType: 'text/html' });
  await harness.dispatchFetch('https://covey.example.com/assets/chunk-bad.js');
  assert.equal(
    harness.buckets.get('covey-v2-shell-v2')?.has('https://covey.example.com/assets/chunk-bad.js'),
    false,
  );

  nextResp = makeResponse('console.log(1)', { contentType: 'application/javascript' });
  const jsRes = await harness.dispatchFetch('https://covey.example.com/assets/chunk-ok.js');
  assert.ok(jsRes.waitUntilCount >= 1);
  assert.equal(
    harness.buckets.get('covey-v2-shell-v2')?.has('https://covey.example.com/assets/chunk-ok.js'),
    true,
  );
});

test('sw.js 处理 SKIP_WAITING 消息时通过 waitUntil 保活直到 skipWaiting 完成', async () => {
  const harness = createSwHarness();
  const waitCount = await harness.dispatchMessage({ type: 'SKIP_WAITING' });
  assert.equal(harness.getSkipWaitingCalls(), 1);
  assert.equal(waitCount, 1);
});
