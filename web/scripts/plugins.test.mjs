// 插件中心（样张 A）与契约 v80 单测：契约常量与正则、服务端 plugin_op 校验与敏感擦除、前端纯逻辑。
// 跑：npm run test:plugins
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as API from '../shared/api.interface.ts';
import * as SP from '../server/modules/workbench/workbench.plugins.ts';
import * as P from '../client/src/cv/plugins.ts';
import * as N from '../client/src/cv/settingsNav.ts';
import * as S from '../client/src/cv/settingsSearch.ts';
import * as OT from '../client/src/cv/opTrack.ts';

test('数据契约 v80：版本号、plugin_op、PLUGIN_ID_RE、PLUGIN_KEY_RE 与 isSettingsKey', () => {
  assert.equal(API.CONTRACT_VERSION, 80);
  assert.ok(API.OUTBOX_KINDS.includes('plugin_op'));
  assert.equal(API.DEGRADED_HEADER, 'X-Covey-Degraded');

  assert.equal(API.PLUGIN_ID_RE.test('wechat-ilink'), true);
  assert.equal(API.PLUGIN_ID_RE.test('feishu_personal'), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'.repeat(32)), true);
  assert.equal(API.PLUGIN_ID_RE.test('a'.repeat(33)), false);
  assert.equal(API.PLUGIN_ID_RE.test('BadUpper'), false);
  assert.equal(API.PLUGIN_ID_RE.test('../etc'), false);

  assert.equal(API.isSettingsKey('plugin:index'), true);
  assert.equal(API.isSettingsKey('plugin:item:wechat-ilink'), true);
  assert.equal(API.isSettingsKey(`plugin:item:${'a'.repeat(32)}`), true);
  assert.ok(`plugin:item:${'a'.repeat(32)}`.length <= 64);
  assert.equal(API.isSettingsKey('plugin:item:BAD'), false);
  assert.equal(API.isSettingsKey('plugin:other'), false);
});

test('服务端 pluginOpShape：校验动作白名单、禁止带 topic_key/project_key、长度上限与敏感擦除', () => {
  // 禁止带 topic_key 或 project_key
  assert.ok('error' in SP.pluginOpShape({ action: 'catalog_fetch' }, 't1', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'catalog_fetch' }, '', 'p1'));
  assert.ok('error' in SP.pluginOpShape({ action: 'unknown_act' }, '', ''));

  // 只读拉取与重读分类
  assert.deepEqual(SP.pluginOpShape({ action: 'catalog_fetch', source: 'official', q: '微信' }, '', ''), {
    action: 'catalog_fetch',
    source: 'official',
    q: '微信',
  });
  assert.equal(SP.isPluginHeavyReadAction('catalog_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('logs_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('inbox_fetch'), true);
  assert.equal(SP.isPluginHeavyReadAction('secret_set'), false);
  assert.equal(SP.isPluginHeavyReadAction('auth_poll'), false);

  // logs_fetch 校验
  assert.deepEqual(SP.pluginOpShape({ action: 'logs_fetch', plugin_id: 'wechat-ilink', since_seq: 10, limit: 200, src: 'hub' }, '', ''), {
    action: 'logs_fetch',
    plugin_id: 'wechat-ilink',
    since_seq: 10,
    limit: 200,
    src: 'hub',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'logs_fetch', plugin_id: 'wechat-ilink', limit: 999 }, '', ''));

  // install 需要 preview_id 和 permissions_digest
  assert.ok('error' in SP.pluginOpShape({ action: 'install', plugin_id: 'wechat-ilink' }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape(
      { action: 'install', plugin_id: 'wechat-ilink', preview_id: 'pv-1234', permissions_digest: 'sha256:abcdef123456', accept_unofficial_risk: true },
      '',
      '',
    ),
    {
      action: 'install',
      plugin_id: 'wechat-ilink',
      preview_id: 'pv-1234',
      permissions_digest: 'sha256:abcdef123456',
      accept_unofficial_risk: true,
    },
  );

  // secret_set 校验与消费即擦
  assert.ok('error' in SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: '   ' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'x'.repeat(17000) }, '', ''));
  const secPayload = SP.pluginOpShape({ action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', value: 'secret-value-1234' }, '', '');
  assert.equal('error' in secPayload, false);
  const scrubbedSec = SP.scrubPluginPayload(secPayload);
  assert.deepEqual(scrubbedSec, { action: 'secret_set', plugin_id: 'wechat-ilink', name: 'bot_token', scrubbed: true });
  assert.equal('value' in scrubbedSec, false);

  // auth_submit PIN 码校验与消费即擦
  assert.ok('error' in SP.pluginOpShape({ action: 'auth_submit', plugin_id: 'wechat-ilink', session_id: 's1', pin: 'abc' }, '', ''));
  const pinPayload = SP.pluginOpShape({ action: 'auth_submit', plugin_id: 'wechat-ilink', session_id: 's1', track_id: 'default', pin: '482910' }, '', '');
  assert.equal('error' in pinPayload, false);
  const scrubbedPin = SP.scrubPluginPayload(pinPayload);
  assert.deepEqual(scrubbedPin, { action: 'auth_submit', plugin_id: 'wechat-ilink', track_id: 'default', scrubbed: true });
  assert.equal('pin' in scrubbedPin, false);

  // 敏感 _data 60 秒强擦判定
  const baseMs = 1_700_000_000_000;
  const ackAt = new Date(baseMs).toISOString();
  assert.equal(SP.isSensitivePluginDataExpired('auth_poll', ackAt, baseMs + 59_000), false);
  assert.equal(SP.isSensitivePluginDataExpired('auth_poll', ackAt, baseMs + 60_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('auth_start', ackAt, baseMs + 61_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('secret_set', ackAt, baseMs + 61_000), true);
  assert.equal(SP.isSensitivePluginDataExpired('catalog_fetch', ackAt, baseMs + 120_000), false);
});

test('前端插件纯逻辑：角标去重、排序、市场 5 态、验签锁死与旧 Bridge 兼容', () => {
  assert.equal(P.pluginsSupported(['settings', 'plugin_op']), true);
  assert.equal(P.pluginsSupported(['settings', 'upgrade']), false);
  assert.equal(P.pluginsSupported(undefined), false);

  const items = [
    { id: 'disabled-one', name: '已停用工具', summary: '', version: '1.0.0', source: 'official', capabilities: ['connector'], enabled: false, status: 'disabled', auth_state: 'none', attention: false, updated_at: 1 },
    { id: 'ok-wechat', name: '微信 1v1', summary: '', version: '1.2.0', source: 'official', capabilities: ['channel'], enabled: true, status: 'running', auth_state: 'signed_in', attention: false, updated_at: 2 },
    { id: 'broken-feishu', name: '飞书个人通道', summary: '', version: '1.0.0', source: 'private', capabilities: ['channel', 'connector'], enabled: true, status: 'error', auth_state: 'expired', attention: true, has_inbox: true, updated_at: 3 },
    { id: 'perm-wait', name: '需要权限升级', summary: '', version: '1.0.0', source: 'official', capabilities: ['connector'], enabled: true, status: 'running', auth_state: 'none', upgrade_state: 'needs_permission', attention: false, updated_at: 4 },
  ];
  // 同一插件同时满足 error + expired + attention 只计 1 次，加 perm-wait 共 2
  assert.equal(P.pluginsAttentionCount({ v: 80, attention_count: 99, global_auto_upgrade: true, items, markets: [], active_ops: [], rev: 'r1' }), 2);
  const sorted = P.sortInstalledPlugins(items);
  assert.deepEqual(sorted.map((x) => x.id), ['broken-feishu', 'perm-wait', 'ok-wechat', 'disabled-one']);

  // 市场 5 态
  assert.equal(P.marketCardState({ id: 'new-p', version: '1.0.0' }, undefined).state, 'install');
  assert.equal(P.marketCardState({ id: 'ok-wechat', version: '1.3.0' }, items[1]).state, 'upgrade');
  assert.equal(P.marketCardState({ id: 'ok-wechat', version: '1.2.0' }, items[1]).state, 'installed');
  assert.equal(P.marketCardState({ id: 'b', version: '1.0.0', managed_elsewhere: true }, undefined).state, 'elsewhere');
  assert.equal(P.marketCardState({ id: 'x', version: '1.0.0', incompatible_reason: '需要更高版本' }, undefined).state, 'problem');

  // 官方源验签失败必须锁死
  const badOfficial = P.marketSourceBanner({ id: 'official', name: '官方开源', kind: 'official', signature: 'invalid', quarantined: true, count: 3, synced_at: 1 });
  assert.equal(badOfficial?.tone, 'fail');
  assert.equal(badOfficial?.locked, true);
  // 官方源断网仅灰条提示，允许装带哈希缓存
  const offlineOfficial = P.marketSourceBanner({ id: 'official', name: '官方开源', kind: 'official', signature: 'verified', quarantined: false, count: 3, synced_at: 1, error: '连接超时' });
  assert.equal(offlineOfficial?.tone, 'neutral');
  assert.equal(offlineOfficial?.locked, false);
});

test('二维码单路径 SVG、脱敏 *** 切分、表单校验与 SetConfigClearing 联动', () => {
  const qr = P.qrPathFromRows(['110', '010', '101'], 2);
  assert.equal(qr.viewBox, 7);
  assert.equal(qr.d, 'M2 2h2v1h-2zM3 3h1v1h-1zM2 4h1v1h-1zM4 4h1v1h-1z');

  assert.deepEqual(P.splitRedactedText('token=*** and cookie=**** ok'), [
    { text: 'token=', redacted: false },
    { text: '***', redacted: true },
    { text: ' and cookie=', redacted: false },
    { text: '****', redacted: true },
    { text: ' ok', redacted: false },
  ]);

  assert.equal(P.safeHttpsUrl('https://example.com/docs'), 'https://example.com/docs');
  assert.equal(P.safeHttpsUrl('javascript:alert(1)'), null);
  assert.equal(P.safeHttpsUrl('http://example.com'), null);

  const schema = {
    properties: {
      endpoint: { type: 'string', title: '上游地址', format: 'uri', clears_secrets: ['api_key'] },
      chunk_limit: { type: 'integer', title: '分片上限', minimum: 1000, maximum: 4000 },
    },
    required: ['endpoint'],
  };
  const saved = { endpoint: 'https://api.example.com', chunk_limit: 3500 };
  const draft = { endpoint: 'https://new.example.com', chunk_limit: 5000 };
  assert.equal(P.isConfigDirty(saved, draft), true);
  assert.equal(P.isConfigDirty(saved, { ...saved }), false);
  const errs = P.validateConfigSchema(schema, draft);
  assert.ok(errs.chunk_limit);
  assert.equal(errs.endpoint, undefined);

  const cleared = P.clearedSecretsForChanges(
    [{ name: 'api_key', title: 'API 密钥', set: true, bound_url_field: 'endpoint' }],
    saved,
    draft,
    schema,
  );
  assert.deepEqual(cleared.map((s) => s.name), ['api_key']);
});

test('设置左栏分组、搜索命中与 opTrack 计划：插件位于「环境与记忆」第 3 项，只读 plugin_op 不触发刷新', () => {
  const tabs = N.composeSettingsTabs({
    baseTabs: [{ key: 'config', label: '模型' }, { key: 'workspace', label: '工作空间' }, { key: 'memory', label: '记忆' }],
    pluginsTab: P.PLUGINS_TAB,
    upgradeTab: { key: 'upgrade', label: '更新' },
  });
  const groups = N.groupSettingsTabs(tabs);
  const work = groups.find((g) => g.key === 'work');
  assert.deepEqual(work?.tabs.map((t) => t.key), ['workspace', 'memory', 'plugins']);

  const searchData = { tabs: [], feishu: '' };
  const idx = {
    v: 80,
    attention_count: 1,
    global_auto_upgrade: true,
    items: [
      { id: 'wechat-ilink', name: '微信官方 1v1 机器人', summary: '微信私聊渠道', version: '1.2.0', source: 'official', capabilities: ['channel'], enabled: true, status: 'needs_setup', auth_state: 'signed_out', attention: true, updated_at: 1 },
    ],
    markets: [],
    active_ops: [],
    rev: 'r1',
  };
  const found = S.filterGroups(S.searchGroups(searchData, tabs, idx), '微信');
  assert.equal(found.length, 1);
  assert.equal(found[0].tab, 'plugins');
  assert.equal(found[0].items[0].to, '/settings/plugins/wechat-ilink');

  // opTrack：只读动作不拉取，写动作拉插件索引与详情
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'catalog_fetch' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'logs_fetch', plugin_id: 'wechat-ilink' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'inbox_fetch' } }), { all: [], follow: [] });
  assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: 'toggle', plugin_id: 'wechat-ilink', enabled: true } }), {
    all: [{ t: 'plugins' }, { t: 'plugin_detail', id: 'wechat-ilink' }],
    follow: [{ t: 'plugins' }],
  });
  assert.deepEqual(OT.patchedPulls([{ type: 'settings', key: 'plugin:index' }, { type: 'settings', key: 'plugin:item:wechat-ilink' }]), [
    { t: 'plugins' },
    { t: 'plugin_detail', id: 'wechat-ilink' },
  ]);
});

