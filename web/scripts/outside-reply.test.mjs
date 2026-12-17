// 数据约定 v106：插件会话里开的直答话题在网页上接着说。服务端只把关两处：say 的 reply_external（不是布尔就拒，false 和缺省一样
// 去掉不带给 Covey），话题条目 outside 多出的 chat_type、can_reply_external（认不得的值不带，旧 Covey 没有时照旧只有名字）。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

const V106_OUTSIDE_OPS = [
  'topic_fetch', 'seen', 'steps_fetch', 'artifact_fetch', 'stop',
  'say', 'answer', 'switch', 'recover', 'queue_edit', 'topic_pin',
  'topic_rename', 'topic_autonomy', 'note_op', 'share_doc',
  'revisit_cancel', 'bg_stop', 'owner_send_act', 'browser_op',
];

const V95_OUTSIDE_OPS = ['topic_fetch', 'seen', 'steps_fetch', 'artifact_fetch', 'stop'];

test('数据约定到 v106', async () => {
  const api = await import(resolve(root, 'shared/api.interface.ts'));
  assert.ok(api.CONTRACT_VERSION >= 106);
});

test('say 的 reply_external：不是布尔就拒，false 去掉，true 原样带给 Covey', async () => {
  const C = await import(resolve(root, 'server/modules/workbench/workbench.outbox-check.ts'));
  const req = { topic_key: 'e'.repeat(32) };
  for (const bad of ['yes', 1, null, {}]) {
    assert.throws(() => C.checkOutbox('say', { text: '接着整理', reply_external: bad }, req), /reply_external 要是布尔/u);
  }
  const off = { text: '接着整理', reply_external: false };
  C.checkOutbox('say', off, req);
  assert.equal('reply_external' in off, false, '和旧网页发的一样：回复只留在网页');
  const on = { text: '整理好发回去', reply_external: true };
  C.checkOutbox('say', on, req);
  assert.equal(on.reply_external, true);
  const plain = { text: '接着整理' };
  C.checkOutbox('say', plain, req);
  assert.equal('reply_external' in plain, false);
});

test('话题条目的 outside：只认 group、p2p 和布尔，认不得的键不带', async () => {
  const S = await import(resolve(root, 'server/modules/workbench/workbench.shapes.ts'));
  assert.deepEqual(S.outsideOf({ title: '项目群', chat_type: 'group', can_reply_external: true }),
    { title: '项目群', chat_type: 'group', can_reply_external: true });
  assert.deepEqual(S.outsideOf({ title: '张三', chat_type: 'p2p', can_reply_external: false }),
    { title: '张三', chat_type: 'p2p', can_reply_external: false });
  assert.deepEqual(S.outsideOf({ title: '项目群', chat_type: 'channel', can_reply_external: 'yes', extra: 1 }), { title: '项目群' });
  assert.deepEqual(S.outsideOf({ title: '项目群' }), { title: '项目群' }, '旧 Covey：只有名字');
  assert.equal(S.outsideOf('项目群'), undefined);
  assert.equal(Array.from(S.outsideOf({ title: '群'.repeat(200) }).title).length, 120);
});

test('前端外发开关显示条件：仅 v106+ 外部直答话题显示，普通私聊、普通群和旧版只读外部话题不显示', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));
  assert.equal(O.canUseOutsideReply(undefined), false);
  assert.equal(O.canUseOutsideReply({ outside: undefined, ops: undefined }), false, '普通私聊话题不显示');
  assert.equal(O.canUseOutsideReply({ outside: undefined, ops: ['seen', 'say'] }), false, '普通群话题不显示');
  assert.equal(
    O.canUseOutsideReply({ outside: { title: '老外群' }, ops: V95_OUTSIDE_OPS }),
    false,
    '旧版只读外部直答话题不显示外发开关',
  );
  assert.equal(
    O.canUseOutsideReply({
      outside: { title: '客户群', chat_type: 'group', can_reply_external: true },
      ops: V106_OUTSIDE_OPS,
    }),
    true,
    'v106 外部直答话题显示外发开关',
  );
  assert.equal(
    O.canUseOutsideReply({
      outside: { title: '离线私聊', chat_type: 'p2p', can_reply_external: false },
      ops: V106_OUTSIDE_OPS,
    }),
    true,
    '插件离线时仍允许用户勾选（后端暂留网页并在插件恢复后自动补发）',
  );
});

