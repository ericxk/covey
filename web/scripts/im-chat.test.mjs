// 工作台多 App 入驻壳层（样张 A）与通用 im_chat 客户端单测（U53）。
// 跑：npm run test:im-chat
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as WA from '../client/src/cv/workbenchApps.ts';
import * as IM from '../client/src/cv/imChat.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';
import * as QS from '../client/src/cv/quickSwitch.ts';
import * as PM from '../client/src/cv/pageMotion.ts';
import * as SM from '../client/src/data/snapshotMerge.ts';
import { searchTerms } from '../shared/search.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

function samplePluginIndex() {
  return {
    items: [
      {
        id: 'team-chat',
        name: '团队聊天',
        version: '1.0.0',
        enabled: true,
        status: 'running',
        auth_state: 'ready',
        attention: false,
        workbench: [
          {
            entry_id: 'chat',
            title: '团队消息',
            short_title: '消息',
            icon: 'message-circle',
            template: 'im_chat',
            badge_mode: 'dot_or_count',
            capabilities: {
              list_chats: true,
              search_contacts: true,
              search_groups: true,
              open_dm: true,
              send_text: true,
              reply: true,
              mentions: true,
              dirty_hint_realtime: true,
            },
            badge: { text: '3', tone: 'accent' },
            dirty_rev: 5,
            description: '工作区实时对话',
          },
          {
            entry_id: 'inbox',
            title: '只读收件箱',
            short_title: '收件箱',
            icon: 'inbox',
            template: 'inbox_source',
            badge_mode: 'dot',
          },
        ],
      },
      {
        id: 'ops-suite',
        name: '运维套件',
        version: '1.2.0',
        enabled: true,
        status: 'running',
        auth_state: 'ready',
        attention: false,
        workbench: [
          {
            entry_id: 'alerts',
            title: '告警看板',
            short_title: '告警',
            icon: 'bell',
            template: 'dashboard',
            badge_mode: 'dot',
            badge: { tone: 'neutral' },
          },
          {
            entry_id: 'tickets',
            title: '工单队列',
            short_title: '工单',
            icon: 'list-checks',
            template: 'list_detail',
            badge_mode: 'count',
            badge: { text: '2', tone: 'wait' },
          },
          {
            entry_id: 'docs-link',
            title: '外部文档',
            short_title: '文档',
            icon: 'external-link',
            template: 'external_link',
            external_url: 'https://example.com/docs',
            open_external_label: '打开文档',
          },
          {
            entry_id: 'bad-link',
            title: '非法协议链接',
            short_title: '非法',
            icon: 'globe',
            template: 'external_link',
            external_url: 'javascript:alert(1)',
          },
          {
            entry_id: 'oncall',
            title: '值班告警',
            short_title: '值班',
            icon: 'shield',
            template: 'dashboard',
            badge_mode: 'dot_or_count',
            badge: { text: '!', tone: 'fail' },
          },
        ],
      },
      {
        id: 'disabled-app',
        name: '已停用插件',
        version: '0.1.0',
        enabled: false,
        status: 'stopped',
        auth_state: 'none',
        attention: false,
        workbench: [
          {
            entry_id: 'main',
            title: '停用入口',
            short_title: '停用',
            icon: 'grid',
            template: 'dashboard',
          },
        ],
      },
    ],
    summary: { total: 3, enabled: 2, running: 2, need_attention: 0 },
  };
}

test('workbenchApps：收集已启用入口、默认排除 inbox_source、过滤不安全外链', () => {
  const idx = samplePluginIndex();
  const apps = WA.collectWorkbenchApps(idx);
  // 排除 disabled-app 和 inbox_source，保留 6 个入口（含 external_link 但非法协议 externalUrl 归 null）
  assert.equal(apps.length, 6);
  assert.equal(apps.some((a) => a.pluginId === 'disabled-app'), false);
  assert.equal(apps.some((a) => a.template === 'inbox_source'), false);
  assert.equal(apps[0].key, 'team-chat/chat');
  assert.equal(apps[0].route, '/apps/team-chat/chat');
  assert.equal(apps[0].dirtyRev, 5);

  const docs = WA.findWorkbenchApp(idx, 'ops-suite', 'docs-link');
  assert.equal(docs?.externalUrl, 'https://example.com/docs');
  const bad = WA.findWorkbenchApp(idx, 'ops-suite', 'bad-link');
  assert.equal(bad?.externalUrl, null);

  const withInbox = WA.collectWorkbenchApps(idx, { includeInboxSource: true });
  assert.equal(withInbox.length, 7);
});

