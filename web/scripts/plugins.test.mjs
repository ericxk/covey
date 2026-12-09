// 插件中心（样张 A）与契约 v80 单测：契约常量与正则、服务端 plugin_op 校验与敏感擦除、前端纯逻辑。
// 跑：npm run test:plugins
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import zlib from 'node:zlib';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as API from '../shared/api.interface.ts';
import * as SP from '../server/modules/workbench/workbench.plugins.ts';
import * as P from '../client/src/cv/plugins.ts';
import * as N from '../client/src/cv/settingsNav.ts';
import * as S from '../client/src/cv/settingsSearch.ts';
import * as OT from '../client/src/cv/opTrack.ts';
import * as PA from '../client/src/cv/pluginAuth.ts';

test('数据契约 v81：版本号、plugin_op、工作台模板与 24 图标白名单、PLUGIN_ID_RE 与 isSettingsKey', () => {
  assert.ok(API.CONTRACT_VERSION >= 81);
  assert.equal(API.PLUGIN_WORKBENCH_TEMPLATES.length, 5);
  assert.equal(API.PLUGIN_WORKBENCH_ICONS.length, 24);
  assert.equal(new Set(API.PLUGIN_WORKBENCH_ICONS).size, 24);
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
  // 二维码 PNG：签名、尺寸、每块 CRC 都对，解压后像素和点阵一致（1 黑 0 白，四周白边）
  const png = P.qrPngBytes(['110', '010', '101'], 3, 2);
  assert.deepEqual([...png.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const chunks = [];
  for (let at = 8; at < png.length;) {
    const len = new DataView(png.buffer, png.byteOffset + at).getUint32(0);
    const type = String.fromCharCode(...png.subarray(at + 4, at + 8));
    const crc = new DataView(png.buffer, png.byteOffset + at + 8 + len).getUint32(0);
    assert.equal(crc, zlib.crc32(png.subarray(at + 4, at + 8 + len)), `${type} 块 CRC`);
    chunks.push({ type, data: png.subarray(at + 8, at + 8 + len) });
    at += 12 + len;
  }
  assert.deepEqual(chunks.map((c) => c.type), ['IHDR', 'IDAT', 'IEND']);
  const ihdr = new DataView(chunks[0].data.buffer, chunks[0].data.byteOffset);
  assert.equal(ihdr.getUint32(0), 21);
  assert.equal(ihdr.getUint32(4), 21);
  assert.deepEqual([...chunks[0].data.subarray(8)], [1, 0, 0, 0, 0]);
  const raw = zlib.inflateSync(chunks[1].data);
  const stride = Math.ceil(21 / 8) + 1;
  assert.equal(raw.length, stride * 21);
  const black = (x, y) => ((raw[y * stride + 1 + (x >> 3)] >> (7 - (x & 7))) & 1) === 0;
  assert.equal(black(0, 0), false);
  assert.equal(black(6, 6), true); // 第 0 行第 0 格
  assert.equal(black(9, 6), true); // 第 0 行第 1 格
  assert.equal(black(12, 6), false); // 第 0 行第 2 格
  assert.equal(black(6, 9), false); // 第 1 行第 0 格
  assert.equal(black(20, 20), false);
  assert.match(P.qrPngDataUrl(['1']), /^data:image\/png;base64,iVBORw0KGgo/u);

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

  assert.equal(P.PLUGIN_CAP_LABEL.declarative, '对话工具');
  assert.equal(P.PLUGIN_CAP_LABEL.core_hook, '系统扩展');
  assert.equal(P.PLUGIN_CAP_LABEL.environment_adapter, '环境守护');
  assert.equal(P.PLUGIN_CAP_LABEL.acp_agent, '模型后端');
  assert.equal(P.PLUGIN_CAP_LABEL.quota_source, '额度查看');
  assert.equal(P.PLUGIN_CATEGORY_LABEL.tool, '工具与技能');
  assert.equal(P.PLUGIN_CATEGORY_LABEL.agent, '模型与 Agent');

  const catalogItems = [
    {
      id: 'demo-tool',
      name: '外呼小助手',
      summary: '本地工具',
      version: '1.0.0',
      source: 'private',
      market_id: 'team',
      market_name: '私有源',
      publisher: 'Covey Internal',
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
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '额度查看' }).map((x) => x.id), ['demo-agent']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '工具与技能' }).map((x) => x.id), ['demo-tool']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: '公司内部' }).map((x) => x.id), ['demo-tool']);
  assert.deepEqual(P.filterMarketItems(catalogItems, { q: 'Covey 官方' }).map((x) => x.id), ['demo-chat']);
});