test('版本格式化、预留能力/分类与市场筛选契约', () => {
  assert.equal(P.formatPluginVersion('1.2.3'), 'v1.2.3');
  assert.equal(P.formatPluginVersion('0.9.0-beta.1'), 'v0.9.0-beta.1');
  assert.equal(P.formatPluginVersion('bundled'), '随系统版本');
  assert.equal(P.formatPluginVersion('dev'), 'dev');
  assert.equal(P.formatPluginVersion(''), '');

  assert.equal(P.PLUGIN_CAP_LABEL.acp_agent, 'Agent 后端');
  assert.equal(P.PLUGIN_CAP_LABEL.quota_source, '额度数据源');
  assert.equal(P.PLUGIN_CATEGORY_LABEL.tool, '工具与技能');
  assert.equal(P.PLUGIN_CATEGORY_LABEL.agent, 'Agent 后端');

  const catalogItems = [
    {
      id: 'demo-tool',
      name: '声明式技能包',
      summary: '本地工具',
      version: '1.0.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Demo',
      category: 'tool',
      capabilities: ['declarative'],
    },
    {
      id: 'demo-agent',
      name: '外部引擎',
      summary: 'ACP 桥接与额度',
      version: '0.2.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Demo',
      category: 'agent',
      capabilities: ['acp_agent', 'quota_source'],
    },
    {
      id: 'demo-chat',
      name: '消息渠道',
      summary: '收发消息',
      version: '1.1.0',
      source: 'official',
      market_id: 'official',
      market_name: '官方开源',
      publisher: 'Covey',
      category: 'channel',
      capabilities: ['channel'],
    },
  ];
  assert.deepEqual(P.filterMarketItems(catalogItems, { cat: 'tool' }).map((x) => x.id), ['demo-tool']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { cat: 'agent' }).map((x) => x.id), ['demo-agent']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '额度数据源' }).map((x) => x.id), ['demo-agent']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '工具与技能' }).map((x) => x.id), ['demo-tool']);
});
