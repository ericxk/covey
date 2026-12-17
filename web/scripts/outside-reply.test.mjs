// 数据约定 v106：插件会话里开的直答话题在网页上接着说。
// 覆盖服务端载荷校验、前端外发开关纯逻辑、发件箱/待发队列/失败重发往返、协作与全部动态候选过滤及乐观层守卫。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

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

test('外发目标元信息、文案与边界：群/私聊/缺失 chat_type 保守警示、离线「重新投递结果」、长名完整展示', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));

  assert.equal(O.outsideTargetMeta({ outside: undefined }), null);

  const grp = O.outsideTargetMeta({ outside: { title: '研发联调群', chat_type: 'group', can_reply_external: true } });
  assert.deepEqual(grp, {
    title: '研发联调群',
    chatType: 'group',
    chatKindLabel: '群聊',
    displayTarget: '外部群「研发联调群」',
    shortTarget: '「研发联调群」',
    pluginOffline: false,
  });
  const grpCopy = O.outsideReplyCopy(grp);
  assert.equal(grpCopy.switchLabel, '同时发回原会话');
  assert.equal(grpCopy.onSummary, '已开启');
  assert.match(grpCopy.onLead, /外部群「研发联调群」.*群内成员可见/u);
  assert.match(grpCopy.onLeadMobile, /外部群「研发联调群」.*发后自动关闭/u);
  assert.equal(O.outsidePendingLabel(grp), '将发回「研发联调群」');
  assert.equal(O.outsideResendLabel(grp), '重试并发回「研发联调群」');

  const p2p = O.outsideTargetMeta({ outside: { title: '王工', chat_type: 'p2p', can_reply_external: true } });
  assert.equal(p2p.displayTarget, '外部私聊「王工」');
  const p2pCopy = O.outsideReplyCopy(p2p);
  assert.match(p2pCopy.onLead, /外部私聊「王工」/u);
  assert.doesNotMatch(p2pCopy.onLead, /群内成员可见/u);

  const unknown = O.outsideTargetMeta({ outside: { title: '神秘会话' } });
  assert.equal(unknown.chatType, 'unknown');
  const unknownCopy = O.outsideReplyCopy(unknown);
  assert.match(unknownCopy.onLead, /对方或群内成员可见/u, 'chat_type 缺失时按保守群聊口径提示可见范围');
  assert.match(unknownCopy.onLeadMobile, /对方或群内成员可见/u);

  const offline = O.outsideTargetMeta({ outside: { title: '外部客户群', chat_type: 'group', can_reply_external: false } });
  assert.equal(offline.pluginOffline, true);
  const offlineCopy = O.outsideReplyCopy(offline);
  assert.equal(offlineCopy.onSummary, '待补发');
  assert.match(offlineCopy.onLead, /离线.*先留在网页.*外部群「外部客户群」/u);
  assert.match(offlineCopy.onSub, /重新投递结果/u, '离线说明引用真实按钮名「重新投递结果」');
  assert.match(offlineCopy.onLeadMobile, /重新投递结果/u);

  const untitled = O.outsideTargetMeta({ outside: { title: '   ', chat_type: 'group' } });
  assert.equal(untitled.displayTarget, '原外部群聊');
  assert.equal(untitled.shortTarget, '原外部群聊');
  assert.equal(O.outsidePendingLabel(null), '将发回原会话');
  assert.equal(O.outsideResendLabel(null), '重试并发回原会话');

  const longTitle = '这是一个非常长的外部联合项目沟通讨论群名称'.repeat(5);
  const longMeta = O.outsideTargetMeta({ outside: { title: longTitle, chat_type: 'group', can_reply_external: true } });
  assert.equal(O.outsideReplyCopy(longMeta).onLead.includes(longTitle), true, '横幅保留完整目标名防误发');
});

