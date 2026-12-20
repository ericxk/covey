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
  V2_ROUTE_DEFS,
} from '../src/routeTable.ts';
import {
  base64UrlToBytes,
  bytesToBase64Url,
  detectPushEnvironment,
  extractPairTokenFromSearch,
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
  assert.equal(parseTopicNumberParam('T1024'), 1024);
  assert.equal(parseTopicNumberParam('42'), 42);
  assert.equal(parseTopicNumberParam('0'), null);
  assert.equal(parseTopicNumberParam('abc'), null);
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

test('authClient Base64URL 往返与一次性配对码查询串解析', () => {
  const sample = new Uint8Array([0, 1, 2, 250, 251, 252, 253, 254, 255]);
  const encoded = bytesToBase64Url(sample);
  assert.doesNotMatch(encoded, /[+/=]/u);
  assert.deepEqual(Array.from(base64UrlToBytes(encoded)), Array.from(sample));

  assert.equal(extractPairTokenFromSearch('?token=abc-123&from=cli'), 'abc-123');
  assert.equal(extractPairTokenFromSearch('?token=%20%20'), null);
  assert.equal(extractPairTokenFromSearch(''), null);
});

test('pushClient 精准识别 iOS Safari 非 standalone 并给出安装引导', () => {
  const iosSafari = detectPushEnvironment({
    userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15',
    maxTouchPoints: 5,
    standaloneMedia: false,
    navigatorStandalone: false,
    hasServiceWorker: true,
    hasPushManager: false,
    notificationPermission: null,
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
  });
  assert.equal(iosPwa.state, 'prompt');
  assert.equal(iosPwa.isStandalone, true);
});

test('sw.js 严禁缓存 /api/* 与 /auth/*，且 v2/src 零 @lark-apaas / @client / .cv 耦合', () => {
  const swSource = readFileSync(join(V2_ROOT, 'public', 'sw.js'), 'utf8');
  assert.match(swSource, /\/api\//u);
  assert.match(swSource, /\/auth\//u);
  assert.match(swSource, /addEventListener\('push'/u);
  assert.match(swSource, /addEventListener\('notificationclick'/u);

  const srcFiles = walkFiles(join(V2_ROOT, 'src'));
  for (const file of srcFiles) {
    const content = readFileSync(file, 'utf8');
    assert.doesNotMatch(content, /@lark-apaas/u, `${file} 不得依赖 @lark-apaas`);
    assert.doesNotMatch(content, /@client\//u, `${file} 不得依赖旧 @client/`);
    assert.doesNotMatch(content, /(?:^|[^\w-])\.cv(?:[^\w-]|$)/mu, `${file} 不得引用旧 .cv 类`);
  }
});
