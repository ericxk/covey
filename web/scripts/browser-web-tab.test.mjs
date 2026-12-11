// 内置网页签前端核心逻辑单测（方案 A：四态、双通道协议、坐标/键盘映射、后台预览不抢焦、手机二级全屏与 ?tab=browser）。
// 跑：npm run test:browser-tab
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import * as BM from '../client/src/cv/browserModel.ts';
import * as WT from '../client/src/cv/workTabs.ts';
import * as SL from '../client/src/cv/splitLayout.ts';
import { hidePhoneTabs, motionOf } from '../client/src/cv/pageMotion.ts';
import { pullPlan } from '../client/src/cv/opTrack.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CLIENT_SRC = path.resolve(HERE, '..', 'client', 'src');
const readClient = (rel) => fs.readFileSync(path.join(CLIENT_SRC, rel), 'utf8');

test('browserModel：能力检测、?tab=browser 识别剥离与网址拆解规范化', () => {
  assert.equal(BM.isBrowserSupported(['say', 'browser_op'], 93), true);
  assert.equal(BM.isBrowserSupported(['say'], 94), false, '显式 ops 不含 browser_op 时以 ops 为准');
  assert.equal(BM.isBrowserSupported(undefined, 94), true);
  assert.equal(BM.isBrowserSupported(undefined, 93), false);

  assert.equal(BM.hasBrowserTabQuery('?tab=browser'), true);
  assert.equal(BM.hasBrowserTabQuery('?seq=12&tab=browser'), true);
  assert.equal(BM.hasBrowserTabQuery('?tab=note'), false);
  assert.equal(BM.stripBrowserTabQuery('?tab=browser'), '');
  assert.equal(BM.stripBrowserTabQuery('?seq=12&tab=browser&rail=files'), '?seq=12&rail=files');

  const parts = BM.splitBrowserUrl('https://docs.feishu.cn/docx/abc?from=1#h2');
  assert.equal(parts.empty, false);
  assert.equal(parts.secure, true);
  assert.equal(parts.host, 'docs.feishu.cn');
  assert.equal(parts.path, '/docx/abc?from=1#h2');
  assert.equal(BM.splitBrowserUrl('about:blank').empty, true);

  assert.equal(BM.normalizeNavUrl('example.com/a'), 'https://example.com/a');
  assert.equal(BM.normalizeNavUrl('http://127.0.0.1:8080/x'), 'http://127.0.0.1:8080/x');
  assert.equal(BM.normalizeNavUrl('javascript:alert(1)'), null);
  assert.equal(BM.normalizeNavUrl('   '), null);
});

test('browserModel：四态驾驶带文案与锁定判定符合方案 A（watching 不展驾驶带）', () => {
  const watching = BM.describeBrowserControl('watching', 'T12', null);
  assert.equal(watching.showDriveStrip, false);
  assert.equal(watching.lockedForHuman, false);

  const agent = BM.describeBrowserControl('agent', 'T12', null, { title: '登录页' });
  assert.equal(agent.showDriveStrip, true);
  assert.equal(agent.lockedForHuman, true);
  assert.match(agent.title, /T12 正在操作/u);

  const handoff = BM.describeBrowserControl('need_human', 'T12', { id: 'r1', kind: 'handoff', reason: '需要扫码登录' });
  assert.equal(handoff.showDriveStrip, true);
  assert.equal(handoff.lockedForHuman, false);
  assert.equal(handoff.isConfirm, false);
  assert.equal(handoff.title, '请你接手');
  assert.match(handoff.detail, /需要扫码登录/u);

  const confirm = BM.describeBrowserControl('need_human', 'T12', { id: 'r2', kind: 'confirm', reason: '确认提交审批' });
  assert.equal(confirm.isConfirm, true);
  assert.equal(confirm.title, '请你确认');

  const humanIdle = BM.describeBrowserControl('human', 'T12', null, { warned: true, returnsIn: 24 });
  assert.equal(humanIdle.showDriveStrip, true);
  assert.equal(humanIdle.title, '你在操作');
  assert.match(humanIdle.detail, /24 秒/u);
});