test('外发目标元信息与去向文案：区分群聊/私聊/无名/长名与插件离线状态', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));

  assert.equal(O.outsideTargetMeta({ outside: undefined }), null);

  const grp = O.outsideTargetMeta({ outside: { title: '研发联调群', chat_type: 'group', can_reply_external: true } });
  assert.deepEqual(grp, {
    title: '研发联调群',
    chatType: 'group',
    chatKindLabel: '群聊',
    displayTarget: '外部群「研发联调群」',
    pluginOffline: false,
  });
  const grpCopy = O.outsideReplyCopy(grp);
  assert.equal(grpCopy.switchLabel, '同时发回原会话');
  assert.equal(grpCopy.onBadge, '将发回群聊');
  assert.match(grpCopy.onLead, /外部群「研发联调群」.*群内成员可见/u);
  assert.match(grpCopy.onSub, /自动关闭开关/u);

  const p2p = O.outsideTargetMeta({ outside: { title: '王工', chat_type: 'p2p', can_reply_external: true } });
  assert.equal(p2p.displayTarget, '外部私聊「王工」');
  assert.equal(p2p.pluginOffline, false);
  const p2pCopy = O.outsideReplyCopy(p2p);
  assert.equal(p2pCopy.onBadge, '将发回原会话');
  assert.match(p2pCopy.onLead, /外部私聊「王工」/u);
  assert.doesNotMatch(p2pCopy.onLead, /群内成员可见/u);

  const offline = O.outsideTargetMeta({ outside: { title: '外部客户群', chat_type: 'group', can_reply_external: false } });
  assert.equal(offline.pluginOffline, true);
  const offlineCopy = O.outsideReplyCopy(offline);
  assert.match(offlineCopy.onBadge, /离线/u);
  assert.match(offlineCopy.onLead, /离线.*先留在网页.*外部群「外部客户群」/u);
  assert.match(offlineCopy.onSub, /重新投递/u);

  const untitled = O.outsideTargetMeta({ outside: { title: '   ', chat_type: 'group' } });
  assert.equal(untitled.displayTarget, '原外部群聊');
  assert.equal(untitled.pluginOffline, false, '未下发 can_reply_external 时不误报离线');

  const longTitle = '这是一个非常长的外部联合项目沟通讨论群名称'.repeat(5);
  const longMeta = O.outsideTargetMeta({ outside: { title: longTitle, chat_type: 'group', can_reply_external: true } });
  assert.equal(O.outsideReplyCopy(longMeta).onLead.includes(longTitle), true, '横幅保留完整目标名防误发');
  const mobilePh = O.outsideReplyPlaceholder(longMeta, true, { running: false, desktop: false, fallback: '发消息…' });
  assert.ok(Array.from(mobilePh).length <= 24 && mobilePh.includes('…'), '手机占位符适度收短防撑破一行');
  assert.equal(
    O.outsideReplyPlaceholder(longMeta, false, { running: false, desktop: true, fallback: '默认占位' }),
    '默认占位',
    '关闭时保持默认占位文案不变',
  );
});

test('外发载荷构造、发后自动复位、拦截不复位与跨话题不串状态', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));

  assert.deepEqual(O.buildSayReplyExternal(false), {}, '默认关闭时不携带 reply_external');
  assert.equal('reply_external' in O.buildSayReplyExternal(false), false);
  assert.deepEqual(O.buildSayReplyExternal(true), { reply_external: true }, '开启时显式携带 reply_external: true');

  assert.equal(O.nextReplyExternalAfterSend(true, true), false, '发送完成后自动复位为关闭');
  assert.equal(O.nextReplyExternalAfterSend(true, false), false);
  assert.equal(O.nextReplyExternalAfterSend(false, true), true, '发送被拦截（未真正发出）时保留开启态');

  assert.equal(O.nextReplyExternalOnTopicChange('t_ext_1', 't_ext_1', true), true, '同一话题内保持当前态');
  assert.equal(O.nextReplyExternalOnTopicChange('t_ext_1', 't_ext_2', true), false, '切换话题立即复位为关闭，不串状态');
  assert.equal(O.nextReplyExternalOnTopicChange('t_ext_1', 't_plain', true), false);
});