test('工作台 v81 协议：10 个新 plugin_op 校验、重读降级/去重分类、opTrack 免回推', () => {
  // 重读保护与 2 秒读去重分类
  for (const act of ['im_chats', 'im_contacts_search', 'im_chats_search', 'im_messages', 'im_members', 'workbench_view']) {
    assert.equal(SP.isPluginHeavyReadAction(act), true, `${act} 应受 MemoryGuard 重读保护`);
    assert.equal(SP.isPluginReadDedupeAction(act), true, `${act} 应支持 2 秒读去重`);
  }
  assert.equal(SP.isPluginReadDedupeAction('im_open_dm'), true);
  assert.equal(SP.isPluginReadDedupeAction('im_send'), false);
  assert.equal(SP.isPluginHeavyReadAction('im_send'), false);

  // 10 个新动作形状校验
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', limit: 30, filter: 'group' }, '', ''), {
    action: 'im_chats',
    plugin_id: 'demo-im',
    limit: 30,
    filter: 'group',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_chats', plugin_id: 'demo-im', filter: 'invalid' }, '', ''));
  assert.deepEqual(SP.pluginOpShape({ action: 'im_contacts_search', plugin_id: 'demo-im', query: '林屿', include_bots: true, limit: 10 }, '', ''), {
    action: 'im_contacts_search',
    plugin_id: 'demo-im',
    query: '林屿',
    include_bots: true,
    limit: 10,
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_contacts_search', plugin_id: 'demo-im', query: '  ' }, '', ''));
  assert.deepEqual(SP.pluginOpShape({ action: 'im_chats_search', plugin_id: 'demo-im', query: '研发' }, '', ''), {
    action: 'im_chats_search',
    plugin_id: 'demo-im',
    query: '研发',
  });
  assert.deepEqual(SP.pluginOpShape({ action: 'im_open_dm', plugin_id: 'demo-im', contact_id: 'u_1' }, '', ''), {
    action: 'im_open_dm',
    plugin_id: 'demo-im',
    contact_id: 'u_1',
  });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im' }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape({ action: 'im_messages', plugin_id: 'demo-im', target: { kind: 'contact', contact_id: 'u_1' }, limit: 20 }, '', ''),
    { action: 'im_messages', plugin_id: 'demo-im', target: { kind: 'contact', contact_id: 'u_1' }, limit: 20 },
  );
  assert.deepEqual(SP.pluginOpShape({ action: 'im_members', plugin_id: 'demo-im', chat_id: 'c_1', limit: 50 }, '', ''), {
    action: 'im_members',
    plugin_id: 'demo-im',
    chat_id: 'c_1',
    limit: 50,
  });

  // im_send / im_reply 严格校验 client_msg_id (<=50) 与文本/体积上限
  assert.ok('error' in SP.pluginOpShape({ action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'x'.repeat(51), chat_id: 'c_1', text: 'hi' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_send', plugin_id: 'demo-im', client_msg_id: 'cvm_1', chat_id: 'c_1', text: 'a'.repeat(13000) }, '', ''));
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'im_send',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_abcdef123456',
      chat_id: 'c_1',
      text: '你好 @林屿',
      mentions: [{ id: 'u_1', name: '林屿' }],
    }, '', ''),
    {
      action: 'im_send',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_abcdef123456',
      chat_id: 'c_1',
      text: '你好 @林屿',
      mentions: [{ id: 'u_1', name: '林屿' }],
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'im_reply',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_r1',
      chat_id: 'c_1',
      reply_to_msg_id: 'm_1',
      in_thread: true,
      text: '收到',
    }, '', ''),
    {
      action: 'im_reply',
      plugin_id: 'demo-im',
      client_msg_id: 'cvm_r1',
      chat_id: 'c_1',
      reply_to_msg_id: 'm_1',
      in_thread: true,
      text: '收到',
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'workbench_view',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      route: '/home',
      params: { range: '24h', error: 'none' },
      state: { cursor: 'c1' },
    }, '', ''),
    {
      action: 'workbench_view',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      route: '/home',
      params: { range: '24h', error: 'none' },
      state: { cursor: 'c1' },
    },
  );
  assert.deepEqual(
    SP.pluginOpShape({
      action: 'workbench_action',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      action_id: 'refresh',
      client_action_id: 'act_1',
      payload: { force: true, error: 'ignore' },
      state: { page: 1 },
    }, '', ''),
    {
      action: 'workbench_action',
      plugin_id: 'demo-im',
      entry_id: 'monitor',
      action_id: 'refresh',
      client_action_id: 'act_1',
      payload: { force: true, error: 'ignore' },
      state: { page: 1 },
    },
  );

  // opTrack：10 个工作台运行态动作均不触发二次全量插件索引刷新
  for (const act of ['im_chats', 'im_contacts_search', 'im_chats_search', 'im_open_dm', 'im_messages', 'im_members', 'workbench_view', 'im_send', 'im_reply', 'workbench_action']) {
    assert.deepEqual(OT.pullPlan({ kind: 'plugin_op', payload: { action: act, plugin_id: 'demo-im' } }), { all: [], follow: [] });
  }

  assert.equal(P.PLUGIN_CAP_LABEL.environment_adapter, '环境守护');
});