test('占位符与运行态/等回答态/排队语境边界、去向不同回执识别', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));
  const grp = O.outsideTargetMeta({ outside: { title: '跨团队联调群', chat_type: 'group', can_reply_external: true } });

  // 关闭时保持默认占位
  assert.equal(
    O.outsideReplyPlaceholder(grp, false, { running: false, desktop: true, fallback: '默认占位' }),
    '默认占位',
  );
  // 等待回答锁定时保持「写你的回答」不被覆盖
  assert.equal(
    O.outsideReplyPlaceholder(grp, true, { running: false, desktop: true, fallback: '写你的回答', lockedForAnswer: true }),
    '写你的回答',
  );
  // 在跑态不误断“补充到当前轮”，写明去向不同排在后面单独跑
  const runPh = O.outsideReplyPlaceholder(grp, true, { running: true, desktop: true, fallback: '默认' });
  assert.match(runPh, /去向不同将排在后面单独跑/u);
  assert.doesNotMatch(runPh, /本轮完成后将发回/u);
  // 先聊别的 / 排队上下文前缀与发回目标拼接，不整句抹掉上下文
  const asidePh = O.outsideReplyPlaceholder(grp, true, {
    running: false,
    desktop: true,
    fallback: '先聊别的（将排在问题卡后面）',
    contextPrefix: '先聊别的（排在问题卡后面）',
  });
  assert.match(asidePh, /先聊别的（排在问题卡后面）.*跨团队联调群/u);

  // 后端“没有并进去”回执识别
  const apartMsg = '在做的任务 #12 的回复会发回原会话，这条只留在网页，没有并进去，排在它后面单独执行';
  assert.equal(O.apartReceiptNotice('say', apartMsg), apartMsg);
  assert.equal(O.apartReceiptNotice('say', '已作为补充交给在做的任务 #12'), '');
  assert.equal(O.apartReceiptNotice('stop', apartMsg), '', '非 say 操作不触发补充转排队提示');

  // 载荷构造与跨话题复位
  assert.deepEqual(O.buildSayReplyExternal(false), {});
  assert.deepEqual(O.buildSayReplyExternal(true), { reply_external: true });
  assert.equal(O.nextReplyExternalOnTopicChange('t_ext_1', 't_ext_1', true), true);
  assert.equal(O.nextReplyExternalOnTopicChange('t_ext_1', 't_ext_2', true), false);
});

test('pendingOps 与 failedSay 真实载荷往返：reply_external 在待发/刷新恢复/跨设备还原与重发全链路不丢不串', async () => {
  const P = await import(resolve(root, 'client/src/data/pendingOps.ts'));
  const FS = await import(resolve(root, 'client/src/cv/failedSay.ts'));
  const R = await import(resolve(root, 'client/src/cv/recallState.ts'));

  // 1. pendingOps: OutboxRequest -> PendingIntent -> PendingOp -> Pending -> OutboxRequest 全往返
  const reqExt = { op_id: 'op-ext-1', kind: 'say', topic_key: 't_ext', payload: { text: '同步给外群', reply_external: true } };
  const intentExt = P.buildIntentFromOutbox(reqExt, { baseSeq: 2 });
  assert.equal(intentExt.type, 'say');
  assert.equal(intentExt.replyExternal, true);
  const opExt = {
    opId: 'op-ext-1',
    kind: 'say',
    outboxKind: 'say',
    topicKey: 't_ext',
    viewKey: 't_ext',
    phase: 'failed',
    message: '网关超时',
    error: '网关超时',
    createdAt: 1000,
    updatedAt: 1000,
    settled: true,
    intent: intentExt,
  };
  const pendingExt = P.opToPending(opExt);
  assert.equal(pendingExt.replyExternal, true);
  const wireExt = P.toOutboxRequest(opExt);
  assert.equal(wireExt.payload.reply_external, true);

  const reqWeb = { op_id: 'op-web-1', kind: 'say', topic_key: 't_ext', payload: { text: '仅留网页' } };
  const intentWeb = P.buildIntentFromOutbox(reqWeb, { baseSeq: 2 });
  assert.equal(intentWeb.replyExternal, undefined);
  const wireWeb = P.toOutboxRequest({ ...opExt, opId: 'op-web-1', intent: intentWeb });
  assert.equal('reply_external' in wireWeb.payload, false);

  // 2. failedSay.pendingFromOutbox：跨设备从发件箱还原不丢 reply_external
  const fromRow = FS.pendingFromOutbox({
    seq: 1,
    op_id: 'op-remote-ext',
    kind: 'say',
    topic_key: 't_ext',
    project_key: null,
    payload: { text: '远程设备外发失败', reply_external: true },
    state: 'failed',
    message: '插件离线',
    created_at: '2026-12-17T12:00:00.000Z',
  });
  assert.equal(fromRow.replyExternal, true);

  // 3. buildResendPlan：重发保留原 replyExternal，未开启时不带键
  const ctx = {
    viewTopicKey: 't_ext',
    inRoom: false,
    roomLead: false,
    running: false,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: true,
  };
  const planExt = R.buildResendPlan(fromRow, ctx);
  assert.equal(planExt.replyExternal, true);
  assert.equal(planExt.payload.reply_external, true);

  const planWeb = R.buildResendPlan({ id: 'op-2', text: '仅留网页的跟进', at: 1000, baseSeq: 1, phase: 'failed' }, ctx);
  assert.equal(planWeb.replyExternal, undefined);
  assert.equal('reply_external' in planWeb.payload, false);
});