test('browserModel：直连二进制 JPEG 帧解析、contain 留白坐标映射与键盘/IME 映射', () => {
  // 构造合法 'F' + seq(42) + w(1280) + h(800) + payload
  const buf = new ArrayBuffer(13);
  const view = new DataView(buf);
  view.setUint8(0, 0x46);
  view.setUint32(1, 42, false);
  view.setUint16(5, 1280, false);
  view.setUint16(7, 800, false);
  view.setUint8(9, 0xff);
  view.setUint8(10, 0xd8);
  view.setUint8(11, 0xff);
  view.setUint8(12, 0xd9);
  const frame = BM.parseLiveFramePacket(buf);
  assert.ok(frame);
  assert.equal(frame.seq, 42);
  assert.equal(frame.w, 1280);
  assert.equal(frame.h, 800);
  assert.equal(frame.jpeg.byteLength, 4);

  // 非法魔数或截断帧返回 null
  view.setUint8(0, 0x47);
  assert.equal(BM.parseLiveFramePacket(buf), null);
  assert.equal(BM.parseLiveFramePacket(new ArrayBuffer(5)), null);

  // 宽容器左右留白（box 1000×500，page 1280×800 -> drawW=800, drawH=500, offsetX=100）
  const wideBox = { left: 0, top: 0, width: 1000, height: 500 };
  const leftMargin = BM.mapClientPointToBrowserCss(50, 250, wideBox, { w: 1280, h: 800 });
  assert.equal(leftMargin.inside, false);
  const center = BM.mapClientPointToBrowserCss(500, 250, wideBox, { w: 1280, h: 800 });
  assert.equal(center.inside, true);
  assert.equal(center.x, 640);
  assert.equal(center.y, 400);

  // 高容器上下留白（手机 390×600，page 1280×800 -> drawW=390, drawH=243.75, offsetY=178.125）
  const phoneBox = { left: 0, top: 50, width: 390, height: 600 };
  const phoneCenter = BM.mapClientPointToBrowserCss(195, 50 + 300, phoneBox, { w: 1280, h: 800 });
  assert.equal(phoneCenter.inside, true);
  assert.equal(phoneCenter.x, 640);
  assert.equal(phoneCenter.y, 400);

  // 键盘事件与中文 IME 组字态
  const mkKey = (extra) => ({ key: 'a', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...extra });
  assert.equal(BM.mapKeyboardEventToBrowserInput(mkKey({ isComposing: true })), null);
  assert.equal(BM.mapKeyboardEventToBrowserInput(mkKey({ keyCode: 229, key: 'Process' })), null);
  assert.deepEqual(BM.mapKeyboardEventToBrowserInput(mkKey({ key: 'c', metaKey: true })), { kind: 'copy' });
  assert.deepEqual(BM.mapKeyboardEventToBrowserInput(mkKey({ key: 'v', ctrlKey: true })), { kind: 'paste' });
  assert.deepEqual(BM.mapKeyboardEventToBrowserInput(mkKey({ key: 'a', metaKey: true })), { kind: 'cmd', name: 'selectAll' });
  assert.deepEqual(BM.mapKeyboardEventToBrowserInput(mkKey({ key: 'z', metaKey: true, shiftKey: true })), { kind: 'cmd', name: 'redo' });
  assert.deepEqual(BM.mapKeyboardEventToBrowserInput(mkKey({ key: 'Enter' })), { kind: 'key', key: 'Enter' });
});