test('插件中心筛选栏区分、双段已安装、副标题优先展示简介与商店去黑话逻辑', () => {
  // 1) 筛选栏来源选项与分段/紧凑下拉切换（桌面 <=3 来源用分段，>3 来源切紧凑下拉，手机始终紧凑下拉）
  const oneMkt = [{ id: 'official', name: 'Covey 官方目录', kind: 'official', signature: 'verified', quarantined: false, count: 1, synced_at: 100 }];
  assert.deepEqual(P.buildMarketSourceOptions(oneMkt), []);

  const twoMkts = [
    ...oneMkt,
    { id: 'company', name: '公司私有目录', kind: 'private', signature: 'unsigned', quarantined: false, count: 5, synced_at: 100 },
  ];
  assert.deepEqual(P.buildMarketSourceOptions(twoMkts).map((o) => [o.value, o.label]), [
    ['all', '全部'],
    ['official', '官方开源'],
    ['private', '公司私有'],
  ]);
  assert.equal(P.shouldUseSourceSelect(twoMkts, true), false);
  assert.equal(P.shouldUseSourceSelect(twoMkts, false), true);
  assert.equal(P.resolveMarketSourceValue('company', twoMkts, P.buildMarketSourceOptions(twoMkts)), 'private');

  const threeMkts = [
    ...twoMkts,
    { id: 'team-a', name: '团队目录', kind: 'private', signature: 'unsigned', quarantined: false, count: 2, synced_at: 100 },
  ];
  assert.equal(P.shouldUseSourceSelect(threeMkts, true), false);
  assert.equal(P.resolveMarketSourceValue('official', threeMkts, P.buildMarketSourceOptions(threeMkts)), 'official');

  const fourMkts = [
    ...threeMkts,
    { id: 'team-b', name: '实验目录', kind: 'private', signature: 'unsigned', quarantined: false, count: 1, synced_at: 100 },
  ];
  assert.equal(P.shouldUseSourceSelect(fourMkts, true), true);
  assert.equal(P.shouldUseSourceSelect(fourMkts, false), true);

  // 2) 「已安装」拆成「已安装插件」与「系统内置扩展」，副标题永不被 status_note 吞掉，内置扩展去三连标最多 1 个有效标
  const mixedItems = [
    {
      id: 'ext_env',
      name: '开发机开机自启与保活',
      summary: '容器重启后自动拉起 Covey 并后台保活。',
      version: 'bundled',
      source: 'builtin',
      capabilities: ['core_hook', 'environment_adapter'],
      enabled: true,
      status: 'running',
      status_note: '运行环境适配（随当前运行环境托管）',
      auth_state: 'none',
      attention: false,
      updated_at: 1,
    },
    {
      id: 'ext_legacy',
      name: '旧版过渡模块',
      summary: '旧版兼容扩展，迁完新版后可停用。',
      version: 'bundled',
      source: 'builtin',
      capabilities: ['core_hook'],
      enabled: true,
      status: 'running',
      status_note: '随系统版本加载',
      auth_state: 'none',
      attention: false,
      updated_at: 2,
    },
    {
      id: 'ext_plain',
      name: '外部服务监控',
      summary: '按配置定时检查外部服务是否在线。',
      version: 'bundled',
      source: 'builtin',
      capabilities: ['core_hook'],
      enabled: false,
      status: 'disabled',
      status_note: '已停用（切换后需平滑重启生效）',
      auth_state: 'none',
      attention: false,
      updated_at: 3,
    },
    {
      id: 'ext_personal',
      name: '个人专属中继网关',
      summary: '仅按需开启的个人专属网关适配。',
      version: 'bundled',
      source: 'builtin',
      capabilities: ['core_hook'],
      enabled: true,
      status: 'running',
      status_note: '随系统版本加载',
      auth_state: 'none',
      attention: false,
      updated_at: 4,
    },
    {
      id: 'demo-chat',
      name: '微信 1v1 机器人',
      summary: '在个人微信里直接和 Covey 聊天。',
      version: '1.1.0',
      source: 'official',
      capabilities: ['channel', 'connector'],
      enabled: true,
      status: 'running',
      status_note: '在线',
      auth_state: 'signed_in',
      auth_account: '演示账号',
      attention: false,
      updated_at: 5,
    },
  ];
  const split = P.splitInstalledPlugins(mixedItems);
  assert.deepEqual(split.installed.map((x) => x.id), ['demo-chat']);
  assert.equal(split.builtin.length, 4);
  assert.equal(P.pluginRowSummary(mixedItems[1]), '旧版兼容扩展，迁完新版后可停用。');
  assert.equal(P.pluginRowStateHint(mixedItems[1]), null, '样板句「随系统版本加载」不重复显示');
  assert.equal(P.pluginRowStateHint(mixedItems[2]), null, '默认停用样板句不制造假重启提示');
  assert.equal(
    P.pluginRowStateHint({
      status: 'running',
      status_note: '纯声明式技能包（零常驻进程）',
      auth_account: '',
      summary: '在对话里调用外呼工具。',
    }),
    null,
    '声明式技能包后端样板黑话不展示在行底',
  );
  assert.equal(
    P.pluginRowStateHint({
      status: 'stopped',
      status_note: '要用时自动启动',
      auth_account: '',
      summary: '按需启动的工具。',
    }),
    null,
    '按需就绪默认副文案不重复在行底露出',
  );
  assert.deepEqual(P.pluginRowStateHint(mixedItems[4]), { text: '已登录：演示账号', tone: 'stop' });

  assert.deepEqual(P.builtinRowBadge(mixedItems[0]), { label: '不可停用', tone: 'neutral' });
  assert.deepEqual(P.builtinRowBadge(mixedItems[1]), { label: '过渡旧版', tone: 'wait' });
  assert.equal(P.builtinRowBadge(mixedItems[2]), null, '普通内置扩展零冗余标签');
  assert.deepEqual(P.builtinRowBadge(mixedItems[3]), { label: '个人专属', tone: 'neutral' });
  assert.equal(P.pluginsHomeSummary({ v: 81, attention_count: 0, global_auto_upgrade: true, items: mixedItems.slice(0, 4), markets: [], active_ops: [], rev: 'r1' }), '内置 4 个扩展');
  assert.equal(P.pluginsHomeSummary({ v: 81, attention_count: 0, global_auto_upgrade: true, items: mixedItems, markets: [], active_ops: [], rev: 'r2' }), '已装 1 个');

  // 3) 商店卡片能力标签最多 2 个、connector 无 inbox 不乱贴收件箱、发布方中文映射、顶栏无虚假已验签
  assert.deepEqual(P.pickPluginCardCaps({ capabilities: ['channel', 'connector'] }, 2), ['消息渠道']);
  assert.deepEqual(P.pickPluginCardCaps({ capabilities: ['channel', 'connector', 'workbench', 'declarative'], has_inbox: true }, 2), ['消息渠道', '工作台应用']);
  assert.deepEqual(P.pickPluginCardCaps({ capabilities: ['connector'], has_inbox: true }, 2), ['收件箱']);
  assert.deepEqual(P.pickPluginCardCaps({ capabilities: ['connector'] }, 2), ['连接器']);
  assert.deepEqual(P.pickPluginCardCaps({ capabilities: ['core_hook', 'acp_agent', 'quota_source'] }, 2), ['模型后端', '额度查看']);

  assert.equal(P.formatPluginPublisher('Covey Internal', 'private'), '公司内部');
  assert.equal(P.formatPluginPublisher('Covey', 'official'), 'Covey 官方');
  assert.equal(P.formatPluginPublisher('', 'private'), '公司内部');
  assert.equal(P.formatPluginPublisher('第三方团队', 'private'), '第三方团队');

  assert.deepEqual(P.marketSourceTrustInfo(twoMkts[0]), { label: '哈希校验', icon: 'shield' });
  assert.deepEqual(P.marketSourceTrustInfo(twoMkts[1]), { label: '随版内置', icon: 'store' });
  assert.deepEqual(
    P.marketSourceTrustInfo({ ...twoMkts[0], signature: 'invalid', quarantined: true }),
    { label: '校验未通过', icon: 'lock' },
  );

  // 4) 空缓存自动同步与准确空态提示
  assert.equal(
    P.shouldAutoSyncEmptyMarket({
      supported: true,
      offline: false,
      view: 'market',
      catalogLoaded: true,
      catalogItemCount: 0,
      hasFilter: false,
      alreadyAttempted: false,
      busy: false,
    }),
    true,
  );
  assert.equal(
    P.shouldAutoSyncEmptyMarket({
      supported: true,
      offline: false,
      view: 'market',
      catalogLoaded: true,
      catalogItemCount: 0,
      hasFilter: true,
      alreadyAttempted: false,
      busy: false,
    }),
    false,
    '带筛选条件查无结果时不误触发 market_sync',
  );
  assert.equal(
    P.shouldAutoSyncEmptyMarket({
      supported: true,
      offline: false,
      view: 'market',
      catalogLoaded: true,
      catalogItemCount: 0,
      hasFilter: false,
      alreadyAttempted: true,
      busy: false,
    }),
    false,
    '同一会话只自动同步一次防止死循环',
  );
  assert.equal(P.marketEmptyState({ totalCount: 0, hasFilter: false, syncing: true, offline: false }).kind, 'syncing');
  assert.equal(P.marketEmptyState({ totalCount: 0, hasFilter: false, syncing: false, offline: false }).kind, 'unsynced');
  assert.equal(P.marketEmptyState({ totalCount: 4, hasFilter: true, syncing: false, offline: false }).kind, 'no_match');
});

