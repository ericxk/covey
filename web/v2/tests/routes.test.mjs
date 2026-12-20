// 路由表、认证/推送纯逻辑与 v2 边界隔离单测。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  buildProjectPath,
  buildSettingsPath,
  buildTopicNumberPath,
  buildTopicPath,
  matchV2Route,
  parseTopicNumberParam,
  sanitizeReturnTo,
  V2_ROUTE_DEFS,
} from '../src/routeTable.ts';
import {
  base64UrlToBytes,
  bytesToBase64Url,
  createAuthClient,
  createHubClient,
  createPushClient,
  detectPushEnvironment,
  extractPairTokenFromSearch,
  registerServiceWorker,
} from '@v2/net';
import { topicColor, topicIndex } from '@v2/shared';
import { countText, odometerParts, segmentedPick, slideDirection } from '../src/ui/logic.ts';

const V2_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

function walkFiles(dir) {
  const result = [];
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry);
    const st = statSync(full);
    if (st.isDirectory()) {
      result.push(...walkFiles(full));
    } else {
      result.push(full);
    }
  }
  return result;
}

test('路由表完备且无重复路径，/topics/num/:num 优先匹配不被 /topics/:id 吞掉', () => {
  const ids = new Set(V2_ROUTE_DEFS.map((r) => r.id));
  const paths = new Set(V2_ROUTE_DEFS.map((r) => r.path));
  assert.equal(ids.size, V2_ROUTE_DEFS.length);
  assert.equal(paths.size, V2_ROUTE_DEFS.length);

  for (const required of [
    '/',
    '/butler',
    '/topics',
    '/topics/num/:num',
    '/topics/:id',
    '/projects/:id',
    '/browser',
    '/settings',
    '/settings/:section',
    '/login',
    '/pair',
  ]) {
    assert.ok(paths.has(required), `缺少核心路由 ${required}`);
  }

  const byNum = matchV2Route('/topics/num/1024');
  assert.equal(byNum?.def.id, 'topic_by_number');
  assert.equal(byNum?.params.num, '1024');

  const byId = matchV2Route(buildTopicPath('topic_abc'));
  assert.equal(byId?.def.id, 'topic');
  assert.equal(byId?.params.id, 'topic_abc');

  const proj = matchV2Route(buildProjectPath('proj_1'));
  assert.equal(proj?.def.id, 'project');
  assert.equal(proj?.params.id, 'proj_1');

  const settings = matchV2Route(buildSettingsPath('security'));
  assert.equal(settings?.def.id, 'settings_section');
  assert.equal(settings?.params.section, 'security');

  assert.equal(buildTopicNumberPath(42), '/topics/num/42');
  assert.equal(buildTopicNumberPath(Number.NaN), '/topics');
  assert.equal(matchV2Route('///topics///num///42')?.def.id, 'topic_by_number');
  assert.equal(matchV2Route('topics/abc')?.def.id, 'topic');
  assert.equal(parseTopicNumberParam('T1024'), 1024);
  assert.equal(parseTopicNumberParam('42'), 42);
  assert.equal(parseTopicNumberParam('0'), null);
  assert.equal(parseTopicNumberParam('abc'), null);

  assert.equal(sanitizeReturnTo('/topics/num/42?a=1#turn-9'), '/topics/num/42?a=1#turn-9');
  assert.equal(sanitizeReturnTo('//evil.com/phish'), '/');
  assert.equal(sanitizeReturnTo('/\\evil.com/phish'), '/');
  assert.equal(sanitizeReturnTo('https://evil.com/x'), '/');
  assert.equal(sanitizeReturnTo('/login?next=1'), '/');
  assert.equal(sanitizeReturnTo('/pair?token=secret'), '/');
  assert.equal(sanitizeReturnTo('/%6cogin?next=1'), '/');
  assert.equal(sanitizeReturnTo('/%70air?token=secret'), '/');
  assert.equal(sanitizeReturnTo('/%2f%2fevil.com/phish'), '/');
  assert.equal(sanitizeReturnTo('/%5cevil.com/phish'), '/');
});