test('browserModel：令牌选取、Esc 接管守卫、交给话题格式与后台新会话识别', () => {
  const consumed = new Set(['old-t']);
  assert.equal(BM.pickUsableTicket({
    renewedTicket: 'renew-t',
    renewedExpiresAt: 2000,
    sessionTicket: 'sess-t',
    sessionExpiresAt: 2000,
    consumedTickets: consumed,
    nowSec: 1000,
  }), 'renew-t');
  assert.equal(BM.pickUsableTicket({
    renewedTicket: 'old-t',
    renewedExpiresAt: 2000,
    sessionTicket: 'sess-t',
    sessionExpiresAt: 1001,
    consumedTickets: consumed,
    nowSec: 1000,
  }), null, '已消耗或临期令牌不可复用');

  assert.equal(BM.shouldEscTakeover({ control: 'agent', hasOpenPopover: false, editing: false, composing: false, inModal: false }), true);
  assert.equal(BM.shouldEscTakeover({ control: 'need_human', hasOpenPopover: false, editing: false, composing: false, inModal: false }), true);
  assert.equal(BM.shouldEscTakeover({ control: 'watching', hasOpenPopover: false, editing: false, composing: false, inModal: false }), false);
  assert.equal(BM.shouldEscTakeover({ control: 'human', hasOpenPopover: false, editing: false, composing: false, inModal: false }), false);
  assert.equal(BM.shouldEscTakeover({ control: 'agent', hasOpenPopover: true, editing: false, composing: false, inModal: false }), false);
  assert.equal(BM.shouldEscTakeover({ control: 'agent', hasOpenPopover: false, editing: true, composing: false, inModal: false }), false);

  const pageTxt = BM.formatBrowserHandoverText({ kind: 'page', title: '审批单', url: 'https://a.example/p/1' });
  assert.match(pageTxt, /审批单/u);
  assert.match(pageTxt, /https:\/\/a\.example\/p\/1/u);
  const selTxt = BM.formatBrowserHandoverText({ kind: 'selection', title: '审批单', url: 'https://a.example/p/1', selection: '第一行\n第二行' });
  assert.match(selTxt, /> 第一行\n> 第二行/u);
  assert.equal(BM.formatBrowserHandoverText({ kind: 'selection', title: '审批单', url: '', selection: '   ' }), '');

  const fresh = BM.diffNewBackgroundSessions(new Set(['t1']), [
    { topic_key: 't1', url: '', title: '', control: 'watching', drive: 'free', requests: [], request: null, warned: false, returns_in: null, ticket: '', ticket_expires_at: 0, viewers: 0, watched: false, frame: null },
    { topic_key: 't2', url: 'https://b.example', title: 'B', control: 'agent', drive: 'harness', requests: [], request: null, warned: false, returns_in: null, ticket: '', ticket_expires_at: 0, viewers: 0, watched: false, frame: null },
  ]);
  assert.deepEqual(fresh.map((s) => s.topic_key), ['t2']);
});

test('workTabs & splitLayout：后台预览签绝不抢左格焦点、点击小地球右侧打开与失效绑定剪枝', () => {
  // 1. 后台新网页会话：单屏 1440px 正在看话题 t1 -> 右侧劈出预览签，焦点牢牢留在左侧 g1！
  const t1 = WT.makeWorkTab('topic', 't1', { title: '主话题' });
  const s0 = SL.createInitialPaneLayout(t1);
  const bt1 = WT.makeWorkTab('browser', 't1', {
    preview: true,
    title: '文档页',
    browser: { url: 'https://docs.example/a', controlMode: 'cua', boundTopicKey: 't1', control: 'agent', connTier: 'live' },
  });
  const s1 = SL.openBackgroundBrowserPreviewPure(s0, bt1, { viewportWidth: 1440 });
  assert.equal(SL.leavesOf(s1.root).length, 2, '宽屏单格下应自动在右侧开出网页预览格');
  assert.equal(s1.focusedGroupId, 'g1', '后台网页预览签绝不能抢左侧对话焦点');
  const rightLeaf = SL.leavesOf(s1.root).find((l) => l.id !== 'g1');
  assert.ok(rightLeaf);
  assert.equal(rightLeaf.activeTabId, 'browser:t1');
  assert.equal(rightLeaf.tabs[0].preview, true);

  // 2. 多格已有网页签时，第二个后台网页签复用右侧预览位，焦点仍在左侧 g1
  const bt2 = WT.makeWorkTab('browser', 't2', {
    preview: true,
    title: '审批页',
    browser: { url: 'https://approve.example', controlMode: 'cua', boundTopicKey: 't2', control: 'agent' },
  });
  const s2 = SL.openBackgroundBrowserPreviewPure(s1, bt2, { viewportWidth: 1440 });
  assert.equal(SL.leavesOf(s2.root).length, 2);
  assert.equal(s2.focusedGroupId, 'g1', '替换右侧后台预览签也不抢左侧焦点');
  const right2 = SL.leavesOf(s2.root).find((l) => l.id !== 'g1');
  assert.equal(right2.activeTabId, 'browser:t2');

  // 3. 窄桌面 (<880px)：后台预览签静默加入当前组标签栏但不切走当前激活签
  const sNarrow = SL.openBackgroundBrowserPreviewPure(s0, bt1, { viewportWidth: 800 });
  assert.equal(SL.leavesOf(sNarrow.root).length, 1);
  assert.equal(SL.leavesOf(sNarrow.root)[0].activeTabId, 'topic:t1');
  assert.equal(SL.leavesOf(sNarrow.root)[0].tabs.some((x) => WT.tabId(x) === 'browser:t1' && x.preview), true);

  // 4. 主动点击侧栏小地球 / ?tab=browser：右侧常驻打开并聚焦
  const sBeside = SL.openBrowserTabBesidePure(s0, bt1, { viewportWidth: 1440 });
  assert.equal(SL.leavesOf(sBeside.root).length, 2);
  assert.notEqual(sBeside.focusedGroupId, 'g1', '主动点小地球时应聚焦右侧网页签');
  const focusedTab = SL.activeTabOf(SL.focusedLeafOf(sBeside));
  assert.equal(focusedTab?.type, 'browser');
  assert.equal(focusedTab?.preview, undefined, '主动点开为常驻签');

  // 5. 元数据持久化序列化与清理失效绑定话题
  const restored = SL.parsePaneLayout(SL.serializePaneLayout(sBeside));
  assert.ok(restored);
  const restoredBrowser = SL.allTabsOf(restored).find((x) => x.type === 'browser');
  assert.equal(restoredBrowser?.browser?.control, 'agent');
  assert.equal(restoredBrowser?.browser?.connTier, 'live');
  assert.equal(restoredBrowser?.browser?.boundTopicKey, 't1');

  const pruned = SL.pruneGroupTabsPure(sBeside, new Set(['other-topic']), new Set(), undefined, true, undefined, new Set());
  assert.equal(SL.allTabsOf(pruned).some((x) => x.type === 'browser'), false, '绑定的话题与会话都已不存在时应剪枝清理');
});