test('插件设置子页路由校验、顶层代答渐进切换查找与 4 级模型绑定纯逻辑', () => {
  assert.equal(P.isValidPageId('proxy-config'), true);
  assert.equal(P.isValidPageId('../bad'), false);
  assert.equal(P.isValidPageId(''), false);

  // 1) 优先读后端 proxy_redirect；其次读已启用插件的 replaces: proxy
  const fromSettings = P.findProxyPluginPage(
    { tabs: [], feishu: '', proxy_redirect: { plugin_id: 'demo-conn', page_id: 'proxy-page', title: '代答管理' } },
    null,
  );
  assert.deepEqual(fromSettings, { pluginId: 'demo-conn', pageId: 'proxy-page', title: '代答管理' });

  const fromPlugins = P.findProxyPluginPage(
    { tabs: [], feishu: '' },
    {
      v: 81,
      attention_count: 0,
      global_auto_upgrade: true,
      markets: [],
      active_ops: [],
      rev: 'r1',
      items: [
        {
          id: 'disabled-conn',
          name: '已停用',
          summary: '',
          version: '1.0.0',
          source: 'official',
          capabilities: ['connector'],
          enabled: false,
          status: 'disabled',
          auth_state: 'none',
          attention: false,
          updated_at: 1,
          settings_pages: [{ id: 'proxy-off', title: '停用代答', icon: 'wrench', replaces: 'proxy' }],
        },
        {
          id: 'active-conn',
          name: '已启用',
          summary: '',
          version: '1.0.0',
          source: 'official',
          capabilities: ['connector'],
          enabled: true,
          status: 'running',
          auth_state: 'signed_in',
          attention: false,
          updated_at: 2,
          settings_pages: [{ id: 'proxy-on', title: '插件代答设置', icon: 'wrench', replaces: 'proxy' }],
        },
      ],
    },
  );
  assert.deepEqual(fromPlugins, { pluginId: 'active-conn', pageId: 'proxy-on', title: '插件代答设置' });
  assert.equal(P.findProxyPluginPage({ tabs: [], feishu: '' }, null), null);

  // 2) 4 级模型绑定归一化与摘要展示
  assert.deepEqual(P.normalizeModelBinding('codex:gpt-5'), { harness: 'codex', model: 'gpt-5' });
  assert.deepEqual(
    P.normalizeModelBinding({ harness: 'claude', provider: 'official', model: 'opus', effort: 'high' }),
    { harness: 'claude', provider: 'official', model: 'opus', effort: 'high' },
  );
  const catalog = [
    {
      harness: 'claude',
      label: 'Claude Code',
      providers: [
        {
          id: 'official',
          label: '官方',
          models: [
            { id: 'opus', label: 'Claude Opus', default_effort: 'high', efforts: [{ value: 'high', label: 'high' }] },
          ],
        },
      ],
    },
  ];
  assert.equal(
    P.formatModelBindingLabel({ harness: 'claude', provider: 'official', model: 'opus', effort: 'high' }, catalog),
    'Claude Code · Claude Opus · high',
  );
  assert.equal(P.formatModelBindingLabel({}, catalog), '跟随默认模型');

  // 3) validateConfigSchema 支持顶层 object model_binding 判空与校验
  const schema = {
    type: 'object',
    required: ['default_model'],
    properties: {
      default_model: { type: 'object', title: '默认模型', format: 'model_binding' },
    },
  };
  assert.ok(P.validateConfigSchema(schema, { default_model: {} }).default_model);
  assert.deepEqual(P.validateConfigSchema(schema, { default_model: { harness: 'claude', model: 'opus' } }), {});
});