test('workbenchApps 防膨胀五件套：默认露前 3、最高级红点冒泡、选中隐藏项自动展开、本地排序与 ⌘K 穿透检索', () => {
  const apps = WA.collectWorkbenchApps(samplePluginIndex());
  assert.equal(WA.SIDEBAR_APPS_CAP, 3);

  // 默认前 3 露出，剩余 3 个折叠进「更多应用」，折叠区含 fail > wait > accent > neutral 最高级冒泡
  const part1 = WA.partitionWorkbenchApps(apps, 'team-chat/chat', false, WA.SIDEBAR_APPS_CAP);
  assert.equal(part1.top.length, 3);
  assert.equal(part1.hidden.length, 3);
  assert.equal(part1.activeInHidden, false);
  assert.equal(part1.effectiveMoreOpen, false);
  assert.equal(part1.bubbledBadge?.tone, 'fail');
  assert.equal(part1.bubbledBadge?.count, 1);

  // 选中第 6 个（隐藏项）自动展开
  const part2 = WA.partitionWorkbenchApps(apps, 'ops-suite/oncall', false, WA.SIDEBAR_APPS_CAP);
  assert.equal(part2.activeInHidden, true);
  assert.equal(part2.effectiveMoreOpen, true);

  // 调序：把第 6 个值班告警上移 1 位，顺序稳定生效
  const moved = WA.moveWorkbenchAppOrder(apps.map((a) => a.key), 'ops-suite/oncall', 'up');
  assert.equal(moved[moved.length - 2], 'ops-suite/oncall');
  const reordered = WA.orderWorkbenchApps(apps, ['ops-suite/oncall', 'team-chat/chat']);
  assert.equal(reordered[0].key, 'ops-suite/oncall');
  assert.equal(reordered[1].key, 'team-chat/chat');
  assert.equal(reordered.length, apps.length);

  // ⌘K 检索穿透折叠：能搜到藏在第 6 位的「值班告警」
  const hits = WA.matchWorkbenchApps(apps, searchTerms('值班'));
  assert.equal(hits.length, 1);
  assert.equal(hits[0].key, 'ops-suite/oncall');
});