test('失败消息重发计划：保留原 replyExternal，未开启时不带 reply_external', async () => {
  const R = await import(resolve(root, 'client/src/cv/recallState.ts'));
  const ctx = {
    viewTopicKey: 't_ext_1',
    inRoom: false,
    roomLead: false,
    running: false,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: true,
  };
  const planExt = R.buildResendPlan(
    { id: 'op-1', text: '发回原群的结论', at: 1000, baseSeq: 1, phase: 'failed', replyExternal: true },
    ctx,
  );
  assert.equal(planExt.replyExternal, true);
  assert.equal(planExt.payload.reply_external, true);

  const planWeb = R.buildResendPlan(
    { id: 'op-2', text: '仅留网页的跟进', at: 1000, baseSeq: 1, phase: 'failed' },
    ctx,
  );
  assert.equal(planWeb.replyExternal, undefined);
  assert.equal('reply_external' in planWeb.payload, false);
});

test('多人协作候选列表排除外部直答话题', async () => {
  const C = await import(resolve(root, 'client/src/cv/collab.ts'));
  const snap = {
    butler_key: 'butler_1',
    projects: [],
    topics: [
      { key: 'butler_1', kind: 'butler', title: '管家', updated_at: 100 },
      { key: 't_plain', kind: 'topic', number: 101, title: '普通私聊', state: '在做', updated_at: 200 },
      { key: 't_ext', kind: 'topic', number: 102, title: '外部直答', outside: { title: '外群', chat_type: 'group' }, ops: V106_OUTSIDE_OPS, state: '在做', updated_at: 300 },
    ],
  };
  const list = C.candidates(snap);
  assert.ok(list.some((x) => x.key === 't_plain'));
  assert.equal(list.some((x) => x.key === 't_ext'), false, '外部直答话题不进入 @ 协作候选');
});

test('关键组件接线与守卫：放开笔记/上下文/长命令/回看/云文档，保留禁止移入专项与禁止 @ 协作', () => {
  const read = (rel) => fs.readFileSync(resolve(root, rel), 'utf8');
  const topicPage = read('client/src/cv/TopicPage.tsx');
  const noteRail = read('client/src/cv/GlobalNoteRail.tsx');
  const splitMore = read('client/src/cv/SplitPaneMoreMenu.tsx');
  const convRoute = read('client/src/cv/useConvRoute.tsx');
  const sidebar = read('client/src/cv/Sidebar.tsx');
  const conv = read('client/src/cv/Conversation.tsx');
  const composer = read('client/src/cv/Composer.tsx');

  // 旁栏笔记按 topicAllows(note_op) 放开，不再硬编码 !outsideTopic / !topicObj?.outside
  assert.doesNotMatch(topicPage, /!outsideTopic\s*&&\s*topicAllows/u);
  assert.doesNotMatch(noteRail, /!topicObj\?\.outside\s*&&\s*topicAllows/u);
  // SessionChip 对放开 say 的外部直答话题可见
  assert.match(topicPage, /!isOutsideTopic\(t\)\s*\|\|\s*topicAllows\(t,\s*'say'\)/u);
  assert.match(splitMore, /!isOutsideTopic\(topic\)\s*\|\|\s*topicAllows\(topic,\s*'say'\)/u);
  // 「请人一起看」与 @ 协作在外部直答话题保持禁用
  assert.match(convRoute, /!isOutsideTopic\(topic\)/u);
  assert.match(splitMore, /activeTopicActions\?\.onInvite/u);
  // 侧栏拖拽禁止把外部直答话题拖入/拖出专项
  assert.match(sidebar, /src\.outside\s*\|\|\s*!topicAllows\(src,\s*'topic_move'\)/u);
  // 对话页和输入框完成外发开关、发后自动复位与保活失活复位接线
  assert.match(conv, /canUseOutsideReply\(topic\)/u);
  assert.match(conv, /nextReplyExternalOnTopicChange/u);
  assert.match(conv, /if \(!paneActive\)\s*\{\s*setReplyExtState/u);
  assert.match(composer, /<OutsideReplyBar/u);
  assert.match(composer, /outsideReply\?\.onReset\(\)/u);
});