test('乐观层守卫（opTrack / pendingOps）：禁止对外部话题叠加 topic_move，旧版无 topic_autonomy 权限不叠加托管', async () => {
  const OT = await import(resolve(root, 'client/src/cv/opTrack.ts'));
  const P = await import(resolve(root, 'client/src/data/pendingOps.ts'));

  const extV95 = {
    key: 't_v95',
    kind: 'topic',
    number: 88,
    title: '旧版外群',
    project_key: '',
    outside: { title: '老外群' },
    ops: V95_OUTSIDE_OPS,
    updated_at: 1000,
  };
  const extV106Open = {
    key: 't_v106',
    kind: 'topic',
    number: 89,
    title: '外部可托',
    project_key: '',
    outside: { title: '私聊', chat_type: 'p2p', can_reply_external: true },
    ops: V106_OUTSIDE_OPS,
    updated_at: 1001,
  };
  const extV106Sys = {
    ...extV106Open,
    key: 't_v106_sys',
    effective_autonomy: { level: '', from: 'system', explicit: false, why: '直答话题不自动推进', project_id: '', words: '直答话题不自动推进' },
  };

  // opTrack.optimisticTopic（参数顺序为 body, topic, now）
  assert.equal(OT.optimisticTopic({ kind: 'topic_move', payload: { project_key: 'p1' } }, extV106Open, 2000), null, '外部话题禁止乐观叠加 topic_move');
  assert.equal(OT.optimisticTopic({ kind: 'topic_autonomy', payload: { mode: 'manual' } }, extV95, 2000), null, '旧版无 topic_autonomy 权限禁止乐观叠加');
  assert.equal(OT.optimisticTopic({ kind: 'topic_autonomy', payload: { mode: 'manual' } }, extV106Sys, 2000), null, '系统排除直答话题禁止乐观叠加');
  assert.equal(OT.optimisticTopic({ kind: 'topic_autonomy', payload: { mode: 'manual' } }, extV106Open, 2000)?.autonomy, 'manual', 'ops 放开且非系统排除时允许乐观叠加');

  // pendingOps.overlaySnapshot
  const snap = { synced_at: '2026-12-17T12:00:00Z', butler_key: 'b1', projects: [], topics: [extV95, extV106Open, extV106Sys], questions: [] };
  const mkOp = (opId, topicKey, intent) => ({
    opId,
    kind: intent.type,
    outboxKind: intent.type,
    topicKey,
    phase: 'waiting',
    message: '',
    createdAt: 2000,
    updatedAt: 2000,
    settled: false,
    intent,
  });
  const overlaid = P.overlaySnapshot(snap, [
    mkOp('om1', extV106Open.key, { type: 'topic_move', projectKey: 'p1' }),
    mkOp('oa1', extV95.key, { type: 'topic_autonomy', mode: 'manual' }),
    mkOp('oa2', extV106Sys.key, { type: 'topic_autonomy', mode: 'manual' }),
    mkOp('oa3', extV106Open.key, { type: 'topic_autonomy', mode: 'light' }),
  ], 2500);
  assert.equal(overlaid.topics.find((t) => t.key === extV106Open.key).project_key, '', 'overlaySnapshot 拦住外部话题 topic_move');
  assert.equal(overlaid.topics.find((t) => t.key === extV95.key).autonomy, undefined, 'overlaySnapshot 拦住旧版外部话题 topic_autonomy');
  assert.equal(overlaid.topics.find((t) => t.key === extV106Sys.key).autonomy, undefined, 'overlaySnapshot 拦住系统排除直答话题');
  assert.equal(overlaid.topics.find((t) => t.key === extV106Open.key).autonomy, 'light', 'overlaySnapshot 放行合规 topic_autonomy');
});