test('类别图标：市场按 category、已装按能力推，运行环境适配与内置扩展优先，配色不撞状态色', () => {
  const inst = (capabilities, extra = {}) => ({ source: 'private', version: '1.0.0', capabilities, ...extra });
  // 已装列表和详情页没有 category：按能力推，顺序同市场构建的缺省推断（渠道 > 模型 > 连接器 > 工具）
  assert.equal(P.pluginKindOf(inst(['connector', 'channel', 'workbench', 'declarative'])), 'channel');
  assert.equal(P.pluginKindOf(inst(['acp_agent', 'quota_source'])), 'agent');
  assert.equal(P.pluginKindOf(inst(['connector'])), 'connector');
  assert.equal(P.pluginKindOf(inst(['declarative'])), 'tool');
  assert.equal(P.pluginKindOf(inst(['quota_source'])), 'tool');
  // 市场卡片用索引里写的 category，哪怕能力推出来不一样
  assert.equal(P.pluginKindOf(inst(['declarative'], { category: 'connector' })), 'connector');
  assert.equal(P.pluginKindOf(inst(['channel'], { category: 'tool' })), 'tool');
  // 运行环境适配、系统内置扩展先于 category
  assert.equal(P.pluginKindOf({ source: 'builtin', version: 'bundled', capabilities: ['core_hook', 'environment_adapter'] }), 'environment');
  assert.equal(P.pluginKindOf({ source: 'builtin', version: 'bundled', capabilities: ['core_hook'] }), 'extension');
  assert.equal(P.pluginKindOf(inst(['channel'], { version: 'bundled' })), 'extension');
  assert.equal(P.pluginKindOf(inst(['core_hook'], { category: 'tool' })), 'extension');

  // 六类各有名字；五类有底色且互不相同，系统扩展不上色；底色不用状态的橙、绿
  const kinds = ['channel', 'connector', 'tool', 'agent', 'environment', 'extension'];
  assert.deepEqual(Object.keys(P.PLUGIN_KIND_LABEL).sort(), [...kinds].sort());
  assert.equal(P.PLUGIN_KIND_HUE.extension, null);
  const hues = kinds.filter((k) => k !== 'extension').map((k) => P.PLUGIN_KIND_HUE[k]);
  assert.equal(new Set(hues).size, 5);
  for (const h of hues) assert.match(h, /^#[0-9A-F]{6}$/);
  for (const bad of ['#C2410C', '#4D7C0F', '#15803D']) assert.ok(!hues.includes(bad), `${bad} 容易和状态色混`);
});


// ---------- 登录弹窗会话、单行账号、行内配置与长枚举（插件登录协议） ----------

const flush = async () => {
  for (let i = 0; i < 6; i += 1) await Promise.resolve();
};

/** 记下发出的每条 plugin_op，按动作给预设回执；没给的动作回一个永不返回的 Promise（模拟卡住） */
function fakeSend(script) {
  const sent = [];
  const send = (payload, _ms, aborted) => {
    sent.push({ ...payload, aborted });
    const fn = script[payload.action];
    if (!fn) return new Promise(() => {});
    return Promise.resolve(fn(payload, sent));
  };
  return { sent, send };
}

const qrChallenge = (sid, extra = {}) => ({ session_id: sid, kind: 'qr', status: 'pending', interval_ms: 2000, qr: { size: 1, rows: ['1'] }, ...extra });

test('登录会话：父页面重渲染 3 次（换 3 次回调）只发 1 次 auth_start，旧结果不写进新一轮', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { sent, send } = fakeSend({ auth_start: () => ({ phase: 'done', data: qrChallenge('s1') }) });
  const views = [];
  const s = new PA.PluginAuthSession('demo', [{}], send, { onChange: (v) => views.push(v), onDone: () => {} });
  s.start();
  for (let i = 0; i < 3; i += 1) s.setListener({ onChange: (v) => views.push(v), onDone: () => {} });
  await flush();
  assert.equal(sent.filter((x) => x.action === 'auth_start').length, 1);
  assert.equal(s.current.phase, 'active');
  assert.equal(s.current.challenge.session_id, 's1');

  // 重新开始后，上一轮还在路上的结果按序号丢掉
  let release;
  const slow = new Promise((r) => { release = r; });
  let starts = 0;
  const s2 = new PA.PluginAuthSession('demo', [{}], (p) => {
    if (p.action !== 'auth_start') return new Promise(() => {});
    starts += 1;
    return starts === 1 ? slow : new Promise(() => {});
  }, { onChange: () => {}, onDone: () => {} });
  s2.start();
  s2.start();
  release({ phase: 'done', data: qrChallenge('old') });
  await flush();
  assert.equal(starts, 2);
  assert.equal(s2.current.phase, 'preparing');
  assert.notEqual(s2.current.challenge?.session_id, 'old');
  s.close();
  s2.close();
});