test('工作签、分屏、手机动效、快照节拍与 ⌘K 完整接入 /apps/:pluginId/:entryId', () => {
  const path = WA.appRoutePath('team-chat', 'chat');
  assert.equal(path, '/apps/team-chat/chat');
  assert.deepEqual(WA.parseAppRoute('/apps/team-chat/chat'), {
    pluginId: 'team-chat',
    entryId: 'chat',
    key: 'team-chat/chat',
  });

  // WorkTabs
  const tab = WT.parseWorkRoute('/apps/team-chat/chat');
  assert.deepEqual(tab, { type: 'app', key: 'team-chat/chat' });
  assert.equal(WT.tabPath(tab), '/apps/team-chat/chat');
  const stored = WT.parseStoredTabs(JSON.stringify([{ type: 'app', key: 'team-chat/chat', preview: true }]));
  assert.deepEqual(stored, [{ type: 'app', key: 'team-chat/chat', preview: true }]);

  // 未传 appKeys 时保留 app 签，传入 appKeys 后清理停用应用
  const keptBeforeLoad = WT.pruneTabs(stored, new Set(), new Set(), undefined, true);
  assert.equal(keptBeforeLoad.length, 1);
  const prunedAfterDisable = WT.pruneTabs(stored, new Set(), new Set(), undefined, true, new Set(['other/app']));
  assert.equal(prunedAfterDisable.length, 0);

  // SplitLayout
  const pt = SL.parsePaneTarget('/apps/team-chat/chat?x=1');
  assert.deepEqual(pt, { kind: 'app', key: 'team-chat/chat', search: '?x=1' });
  assert.equal(SL.paneTargetPathname(pt), '/apps/team-chat/chat');
  assert.equal(SL.paneSlotKey(pt), 'dyn:app:team-chat/chat');
  assert.deepEqual(SL.targetToWorkTab(pt), { type: 'app', key: 'team-chat/chat' });
  assert.deepEqual(SL.workTabToTarget(tab), { kind: 'app', key: 'team-chat/chat' });
  assert.deepEqual(SL.paneMoreCapabilities({ kind: 'app', canCopyLink: true }), {
    showButton: true,
    items: ['copyLink'],
  });

  // 手机二级全屏隐藏底栏 + 推入动效 + 快照安静节拍
  assert.equal(PM.hidePhoneTabs('/apps/team-chat/chat'), true);
  assert.equal(PM.motionOf('/lobby', '/apps/team-chat/chat', false, true), 'push');
  assert.equal(PM.motionOf('/apps/team-chat/chat', '/lobby', true, true), 'back');
  assert.equal(SM.pollPage('/apps/team-chat/chat'), 'quiet');

  // ⌘K 接入应用（未传 apps 时不增加空分组，传入 apps 时命中折叠应用）
  const apps = WA.collectWorkbenchApps(samplePluginIndex());
  const secsNoApps = QS.quickSections({
    q: '',
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: null,
    now: 1_700_000_000,
  });
  assert.equal(secsNoApps.some((s) => s.key === 'apps'), false);

  const secsWithApps = QS.quickSections({
    q: '值班',
    topics: [],
    projects: [],
    hasButler: true,
    memory: [],
    server: null,
    now: 1_700_000_000,
    apps,
  });
  const appSec = secsWithApps.find((s) => s.key === 'apps');
  assert.ok(appSec);
  assert.equal(appSec.items[0].title, '值班告警');
  assert.equal(appSec.items[0].to, '/apps/ops-suite/oncall');
});

test('imChat：client_msg_id 格式与唯一性、三态发信归一与 -32008 缺权限解析', () => {
  const id1 = IM.createClientMsgId();
  const id2 = IM.createClientMsgId();
  assert.match(id1, /^cvm_[0-9a-f]{24}$/u);
  assert.notEqual(id1, id2);

  // SENT / NOT_SENT / UNCERTAIN 三态解析
  const sent = IM.parseImSendResult(
    {
      outcome: 'SENT',
      msg_id: 'm1',
      chat_id: 'c1',
      created_at: 1700000100,
      replayed: false,
    },
    'done',
  );
  assert.equal(sent.outcome, 'SENT');
  assert.equal(sent.msgId, 'm1');
  assert.equal(sent.chatId, 'c1');
  assert.equal(sent.error, null);

  const notSent = IM.parseImSendResult(
    {
      outcome: 'NOT_SENT',
      error_code: '-32008',
      error_text: '缺少发送权限',
      missing_scopes: ['im:message:send_as_user'],
      reauth_hint: '请到插件详情页重新扫码授权',
      retryable: false,
    },
    'done',
  );
  assert.equal(notSent.outcome, 'NOT_SENT');
  assert.equal(notSent.error?.errorCode, '-32008');
  assert.equal(notSent.error?.isPermissionOrAuth, true);
  assert.deepEqual(notSent.error?.missingScopes, ['im:message:send_as_user']);

  const uncertain = IM.parseImSendResult(
    {
      outcome: 'UNCERTAIN',
      error_text: '网关超时',
    },
    'done',
  );
  assert.equal(uncertain.outcome, 'UNCERTAIN');
  assert.equal(uncertain.retryable, false);

  // 网络超时直接归 UNCERTAIN 且禁止自动重发
  const timeoutRes = IM.parseImSendResult(undefined, 'timeout');
  assert.equal(timeoutRes.outcome, 'UNCERTAIN');
  assert.equal(timeoutRes.retryable, false);

  const rateLimited = IM.extractRpcError({
    ok: false,
    error_code: '-32004',
    error_text: '请求频繁',
    retry_after_seconds: 15,
  });
  assert.equal(rateLimited?.errorCode, '-32004');
  assert.equal(rateLimited?.retryAfterSeconds, 15);
});