test('pageMotion 与 opTrack：手机 /browser/<key> 隐藏底栏、browser_op 走静默刷新', () => {
  assert.equal(hidePhoneTabs('/browser/t-1'), true, '手机进入内置网页签必须隐藏 58px 底部双标签栏');
  assert.equal(motionOf('/topics/t-1', '/browser/t-1', false, true), 'push');
  assert.equal(motionOf('/browser/t-1', '/topics/t-1', true, true), 'back');

  const watchPlan = pullPlan({ op_id: '1', kind: 'browser_op', topic_key: 't1', payload: { action: 'watch' } });
  assert.deepEqual(watchPlan.all, [{ t: 'browser' }]);
  assert.deepEqual(watchPlan.follow, []);

  const actPlan = pullPlan({ op_id: '2', kind: 'browser_op', topic_key: 't1', payload: { action: 'takeover' } });
  assert.deepEqual(actPlan.all, [{ t: 'browser' }]);
  assert.deepEqual(actPlan.follow, [{ t: 'browser' }]);
});

test('源码架构守卫：缩略帧走鉴权 axios、不混进 recentOps、侧栏小地球与对话接手回响接线完整', () => {
  const pageSrc = readClient('cv/BrowserTabPage.tsx');
  assert.match(pageSrc, /fetchBrowserFrameBlob\(/u, '看进度帧必须走带 CSRF 头的 axios blob 拉取');
  assert.doesNotMatch(pageSrc, /<img[^>]+api\/images/u, '禁止裸 <img src="/api/images/..."> 绕过 CSRF');
  assert.match(pageSrc, /dispatchNoteComposerInsert\(/u, '交给当前话题文字走草稿插入不自动发送');
  assert.match(pageSrc, /addDraftFiles\(/u, '当前画面截图走草稿附件不自动发送');

  const convSrc = readClient('cv/Conversation.tsx');
  assert.match(convSrc, /o\.kind !== 'browser_op'/u, 'browser_op 不得污染话题顶部近期操作提示');

  const sideSrc = readClient('cv/Sidebar.tsx');
  assert.match(sideSrc, /useBrowserTopicControl\(t\.key\)/u, 'TopicRow 必须按单 topicKey 细粒度订阅小地球四态');
  assert.match(sideSrc, /side-topic-browser-/u);

  const tabBarSrc = readClient('cv/PaneTabBar.tsx');
  assert.match(tabBarSrc, /bt-tab-dot/u);
  assert.match(tabBarSrc, /useBrowserTabHeaders/u);

  const topicSrc = readClient('cv/TopicPage.tsx');
  assert.match(topicSrc, /chat-handoff-card/u, 'need_human 时话题页须展示接手回响卡片');
});