test('登录会话：15 秒没回应停下转圈、关弹窗取消后端会话、失败不排轮询', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const hung = fakeSend({ auth_cancel: () => ({ phase: 'done', data: { ok: true } }) });
  const s = new PA.PluginAuthSession('demo', [{ trackId: 'web' }], hung.send, { onChange: () => {}, onDone: () => {} });
  s.start();
  t.mock.timers.tick(PA.AUTH_STALL_MS - 1);
  assert.equal(s.current.phase, 'preparing');
  t.mock.timers.tick(1);
  assert.equal(s.current.phase, 'failed');
  assert.equal(s.current.problem.kind, 'stalled');
  assert.equal(s.current.problem.showLogs, true);
  s.close();
  await flush();
  const cancel = hung.sent.find((x) => x.action === 'auth_cancel');
  assert.deepEqual({ action: cancel.action, plugin_id: cancel.plugin_id, track_id: cancel.track_id }, { action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' });

  // 拿到会话后关弹窗：带 session_id 取消
  const live = fakeSend({
    auth_start: () => ({ phase: 'done', data: qrChallenge('s9') }),
    auth_cancel: () => ({ phase: 'done', data: { ok: true } }),
  });
  const s2 = new PA.PluginAuthSession('demo', [{}], live.send, { onChange: () => {}, onDone: () => {} });
  s2.start();
  await flush();
  s2.close();
  await flush();
  assert.equal(live.sent.find((x) => x.action === 'auth_cancel').session_id, 's9');

  // 插件说失败：终态，不再轮询，关弹窗也不用再取消
  const failed = fakeSend({
    auth_start: () => ({ phase: 'done', data: { session_id: 's3', kind: 'qr', status: 'failed', error: 'AttributeError: str', error_kind: 'tool_missing' } }),
  });
  const s3 = new PA.PluginAuthSession('demo', [{}], failed.send, { onChange: () => {}, onDone: () => {} });
  s3.start();
  await flush();
  t.mock.timers.tick(10_000);
  await flush();
  assert.equal(s3.current.phase, 'failed');
  assert.equal(s3.current.problem.title, '登录要用的辅助工具没装好');
  assert.equal(s3.current.problem.detail, 'AttributeError: str');
  assert.equal(failed.sent.filter((x) => x.action === 'auth_poll').length, 0);
  s3.close();
  assert.equal(failed.sent.filter((x) => x.action === 'auth_cancel').length, 0);
});

test('登录会话：几份凭证同一个弹窗连续走完，能沿用本机登录的那步自己秒过；设备授权一路轮询到成功', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let polls = 0;
  const { sent, send } = fakeSend({
    auth_start: (p) => (p.track_id === 'cli'
      ? { phase: 'done', data: { session_id: 'a1', kind: 'qr', status: 'confirmed', done: true } }
      : { phase: 'done', data: { session_id: 'b1', kind: 'device_code', status: 'pending', interval_ms: 1500, device_code: { verify_url: 'https://open.example.com/device', user_code: 'AB-12' } } }),
    auth_poll: () => {
      polls += 1;
      return polls < 2
        ? { phase: 'done', data: { session_id: 'b1', kind: 'device_code', status: 'pending', interval_ms: 1500, device_code: { verify_url: 'https://open.example.com/device' } } }
        : { phase: 'done', data: { session_id: 'b1', kind: 'qr', status: 'confirmed', done: true, account: '林屿' } };
    },
  });
  let doneWith = null;
  const steps = [{ trackId: 'cli', label: '读取消息' }, { trackId: 'web', label: '发消息' }];
  const s = new PA.PluginAuthSession('demo', steps, send, { onChange: () => {}, onDone: (a) => { doneWith = a; } });
  s.start();
  await flush();
  assert.equal(s.current.stepIndex, 1);
  assert.equal(s.current.stepCount, 2);
  assert.equal(s.current.challenge.kind, 'device_code');
  t.mock.timers.tick(1500);
  await flush();
  t.mock.timers.tick(1500);
  await flush();
  assert.equal(s.current.phase, 'confirmed');
  assert.equal(doneWith, '林屿');
  assert.deepEqual(sent.filter((x) => x.action === 'auth_start').map((x) => x.track_id), ['cli', 'web']);
});