test('无头原语纯逻辑与 12 色话题索引：相邻 T 号不重色，计数与分段选择正确', () => {
  assert.equal(topicIndex(null), -1);
  assert.equal(topicIndex(0), -1);
  assert.notEqual(topicIndex(1), topicIndex(2));
  assert.ok(topicColor(1)?.startsWith('#'));
  assert.equal(countText(120), '99+');
  assert.equal(countText(-3), '0');
  assert.equal(segmentedPick(['a', 'b'], 'a'), 'b');
  assert.equal(segmentedPick([], 'a'), null);
  assert.equal(slideDirection(1, 2), 'up');
  assert.equal(slideDirection(3, 1), 'down');
  assert.deepEqual(odometerParts('2/5'), [{ digit: 2 }, { text: '/' }, { digit: 5 }]);
});

test('authClient Base64URL 往返（含 padding/DataView/subarray）与审批码轮询控制', async (t) => {
  for (const sample of [
    new Uint8Array([42]),
    new Uint8Array([1, 255]),
    new Uint8Array([0, 1, 2, 250, 251, 252, 253, 254, 255]),
  ]) {
    const encoded = bytesToBase64Url(sample);
    assert.doesNotMatch(encoded, /[+/=]/u);
    assert.deepEqual(Array.from(base64UrlToBytes(`  ${encoded}== \n`)), Array.from(sample));
  }

  const backing = new Uint8Array([9, 8, 7, 6, 5]).buffer;
  const view = new DataView(backing, 1, 3);
  assert.deepEqual(Array.from(base64UrlToBytes(bytesToBase64Url(view))), [8, 7, 6]);

  assert.equal(extractPairTokenFromSearch('?token=abc-123&from=cli'), 'abc-123');
  assert.equal(extractPairTokenFromSearch('?token=%20%20'), null);
  assert.equal(extractPairTokenFromSearch(''), null);

  // waitForApproval 轮询 pending -> approved 与 AbortSignal 中止
  const origFetch = globalThis.fetch;
  let polls = 0;
  globalThis.fetch = async (url) => {
    if (String(url).includes('/approval/req-ok')) {
      polls += 1;
      return new Response(
        JSON.stringify({
          request_id: 'req-ok',
          status: polls >= 2 ? 'approved' : 'pending',
          device_id: polls >= 2 ? 'dev_1' : undefined,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    return new Response(JSON.stringify({ request_id: 'req-hang', status: 'pending' }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  t.after(() => {
    globalThis.fetch = origFetch;
  });

  const auth = createAuthClient(createHubClient());
  const approved = await auth.waitForApproval('req-ok', { intervalMs: 100 });
  assert.equal(approved.status, 'approved');
  assert.equal(polls, 2);

  const expired = await auth.waitForApproval('req-hang', {
    intervalMs: 100,
    expiresAt: Math.floor(Date.now() / 1000) - 5,
  });
  assert.equal(expired.status, 'expired');

  const ctrl = new AbortController();
  const waitPromise = auth.waitForApproval('req-hang', { intervalMs: 500, signal: ctrl.signal });
  setTimeout(() => ctrl.abort(), 30);
  await assert.rejects(() => waitPromise, (err) => err?.name === 'AbortError');

  // 空或纯空白 requestId 必须拒绝且不得发出任何请求
  let emptyFetchCalled = 0;
  globalThis.fetch = async () => {
    emptyFetchCalled += 1;
    return new Response(JSON.stringify({ code: 'forbidden', message: '无权限' }), {
      status: 403,
      headers: { 'Content-Type': 'application/json' },
    });
  };
  await assert.rejects(() => auth.pollApprovalStatus('   '), /无效的审批请求编号/);
  await assert.rejects(() => auth.waitForApproval(''), /无效的审批请求编号/);
  assert.equal(emptyFetchCalled, 0);

  // 403 不可恢复错误立即终止，不重试 5 次
  await assert.rejects(() => auth.waitForApproval('req-403', { intervalMs: 100 }));
  assert.equal(emptyFetchCalled, 1);
});

test('pushClient 安全上下文优先校验、VAPID 轮换重订阅、跨设备退订不误杀本机与 SW dispose/controllerchange', async (t) => {
  const insecureIos = detectPushEnvironment({
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15',
    maxTouchPoints: 5,
    standaloneMedia: false,
    navigatorStandalone: false,
    hasServiceWorker: false,
    hasPushManager: false,
    notificationPermission: null,
    isSecureContext: false,
  });
  assert.equal(insecureIos.state, 'unsupported');

  const iosSafari = detectPushEnvironment({
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15',
    maxTouchPoints: 5,
    standaloneMedia: false,
    navigatorStandalone: false,
    hasServiceWorker: true,
    hasPushManager: false,
    notificationPermission: null,
    isSecureContext: true,
  });
  assert.equal(iosSafari.state, 'ios_install_required');
  assert.equal(iosSafari.isIos, true);
  assert.equal(iosSafari.isStandalone, false);
  assert.equal(iosSafari.guideSteps.length, 3);

  const iosPwa = detectPushEnvironment({
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15',
    maxTouchPoints: 5,
    standaloneMedia: true,
    navigatorStandalone: true,
    hasServiceWorker: true,
    hasPushManager: true,
    notificationPermission: 'default',
    isSecureContext: true,
  });
  assert.equal(iosPwa.state, 'prompt');
  assert.equal(iosPwa.isStandalone, true);

  // 模拟浏览器 SW 与 PushManager，验证 VAPID 轮换重订阅、跨设备退订保护、ready 超时与 dispose
  const origNav = globalThis.navigator;
  const origWin = globalThis.window;
  const origNotif = globalThis.Notification;
  const origFetch = globalThis.fetch;

  const swListeners = new Map();
  let oldSubUnsubCalls = 0;
  let subscribeCalls = 0;
  const oldKey = new Uint8Array([1, 2, 3, 4]);
  const newKey = new Uint8Array([5, 6, 7, 8]);
  let currentSub = {
    endpoint: 'https://push.example.com/local-device',
    options: { applicationServerKey: oldKey.buffer },
    getKey: (k) => (k === 'p256dh' ? new Uint8Array([11, 12]).buffer : new Uint8Array([21, 22]).buffer),
    unsubscribe: async () => {
      oldSubUnsubCalls += 1;
      currentSub = null;
      return true;
    },
  };
  let waitingPosted = null;
  let readyPromise = null;
  let regRemoveCalls = 0;
  const fakeReg = {
    waiting: {
      postMessage(msg) {
        waitingPosted = msg;
      },
    },
    installing: null,
    pushManager: {
      async getSubscription() {
        return currentSub;
      },
      async subscribe({ applicationServerKey }) {
        subscribeCalls += 1;
        currentSub = {
          endpoint: 'https://push.example.com/local-device-new',
          options: { applicationServerKey: applicationServerKey.buffer },
          getKey: (k) => (k === 'p256dh' ? new Uint8Array([11, 12]).buffer : new Uint8Array([21, 22]).buffer),
          unsubscribe: async () => {
            oldSubUnsubCalls += 1;
            return true;
          },
        };
        return currentSub;
      },
    },
    addEventListener() {},
    removeEventListener() {
      regRemoveCalls += 1;
    },
  };
  readyPromise = Promise.resolve(fakeReg);

  const fakeSw = {
    controller: {},
    get ready() {
      return readyPromise;
    },
    async register() {
      return fakeReg;
    },
    async getRegistration() {
      return fakeReg;
    },
    addEventListener(type, fn) {
      const set = swListeners.get(type) ?? new Set();
      set.add(fn);
      swListeners.set(type, set);
    },
    removeEventListener(type, fn) {
      swListeners.get(type)?.delete(fn);
    },
    emit(type, evt) {
      for (const fn of Array.from(swListeners.get(type) ?? [])) fn(evt);
    },
  };

  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { userAgent: 'Mozilla/5.0 Chrome/130', maxTouchPoints: 0, serviceWorker: fakeSw },
  });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: {
      isSecureContext: true,
      PushManager: function PushManager() {},
      matchMedia: () => ({ matches: false }),
    },
  });
  Object.defineProperty(globalThis, 'Notification', {
    configurable: true,
    value: { permission: 'granted', requestPermission: async () => 'granted' },
  });
  globalThis.fetch = async (url, init) => {
    if (String(url).includes('/vapid-public-key')) {
      return new Response(JSON.stringify({ public_key: bytesToBase64Url(newKey) }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (init?.method === 'DELETE') {
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(
      JSON.stringify({ id: 'sub_new', endpoint: currentSub.endpoint, platform: 'web', created_at: 1 }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  };
  t.after(() => {
    Object.defineProperty(globalThis, 'navigator', { configurable: true, value: origNav });
    Object.defineProperty(globalThis, 'window', { configurable: true, value: origWin });
    Object.defineProperty(globalThis, 'Notification', { configurable: true, value: origNotif });
    globalThis.fetch = origFetch;
  });

  // 1) VAPID 公钥轮换必须先退订旧订阅再重建，且释放临时 SW 注册监听
  const push = createPushClient(createHubClient());
  const saved = await push.enableFromUserGesture({ label: '桌面' });
  assert.equal(oldSubUnsubCalls, 1);
  assert.equal(subscribeCalls, 1);
  assert.equal(saved.endpoint, 'https://push.example.com/local-device-new');
  assert.ok(regRemoveCalls >= 1, 'enableFromUserGesture 必须释放临时 registerServiceWorker 监听');

  // 2) 退订其他设备不得误杀本机浏览器订阅
  oldSubUnsubCalls = 0;
  await push.unsubscribe('sub_other_device', { endpoint: 'https://push.example.com/other' });
  assert.equal(oldSubUnsubCalls, 0);
  await push.unsubscribe('sub_local', { isCurrentDevice: true });
  assert.equal(oldSubUnsubCalls, 1);

  // 3) serviceWorker.ready 挂起超时报错而非死等
  readyPromise = new Promise(() => {});
  await assert.rejects(() => push.enableFromUserGesture({ readyTimeoutMs: 30 }), /超时/);

  // 4) registerServiceWorker 等待 controllerchange 后触发刷新，且 dispose 清理 message 监听
  let navHits = 0;
  let reloadHits = 0;
  const handle = await registerServiceWorker({
    onNavigate: () => {
      navHits += 1;
    },
    onControllerChange: () => {
      reloadHits += 1;
    },
  });
  fakeSw.emit('message', { data: { type: 'COVEY_NAVIGATE', url: '/topics/1' } });
  assert.equal(navHits, 1);

  handle.applyUpdate();
  assert.deepEqual(waitingPosted, { type: 'SKIP_WAITING' });
  assert.equal(reloadHits, 0);
  fakeSw.emit('controllerchange', {});
  assert.equal(reloadHits, 1);

  handle.dispose();
  fakeSw.emit('message', { data: { type: 'COVEY_NAVIGATE', url: '/topics/2' } });
  assert.equal(navHits, 1, 'dispose 后不得继续触发旧 message 回调');

  // waiting 为 null 时（另一标签已激活）applyUpdate 仍直接兜底刷新
  fakeReg.waiting = null;
  let fallbackReloadHits = 0;
  const handle2 = await registerServiceWorker({
    onControllerChange: () => {
      fallbackReloadHits += 1;
    },
  });
  handle2.applyUpdate();
  assert.equal(fallbackReloadHits, 1);
  handle2.dispose();
});

test('App.tsx 经 navigateRef 隔离非稳定 useNavigate，不将 navigate 放入根依赖链', () => {
  const appSource = readFileSync(join(V2_ROOT, 'src', 'App.tsx'), 'utf8');
  assert.match(appSource, /navigateRef\s*=\s*React\.useRef\(navigate\)/u);
  assert.doesNotMatch(appSource, /\[[^\]]*\bnavigate\b[^\]]*\]/u);
});

test('v2/src 零 @lark-apaas / @client / .cv 耦合', () => {
  const srcFiles = walkFiles(join(V2_ROOT, 'src'));
  for (const file of srcFiles) {
    const content = readFileSync(file, 'utf8');
    assert.doesNotMatch(content, /@lark-apaas/u, `${file} 不得依赖 @lark-apaas`);
    assert.doesNotMatch(content, /@client\//u, `${file} 不得依赖旧 @client/`);
    assert.doesNotMatch(content, /(?:^|[^\w-])\.cv(?:[^\w-]|$)/mu, `${file} 不得引用旧 .cv 类`);
  }
});