test('多人协作候选与全部动态发话对象均排除外部直答话题', async () => {
  const C = await import(resolve(root, 'client/src/cv/collab.ts'));
  const TS = await import(resolve(root, 'client/src/cv/topicSelectors.ts'));
  const actSrc = fs.readFileSync(resolve(root, 'client/src/cv/ActivityTargetBar.tsx'), 'utf8');
  const { outputText } = ts.transpileModule(actSrc, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  });
  const actMod = { exports: {} };
  const stubs = {
    react: { default: {}, useCallback: (f) => f, useMemo: (f) => f(), useState: (v) => [v, () => {}] },
    'lucide-react': { Check: () => null, ChevronDown: () => null },
    '@/components/ui/popover': { Popover: () => null, PopoverContent: () => null, PopoverTrigger: () => null },
    '@/components/ui/portal': { RouteCloseGuard: () => null },
    './room': { leadName: (p) => `${p.title}负责人` },
    './collab': { mentionInfo: C.mentionInfo },
    './RoleAvatar': { RoleAvatar: () => null, TopicBadge: () => null },
    './topicSelectors': { selectProjectStatus: TS.selectProjectStatus },
  };
  new Function('require', 'module', 'exports', outputText)((id) => {
    if (id in stubs) return stubs[id];
    throw new Error(`未提供 stub 的依赖：${id}`);
  }, actMod, actMod.exports);
  const A = actMod.exports;

  const snap = {
    butler_key: 'butler_1',
    projects: [],
    topics: [
      { key: 'butler_1', kind: 'butler', title: '管家', updated_at: 100 },
      { key: 't_plain', kind: 'topic', number: 101, title: '普通私聊', state: '在做', updated_at: 200 },
      { key: 't_ext', kind: 'topic', number: 102, title: '外部直答', outside: { title: '外群', chat_type: 'group' }, ops: V106_OUTSIDE_OPS, state: '在做', updated_at: 300 },
    ],
  };
  const cands = C.candidates(snap);
  assert.ok(cands.some((x) => x.key === 't_plain'));
  assert.equal(cands.some((x) => x.key === 't_ext'), false, '外部直答话题不进入 @ 协作候选');

  const actOpts = A.buildActivityTargetOptions(snap, 'butler_1');
  assert.ok(actOpts.all.some((x) => x.key === 't_plain'));
  assert.equal(actOpts.all.some((x) => x.key === 't_ext'), false, '外部直答话题不进入全部动态发话对象列表');
  assert.equal(actOpts.quick.some((x) => x.key === 't_ext'), false, '外部直答话题不进入全部动态快捷芯片');
});

test('等回答锁态重试强制带 delivery: queue 保留原去向，并统一悬停提示', async () => {
  const R = await import(resolve(root, 'client/src/cv/recallState.ts'));
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));

  const lockedCtx = {
    viewTopicKey: 't_ext_wait',
    inRoom: false,
    roomLead: false,
    running: false,
    stopping: false,
    queuedNow: false,
    queuedJobsCount: 0,
    canQueueSend: false,
    forceQueue: true,
  };

  // 原本只留网页的失败草稿：锁态重试必须排在问题后面、不误当回答，且绝不带 reply_external
  const webPlan = R.buildResendPlan(
    { id: 'op-web-fail', text: '仅留网页的内部排查备注', at: 1000, baseSeq: 1, phase: 'failed' },
    lockedCtx,
  );
  assert.equal(webPlan.delivery, 'queue');
  assert.equal(webPlan.mode, 'queue');
  assert.equal(webPlan.payload.delivery, 'queue');
  assert.equal('reply_external' in webPlan.payload, false);

  // 原本开启外发的失败草稿：锁态重试同样排在问题后面，并保留 reply_external: true
  const extPlan = R.buildResendPlan(
    { id: 'op-ext-fail', text: '结论同步给对方', at: 1001, baseSeq: 1, phase: 'failed', replyExternal: true },
    lockedCtx,
  );
  assert.equal(extPlan.delivery, 'queue');
  assert.equal(extPlan.mode, 'queue');
  assert.equal(extPlan.payload.delivery, 'queue');
  assert.equal(extPlan.payload.reply_external, true);
  assert.equal(extPlan.replyExternal, true);

  // 指向其他话题的失败消息不受本话题锁态强排队影响
  const otherPlan = R.buildResendPlan(
    { id: 'op-other', text: '发给别的话题', at: 1002, baseSeq: 1, phase: 'failed', targetTopicKey: 't_other' },
    lockedCtx,
  );
  assert.equal(otherPlan.delivery, undefined);
  assert.equal(otherPlan.mode, 'new');

  // 统一悬停提示文案：等回答锁态写明「排在问题后面」
  const meta = O.outsideTargetMeta({ outside: { title: '跨团队联调群', chat_type: 'group', can_reply_external: true } });
  assert.equal(
    O.outsideResendTitle('按新一轮发送', meta, { replyExternal: true, waitingQueue: true }),
    '排在问题后面发送（回复完成后将发回外部群「跨团队联调群」）',
  );
  assert.equal(
    O.outsideResendTitle('按新一轮发送', meta, { replyExternal: false, waitingQueue: true }),
    '排在问题后面发送',
  );
  assert.equal(
    O.outsideResendTitle('按新一轮发送', meta, { replyExternal: true, waitingQueue: false }),
    '按新一轮发送（回复完成后将发回外部群「跨团队联调群」）',
  );
});