test('登录失败原因：按 error_kind 说中文，原文只进查看详情；没分类的给通用一句', () => {
  const net = PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error: 'ConnectionError: [Errno 111]', error_kind: 'network' });
  assert.equal(net.title, '本机连不上登录服务');
  assert.equal(net.detail, 'ConnectionError: [Errno 111]');
  assert.ok(!/Errno/.test(net.title + net.hint));
  const blocked = PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error_kind: 'policy_blocked', verify_url: 'https://open.example.com/approve' });
  assert.equal(blocked.actionUrl, 'https://open.example.com/approve');
  assert.equal(PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'expired' }).kind, 'expired');
  const plain = PA.authProblemOf(null, 'plugin_rpc timeout');
  assert.equal(plain.kind, 'unknown');
  assert.equal(plain.title, '登录没成功');
  assert.equal(plain.detail, 'plugin_rpc timeout');
  for (const kind of API.PLUGIN_AUTH_ERROR_KINDS) {
    assert.ok(PA.authProblemOf({ session_id: 's', kind: 'qr', status: 'failed', error_kind: kind }).title);
  }
});

test('单行账号：几份凭证合成一句状态，登录只走缺的步骤，都在时重新登录走一遍', () => {
  const both = [
    { track_id: 'cli', label: '读取消息', state: 'signed_in', can_login: true, can_logout: false },
    { track_id: 'web', label: '发消息', state: 'signed_in', account: '林屿', can_login: true, can_logout: true },
  ];
  const ok = PA.accountSummaryOf(both);
  assert.equal(ok.state, '已登录 · 林屿');
  assert.equal(ok.tone, 'done');
  assert.equal(ok.loginLabel, '重新登录');
  assert.deepEqual(ok.steps.map((x) => x.trackId), ['cli', 'web']);
  assert.equal(ok.canLogout, true);

  const half = PA.accountSummaryOf([{ ...both[0], state: 'signed_out', hint: '本机命令行工具还没授权' }, both[1]]);
  assert.equal(half.state, '登录还差一步');
  assert.equal(half.hint, '本机命令行工具还没授权');
  assert.deepEqual(half.steps.map((x) => x.trackId), ['cli']);

  const expired = PA.accountSummaryOf([both[0], { ...both[1], state: 'expired' }]);
  assert.equal(expired.state, '登录已过期');
  assert.equal(expired.loginLabel, '重新登录');

  const none = PA.accountSummaryOf([{ track_id: 'default', label: '账号登录', state: 'signed_out', can_login: true, can_logout: true, login_label: '扫码登录' }]);
  assert.equal(none.state, '未登录');
  assert.equal(none.loginLabel, '扫码登录');
  assert.equal(none.canLogout, false);
});