test('imChat：轮询节流（3s / 12s 脏提示退让 / 10s 列表 / 后台或切走 0 QPS）与 5 分钟成员缓存', () => {
  // 活跃且可见、无脏提示：当前会话 3s，列表 10s
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: 3000, listMs: 10_000 },
  );
  // 开启脏提示实时推送：当前会话静默退让到 12s
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: true, dirtyHintRealtime: true }),
    { msgMs: 12_000, listMs: 10_000 },
  );
  // 未选会话时只刷列表
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: true, hasSelectedChat: false, dirtyHintRealtime: false }),
    { msgMs: null, listMs: 10_000 },
  );
  // 切后台或离开窗格立即停全部定时器（0 QPS）
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: false, active: true, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: null, listMs: null },
  );
  assert.deepEqual(
    IM.computeImPollIntervals({ visible: true, active: false, hasSelectedChat: true, dirtyHintRealtime: false }),
    { msgMs: null, listMs: null },
  );

  // 5 分钟按群成员缓存
  const t0 = 1_000_000;
  assert.equal(IM.isMemberCacheFresh(t0, t0 + 4 * 60 * 1000), true);
  assert.equal(IM.isMemberCacheFresh(t0, t0 + 5 * 60 * 1000), false);
});

test('imChat：@ 触发检测、成员点选替换、过期 mention 清理、高亮切分、消息合并与草稿格式化', () => {
  // @ 触发
  assert.deepEqual(IM.detectAtTrigger('请 @张', 4), { start: 2, end: 4, query: '张' });
  assert.equal(IM.detectAtTrigger('foo@bar', 7), null);
  assert.equal(IM.detectAtTrigger('@张三 好了', 6), null);

  // 点选成员与 mention 列表维护
  const picked = IM.applyMentionPick('请 @张', { start: 2, end: 4 }, { id: 'u1', name: '张三' }, []);
  assert.equal(picked.nextText, '请 @张三 ');
  assert.deepEqual(picked.nextMentions, [{ id: 'u1', name: '张三' }]);
  assert.equal(IM.pruneUnusedMentions('请 @张三 帮忙看下', picked.nextMentions).length, 1);
  assert.equal(IM.pruneUnusedMentions('请帮忙看下', picked.nextMentions).length, 0);

  // 高亮切分
  const segs = IM.splitMentionSegments('Hi @张三 请看 @所有人', [{ id: 'u1', name: '张三' }]);
  assert.equal(segs.filter((s) => s.isMention).length, 2);

  // 消息合并去重（prepend / append）
  const m1 = {
    msgId: 'm1',
    sender: { id: 'u1', name: '甲', kind: 'user', isSelf: false },
    msgType: 'text',
    text: '一',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 100,
    deleted: false,
    openUrl: null,
  };
  const m2 = {
    msgId: 'm2',
    sender: { id: 'u2', name: '乙', kind: 'user', isSelf: true },
    msgType: 'text',
    text: '二',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 200,
    deleted: false,
    openUrl: null,
  };
  const m1Updated = { ...m1, text: '一（新）' };
  const prepended = IM.mergeMessages([m2], [m1], 'prepend');
  assert.deepEqual(prepended.map((m) => m.msgId), ['m1', 'm2']);
  const appended = IM.mergeMessages(prepended, [m1Updated], 'append');
  assert.equal(appended[0].text, '一（新）');

  // 预填草稿格式
  const draft = IM.formatImMessageDraft({
    appTitle: '团队消息',
    chatTitle: '研发群',
    senderName: '乙',
    text: '二',
  });
  assert.ok(draft.includes('【团队消息 · 研发群】乙：'));
  assert.ok(draft.includes('二'));
});