test('锁态复位外发开关与放回输入框三态轻提示', async () => {
  const O = await import(resolve(root, 'client/src/cv/outsideReply.ts'));
  assert.equal(O.nextReplyExternalState({ prevTopicKey: 't1', nextTopicKey: 't1', current: true, lockedForAnswer: false }), true);
  assert.equal(O.nextReplyExternalState({ prevTopicKey: 't1', nextTopicKey: 't1', current: true, lockedForAnswer: true }), false, '进入等回答锁态即刻复位外发开关');
  assert.equal(O.nextReplyExternalState({ prevTopicKey: 't1', nextTopicKey: 't2', current: true, lockedForAnswer: false }), false, '切换话题复位外发开关');

  const meta = O.outsideTargetMeta({ outside: { title: '李明', chat_type: 'p2p', can_reply_external: true } });
  const noticeOff = O.outsideRestoreNotice(meta, { switchEnabled: false, lockedForAnswer: false });
  assert.ok(noticeOff.includes('外部私聊「李明」') && noticeOff.includes('开关已保持关闭') && noticeOff.includes('如需外发请重新打开'));

  const noticeOn = O.outsideRestoreNotice(meta, { switchEnabled: true, lockedForAnswer: false });
  assert.ok(noticeOn.includes('外部私聊「李明」') && noticeOn.includes('仍为开启状态') && !noticeOn.includes('已保持关闭'));

  const noticeLocked = O.outsideRestoreNotice(meta, { switchEnabled: false, lockedForAnswer: true });
  assert.ok(noticeLocked.includes('外部私聊「李明」') && noticeLocked.includes('正在等待回答') && noticeLocked.includes('跟提问那一轮') && !noticeLocked.includes('重新打开'));
});

test('排队气泡去向识别：乐观排队项、已入队任务与回退本页记录均准确识别 reply_external', async () => {
  const Q = await import(resolve(root, 'client/src/cv/queuedState.ts'));

  // 1. 乐观排队项
  assert.equal(
    Q.isQueuedEntryReplyExternal(
      { kind: 'pending', key: 'ob-p1', index: 0, pending: { id: 'p1', text: '排队外发', at: 1000, baseSeq: 1, delivery: 'queue', replyExternal: true } },
      [],
    ),
    true,
  );
  assert.equal(
    Q.isQueuedEntryReplyExternal(
      { kind: 'pending', key: 'ob-p2', index: 0, pending: { id: 'p2', text: '排队仅留网页', at: 1001, baseSeq: 1, delivery: 'queue' } },
      [],
    ),
    false,
  );

  // 2. 服务端已入队任务通过 outbox.payload.reply_external 识别（真实 message_id 前缀为 web-）
  const jobExt = { kind: 'job', key: Q.pendingMessageId('op-q-ext'), index: 0, job: { job_id: 'j1', message_id: Q.pendingMessageId('op-q-ext'), text: '发回群里', created_at: 1000 } };
  const jobWeb = { kind: 'job', key: Q.pendingMessageId('op-q-web'), index: 1, job: { job_id: 'j2', message_id: Q.pendingMessageId('op-q-web'), text: '仅留网页', created_at: 1001 } };
  const outbox = [
    { op_id: 'op-q-ext', kind: 'say', payload: { text: '发回群里', delivery: 'queue', reply_external: true } },
    { op_id: 'op-q-web', kind: 'say', payload: { text: '仅留网页', delivery: 'queue' } },
  ];
  assert.equal(Q.isQueuedEntryReplyExternal(jobExt, outbox), true);
  assert.equal(Q.isQueuedEntryReplyExternal(jobWeb, outbox), false);

  // 3. outbox 截断时回退本页 pending 仍可识别
  assert.equal(
    Q.isQueuedEntryReplyExternal(jobExt, [], [{ id: 'op-q-ext', replyExternal: true }]),
    true,
  );
});