test('详情页：长文字枚举改下拉、行内配置摘要、列表行写待处理原因、深链指定登录步骤、auth_cancel 校验', () => {
  assert.equal(P.enumControlKind(['开', '关']), 'seg');
  assert.equal(P.enumControlKind(['关闭', '仅提醒与发信', '完整开启']), 'select');
  assert.equal(P.enumControlKind(['a', 'b', 'c', 'd', 'e']), 'select');

  const schema = {
    properties: {
      default_model: { type: 'string', title: '默认模型', format: 'model' },
      web_channel: { type: 'object', title: '网页', properties: { agent_prefix: { type: 'string', title: '前缀', default: '/agent' } } },
    },
  };
  const row = { id: 'agent', title: '/agent', fields: ['web_channel.agent_prefix', 'default_model'] };
  assert.equal(P.detailRowSummary(row, schema, {}, (id) => id), '前缀 /agent · 默认模型 跟随默认');
  assert.equal(P.detailRowSummary(row, schema, { default_model: 'm1' }, () => '模型一'), '前缀 /agent · 默认模型 模型一');
  assert.equal(P.schemaFieldAt(schema, 'web_channel.agent_prefix').title, '前缀');

  const hint = P.pluginRowStateHint({ status: 'running', summary: '', auth_account: '林屿', attention: true, attention_note: '示例账号登录已过期' });
  assert.deepEqual(hint, { text: '示例账号登录已过期', tone: 'wait' });
  assert.equal(P.parsePluginsQuery(new URLSearchParams('action=login&track=web')).track, 'web');

  assert.ok(API.PLUGIN_WRITE_ACTIONS.includes('auth_cancel'));
  assert.deepEqual(SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', session_id: 'auth-1' }, '', ''), { action: 'auth_cancel', plugin_id: 'demo', session_id: 'auth-1' });
  assert.deepEqual(SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' }, '', ''), { action: 'auth_cancel', plugin_id: 'demo', track_id: 'web' });
  assert.ok('error' in SP.pluginOpShape({ action: 'auth_cancel', plugin_id: 'demo', session_id: 'bad id' }, '', ''));
});

// 把源码里每个 useEffect(...) 拆成 { body, deps }：按括号配对找到整段，依赖取最后一个 [...]
function effectsOf(src) {
  const out = [];
  let at = src.indexOf('useEffect(');
  while (at !== -1) {
    let depth = 0;
    let end = at + 'useEffect'.length;
    for (; end < src.length; end += 1) {
      const ch = src[end];
      if (ch === '(') depth += 1;
      else if (ch === ')') {
        depth -= 1;
        if (depth === 0) break;
      }
    }
    const block = src.slice(at, end + 1);
    const m = /,\s*\[([^\]]*)\]\s*\)$/u.exec(block);
    out.push({ body: block, deps: m ? m[1].split(',').map((d) => d.trim()).filter(Boolean) : null });
    at = src.indexOf('useEffect(', end);
  }
  return out;
}

test('插件弹窗：父页轮询重渲染和点“确认安装”都不重新预检，Esc 监听不带回调依赖', () => {
  const dir = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv', 'settings');
  const read = (name) => readFileSync(join(dir, name), 'utf8');
  const modals = read('PluginModals.tsx');

  // 触发预检的 effect 只跟着“打开”和预检函数本身（目标插件、版本、来源变了它才变）
  const previewEffects = effectsOf(modals).filter((e) => e.body.includes('runPreview()'));
  assert.equal(previewEffects.length, 1);
  assert.deepEqual(previewEffects[0].deps, ['open', 'runPreview']);
  const runPreviewDeps = /const runPreview = useCallback\([\s\S]*?\n {2}\}, \[([^\]]*)\]\);/u.exec(modals);
  assert.ok(runPreviewDeps);
  for (const bad of ['submitting', 'onClose', 'activeOp', 'stage']) {
    assert.equal(runPreviewDeps[1].includes(bad), false, `runPreview 不能依赖 ${bad}`);
  }
  // 晚到的旧预检回执丢掉，不覆盖新一轮
  assert.match(modals, /if \(seq !== previewSeqRef\.current\) return;/u);

  // 插件设置页各弹窗、抽屉：带初始化或拉数据的 effect 不把内联回调和“提交中”当依赖
  for (const name of ['PluginModals.tsx', 'PluginLogsDrawer.tsx', 'PluginDetail.tsx', 'PluginsTab.tsx', 'PluginSettingsPage.tsx']) {
    for (const e of effectsOf(read(name))) {
      if (!e.deps) continue;
      for (const bad of ['onClose', 'submitting', 'busy']) {
        assert.equal(e.deps.includes(bad), false, `${name} 有 effect 依赖 ${bad}：${e.body.slice(0, 80)}`);
      }
    }
  }
  assert.ok(read('PluginModals.tsx').includes('useEscapeClose(open, onClose, submitting)'));
  assert.ok(read('PluginLogsDrawer.tsx').includes('useEscapeClose(open, onClose)'));
});

test('im_media（v85）：网页服务端只放行 chat_id、msg_id、resource_key 齐全且 kind 为 image/sticker 的请求', () => {
  assert.ok(API.CONTRACT_VERSION >= 85);
  assert.ok(API.PLUGIN_READ_ACTIONS.includes('im_media'));
  const ok = SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'img_k1' }, '', '');
  assert.deepEqual(ok, { action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'img_k1', kind: 'image' });
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'k', kind: 'file' }, '', ''));
  assert.ok('error' in SP.pluginOpShape({ action: 'im_media', plugin_id: 'demo', chat_id: 'c1', msg_id: 'm1', resource_key: 'k', file_path: '/etc/passwd' }, '', ''));
});