test('imChat：本地临时气泡在服务端真消息回来时合并掉，不再出现“我”和本人姓名两条一样的气泡', () => {
  const msg = (over) => ({
    msgId: 'm0',
    sender: { id: 'u_self', name: '林屿', kind: 'user', isSelf: true },
    msgType: 'text',
    text: 'test',
    mentions: [],
    threadId: '',
    attachments: [],
    createdAt: 1_700_000_100,
    deleted: false,
    openUrl: null,
    ...over,
  });
  const older = msg({ msgId: 'm_old', sender: { id: 'u2', name: '乙', kind: 'user', isSelf: false }, text: '好拉胯', createdAt: 1_699_000_000 });
  // 发信回执没带服务端 msg_id：临时气泡还挂着 local_ 编号
  const local = msg({ msgId: 'local_cvm_1', sender: { id: 'self', name: '我', kind: 'user', isSelf: true }, localStatus: 'sent', clientMsgId: 'cvm_' + 'a'.repeat(24), statusNote: '已发出' });
  const server = msg({ msgId: 'om_real_1', createdAt: 1_700_000_101 });
  const appended = IM.mergeMessages([older, local], [server], 'append');
  assert.deepEqual(appended.map((m) => m.msgId), ['m_old', 'om_real_1']);
  assert.equal(appended[1].sender.name, '林屿');
  assert.equal(appended[1].localStatus, undefined);

  // 整页替换也一样；还没回流的临时气泡留着（含已发出的），没发出的不会被同字消息认领
  const pending = msg({ msgId: 'local_cvm_2', text: '第二句', localStatus: 'sending', createdAt: 1_700_000_200 });
  const failed = msg({ msgId: 'local_cvm_3', text: 'test', localStatus: 'not_sent', createdAt: 1_700_000_300 });
  const replaced = IM.mergeMessages([older, local, pending, failed], [older, server], 'replace');
  assert.deepEqual(replaced.map((m) => m.msgId), ['m_old', 'om_real_1', 'local_cvm_2', 'local_cvm_3']);

  // 很久以前同样文字的旧消息不会认领刚发的气泡；别人发的同字消息也不会
  const ancient = msg({ msgId: 'om_ancient', createdAt: 1_600_000_000 });
  const other = msg({ msgId: 'om_other', sender: { id: 'u2', name: '乙', kind: 'user', isSelf: false } });
  const kept = IM.mergeMessages([local], [ancient, other], 'append');
  assert.deepEqual(kept.map((m) => m.msgId), ['om_ancient', 'om_other', 'local_cvm_1']);

  // 服务端回显 client_msg_id 时按它认领；新消息插在没认领的临时气泡前面
  const echoed = IM.parseImMessagesResult({ messages: [{ msg_id: 'om_echo', sender: { id: 'u_self', name: '林屿', is_self: true }, text: '改过的字', client_msg_id: local.clientMsgId }] });
  assert.equal(echoed.messages[0].clientMsgId, local.clientMsgId);
  assert.deepEqual(IM.mergeMessages([local, pending], echoed.messages, 'append').map((m) => m.msgId), ['om_echo', 'local_cvm_2']);
});

test('imChat：切回会话先显示缓存，后台最新一页和缓存接上就保留更早历史，断档就整页换新', () => {
  const m = (id, ts) => ({ msgId: id, sender: { id: 'u', name: '甲', kind: 'user', isSelf: false }, msgType: 'text', text: id, mentions: [], threadId: '', attachments: [], createdAt: ts, deleted: false, openUrl: null });
  const cached = [m('a', 1), m('b', 2), m('c', 3)];
  const joined = IM.mergeRefresh(cached, [m('c', 3), m('d', 4)]);
  assert.deepEqual(joined.messages.map((x) => x.msgId), ['a', 'b', 'c', 'd']);
  assert.equal(joined.keptOlder, true);
  const gap = IM.mergeRefresh(cached, [m('x', 9), m('y', 10)]);
  assert.deepEqual(gap.messages.map((x) => x.msgId), ['x', 'y']);
  assert.equal(gap.keptOlder, false);
  assert.deepEqual(IM.mergeRefresh(cached, []).messages.map((x) => x.msgId), ['a', 'b', 'c']);

  const mem = new IM.ImChatMemory();
  mem.putList('app/one', 'all', { chats: [], nextCursor: '', hasMore: false, rev: 'r1' });
  assert.equal(mem.list('app/one', 'all').rev, 'r1');
  assert.equal(mem.list('app/one', 'dm'), undefined);
  for (let i = 0; i < IM.IM_THREAD_CACHE_MAX + 5; i += 1) {
    mem.putThread('app/one', `c${i}`, { messages: [], nextCursor: '', hasMore: false, latestMsgId: '' });
  }
  assert.equal(mem.thread('app/one', 'c0'), undefined);
  assert.ok(mem.thread('app/one', `c${IM.IM_THREAD_CACHE_MAX + 4}`));
  assert.equal(mem.thread('app/two', 'c1'), undefined);
});

test('imChat：图片附件带 resource_key、im_media 回执只认图片编号、占位正文不重复画、顶栏没有工程文案', () => {
  const parsed = IM.parseImMessagesResult({
    messages: [{ msg_id: 'm1', sender: { id: 'u', name: '甲' }, text: '[图片]', attachments: [{ kind: 'image', summary: '[图片]', resource_key: 'img_k1' }] }],
  });
  assert.equal(parsed.messages[0].attachments[0].resourceKey, 'img_k1');
  assert.equal(IM.isAttachmentPlaceholder('[图片]', parsed.messages[0].attachments), true);
  assert.equal(IM.isAttachmentPlaceholder('看这张 [图片]', parsed.messages[0].attachments), false);
  assert.equal(IM.isAttachmentPlaceholder('[图片]', []), false);

  assert.deepEqual(IM.parseImMediaResult({ image_id: 'ab'.repeat(16), w: 640, h: 480, mime: 'image/png' }).image, { id: 'ab'.repeat(16), w: 640, h: 480 });
  assert.equal(IM.parseImMediaResult({ image_id: '../etc/passwd' }).image, null);
  const limited = IM.parseImMediaResult({ ok: false, error_code: 'rate_limited', error_text: '图片正在排队上传，稍后再看', retry_after_seconds: 3 });
  assert.equal(limited.error.errorCode, 'rate_limited');
  assert.equal(limited.error.retryAfterSeconds, 3);
  assert.notEqual(IM.mediaKey('a', 'c', 'm', 'k1'), IM.mediaKey('a', 'c', 'm', 'k2'));

  const chat = readCv('ImChatApp.tsx');
  const hook = readCv('useImChat.ts');
  for (const gone of ['摘要占位', '脏提示加速', '已连脏提示', '幂等键', '四层幂等防重', '远端搜索', 'im-day-div']) {
    assert.equal(chat.includes(gone) || hook.includes(gone), false, `不该再有：${gone}`);
  }
  assert.equal(hook.includes('shortKey'), false, '发出后不再显示 cvm_ 内部编号');
  assert.ok(chat.includes('<SentImages images='));
  assert.ok(hook.includes("action: 'im_media'"));
});

test('开源边界：样张 A 与通用聊天新增文件零品牌词、样式零裸 hex 与 var(--accent)', () => {
  for (const name of [
    'workbenchApps.ts',
    'WorkbenchIcon.tsx',
    'imChat.ts',
    'useImChat.ts',
    'ImChatApp.tsx',
    'WorkbenchAppPage.tsx',
    'imChat.css',
  ]) {
    const src = readCv(name);
    assert.equal(src.includes('飞书'), false, `${name} 不得含品牌词`);
    assert.equal(/feishu|lark/iu.test(src), false, `${name} 不得含品牌词`);
  }
  const css = readCv('imChat.css');
  assert.equal(/#[0-9a-fA-F]{3,8}\b/u.test(css), false, 'imChat.css 不得含裸 hex');
  assert.equal(css.includes('var(--accent)'), false, 'imChat.css 不得使用 var(--accent)');
});
