// 桌面端一键右侧并排写作栏单测：
// 1. 单一右侧槽位互斥：与笔记栏、进度栏、右侧分屏/CUA 网页签严格互斥，不误关已有 CUA 分屏；
// 2. 分隔线宽度边界与本机持久化（min/max/占比/左栏保底、损坏存储兜底、窄屏 <960px 与手机端门禁）；
// 3. 来回切换与自动收回底部时草稿与附件零丢失；
// 4. 长文编辑键位与划词引用：Enter 换行、⌘/Ctrl+Enter 发送、IME 守卫、不绑 Esc 关闭且不阻断双击 Esc、光标处插引用；
// 5. 四类对话页接线与样式层硬约束（@layer、零裸 hex、.feed-dock 留在左侧阅读区、零 .composer 裁剪）。
// 跑：npm run test:side-composer
import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import {
  SIDE_COMPOSER_DEFAULT_W,
  SIDE_COMPOSER_MAX_W,
  SIDE_COMPOSER_MIN_CONTAINER_W,
  SIDE_COMPOSER_MIN_LEFT_W,
  SIDE_COMPOSER_MIN_W,
  SIDE_COMPOSER_WIDTH_KEY,
  clampSideComposerWidth,
  formatQuotedSelection,
  insertMarkdownAtCursor,
  parseStoredSideComposerWidth,
  resolveSideComposerGate,
  sideComposerWidthBounds,
} from '../client/src/cv/sideComposer.ts';
import {
  closeSideComposer,
  resetSideComposerStoreForTest,
  resetSideComposerWidth,
  setSideComposerOpen,
  setSideComposerWidth,
  useSideComposerStore,
} from '../client/src/cv/sideComposerStore.ts';
import {
  resetNoteStoreForTest,
  setGlobalNoteRailOpen,
  toggleGlobalNoteRail,
  toggleGlobalRightRail,
  useNoteStore,
} from '../client/src/cv/noteStore.ts';
import {
  closePaneGroup,
  getPaneLayout,
  leavesOf,
  openBrowserTabBeside,
  openTargetBeside,
  paneViewOf,
  setSplitViewport,
} from '../client/src/cv/splitLayout.ts';
import { enterAction, modShiftEnterKey, sideEnterHint, sideQueueEnterHint } from '../client/src/cv/composerText.ts';
import { RECALL_BLOCKING_OVERLAY_SELECTOR } from '../client/src/cv/recallState.ts';
import { resolveRichBlockInsertPos } from '../client/src/cv/richPaste.ts';
import { Schema } from '@tiptap/pm/model';
import { getDraft, setDraft } from '../client/src/lib/composerStore.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const CV = path.join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

function installMockStorage() {
  const map = new Map();
  const storage = {
    get length() {
      return map.size;
    },
    key(i) {
      return [...map.keys()][i] ?? null;
    },
    getItem(k) {
      return map.has(k) ? map.get(k) : null;
    },
    setItem(k, v) {
      map.set(String(k), String(v));
    },
    removeItem(k) {
      map.delete(k);
    },
    clear() {
      map.clear();
    },
  };
  const prevWin = globalThis.window;
  globalThis.window = {
    ...(prevWin ?? {}),
    localStorage: storage,
    setTimeout,
    clearTimeout,
    addEventListener: () => {},
    removeEventListener: () => {},
    location: { protocol: 'http:', host: '127.0.0.1:4173', pathname: '/topics/t-1', search: '', hash: '' },
  };
  return {
    storage,
    restore() {
      if (prevWin === undefined) delete globalThis.window;
      else globalThis.window = prevWin;
    },
  };
}

function collapseSplitsToSingle() {
  for (let i = 0; i < 6; i += 1) {
    const leaves = leavesOf(getPaneLayout().root);
    if (leaves.length <= 1) break;
    closePaneGroup(leaves[leaves.length - 1].id);
  }
}

let restoreWin = null;

afterEach(() => {
  if (restoreWin) {
    restoreWin();
    restoreWin = null;
  }
  resetNoteStoreForTest();
  collapseSplitsToSingle();
  setSplitViewport(1440, 1176);
  resetSideComposerStoreForTest(SIDE_COMPOSER_DEFAULT_W);
});

test('1. 分隔线宽度边界与本机持久化：满足最小/最大/占比/左侧保底，越界与脏数据安全兜底', () => {
  const env = installMockStorage();
  restoreWin = env.restore;

  // 1176px 对话区（1440px 展开侧栏）：允许宽 340..658（56% 占比=658，左栏保底 1176-460=716）
  const b1176 = sideComposerWidthBounds(1176);
  assert.equal(b1176.min, SIDE_COMPOSER_MIN_W);
  assert.equal(b1176.max, Math.min(SIDE_COMPOSER_MAX_W, Math.floor(1176 * 0.56), 1176 - SIDE_COMPOSER_MIN_LEFT_W));
  assert.equal(clampSideComposerWidth(120, 1176), SIDE_COMPOSER_MIN_W, '过窄须夹紧到最小宽度');
  assert.equal(clampSideComposerWidth(999, 1176), b1176.max, '过宽须受最大占比与左栏保底限制');
  assert.equal(clampSideComposerWidth(Number.NaN, 1176), SIDE_COMPOSER_DEFAULT_W, '非法数回退默认宽度');

  // 1600px 超宽容器：受绝对上限 720px 限制
  assert.equal(clampSideComposerWidth(1000, 1600), SIDE_COMPOSER_MAX_W);

  // 960px 门槛容器：左栏至少 460px，因此右栏上限 500px
  const b960 = sideComposerWidthBounds(SIDE_COMPOSER_MIN_CONTAINER_W);
  assert.equal(b960.max, SIDE_COMPOSER_MIN_CONTAINER_W - SIDE_COMPOSER_MIN_LEFT_W);

  // 持久化读写与脏值兜底
  const saved = setSideComposerWidth(540, { containerWidth: 1176, persist: true });
  assert.equal(saved, 540);
  assert.equal(env.storage.getItem(SIDE_COMPOSER_WIDTH_KEY), '540');
  assert.equal(useSideComposerStore.getState().widthPx, 540);

  // 拖动过程 persist=false 只更新内存不写盘
  setSideComposerWidth(580, { containerWidth: 1176, persist: false });
  assert.equal(useSideComposerStore.getState().widthPx, 580);
  assert.equal(env.storage.getItem(SIDE_COMPOSER_WIDTH_KEY), '540');

  // 双击复位回默认 460px 并写盘
  resetSideComposerWidth(1176);
  assert.equal(useSideComposerStore.getState().widthPx, SIDE_COMPOSER_DEFAULT_W);
  assert.equal(env.storage.getItem(SIDE_COMPOSER_WIDTH_KEY), String(SIDE_COMPOSER_DEFAULT_W));

  // 解析脏数据
  assert.equal(parseStoredSideComposerWidth(null), SIDE_COMPOSER_DEFAULT_W);
  assert.equal(parseStoredSideComposerWidth('abc'), SIDE_COMPOSER_DEFAULT_W);
  assert.equal(parseStoredSideComposerWidth('-20'), SIDE_COMPOSER_DEFAULT_W);
  assert.equal(parseStoredSideComposerWidth('9999'), SIDE_COMPOSER_MAX_W);
  assert.equal(parseStoredSideComposerWidth('100'), SIDE_COMPOSER_MIN_W);
});

test('2. 门禁判定：手机端、窄窗 (<960px)、已有分屏、已有 CUA 网页签均保持底部并给出原因', () => {
  const ok = resolveSideComposerGate({
    desktop: true,
    requestedOpen: true,
    paneView: 'single',
    hasRightSplit: false,
    hasBrowserSplit: false,
    containerWidth: 1176,
  });
  assert.deepEqual(ok, {
    allowed: true,
    effectiveOpen: true,
    shouldAutoClose: false,
    blockedBy: null,
    reason: '',
  });

  const phone = resolveSideComposerGate({
    desktop: false,
    requestedOpen: true,
    paneView: 'single',
    hasRightSplit: false,
    hasBrowserSplit: false,
    containerWidth: 390,
  });
  assert.equal(phone.allowed, false);
  assert.equal(phone.effectiveOpen, false);
  assert.equal(phone.blockedBy, 'mobile');
  assert.match(phone.reason, /手机/u);

  const narrow = resolveSideComposerGate({
    desktop: true,
    requestedOpen: true,
    paneView: 'single',
    hasRightSplit: false,
    hasBrowserSplit: false,
    containerWidth: 880,
  });
  assert.equal(narrow.allowed, false);
  assert.equal(narrow.effectiveOpen, false);
  assert.equal(narrow.blockedBy, 'narrow');
  assert.match(narrow.reason, /960px/u);

  const cua = resolveSideComposerGate({
    desktop: true,
    requestedOpen: true,
    paneView: 'split',
    hasRightSplit: true,
    hasBrowserSplit: true,
    containerWidth: 1176,
  });
  assert.equal(cua.allowed, false);
  assert.equal(cua.effectiveOpen, false);
  assert.equal(cua.shouldAutoClose, true);
  assert.equal(cua.blockedBy, 'cua');
  assert.match(cua.reason, /网页签|分屏/u);

  const split = resolveSideComposerGate({
    desktop: true,
    requestedOpen: true,
    paneView: 'split',
    hasRightSplit: true,
    hasBrowserSplit: false,
    containerWidth: 1176,
  });
  assert.equal(split.allowed, false);
  assert.equal(split.shouldAutoClose, true);
  assert.equal(split.blockedBy, 'split');
  assert.match(split.reason, /分屏/u);

  const ro = resolveSideComposerGate({
    desktop: true,
    requestedOpen: true,
    paneView: 'single',
    hasRightSplit: false,
    hasBrowserSplit: false,
    containerWidth: 1176,
    readonly: true,
  });
  assert.equal(ro.allowed, false);
  assert.equal(ro.blockedBy, 'readonly');
});

test('3. 单一右侧槽位严格互斥：与笔记栏、进度栏、CUA/分屏互锁，且不关闭用户已有 CUA 分屏、不丢草稿', () => {
  const env = installMockStorage();
  restoreWin = env.restore;
  setSplitViewport(1440, 1176);

  const topicKey = 't-side-demo';
  const draftText = '第一段分析结论\n\n第二段补充细节';
  setDraft(topicKey, draftText);
  const attStorageKey = `covey.atts.${topicKey}`;
  const seededAtts = JSON.stringify([
    { key: 'att-1', name: '设计稿.png', mime: 'image/png', size: 2048, image: true, phase: 'done', progress: 1, at: Date.now(), file: { id: 'f-demo-1', name: '设计稿.png', mime: 'image/png', size: 2048 } },
  ]);
  env.storage.setItem(attStorageKey, seededAtts);
  const assertAttachmentsIntact = (msg) => {
    const raw = env.storage.getItem(attStorageKey);
    const parsed = raw ? JSON.parse(raw) : [];
    assert.equal(parsed.length, 1, `${msg}：附件数量须保持不变`);
    assert.equal(parsed[0]?.file?.id, 'f-demo-1', `${msg}：原附件 id 须完整保留`);
  };

  // 3.1 先开笔记栏，再开右侧写作栏 -> 笔记栏自动收起，草稿与附件无损
  toggleGlobalNoteRail({ scope: 'topic', key: topicKey, topicKey });
  assert.equal(useNoteStore.getState().globalOpen, true);
  assert.equal(useNoteStore.getState().railTab, 'notes');

  assert.equal(setSideComposerOpen(true), true);
  assert.equal(useSideComposerStore.getState().open, true);
  assert.equal(useNoteStore.getState().globalOpen, false, '开启右侧写作栏时必须自动收起笔记栏');
  assert.equal(getDraft(topicKey), draftText, '切换到右侧写作栏时草稿不得丢失');
  assertAttachmentsIntact('切换到右侧写作栏时');

  // 3.2 开着右侧写作栏时点开进度栏 -> 写作栏自动收回底部，草稿与附件无损
  toggleGlobalRightRail({ scope: 'topic', key: topicKey, topicKey }, 'progress');
  assert.equal(useNoteStore.getState().globalOpen, true);
  assert.equal(useNoteStore.getState().railTab, 'progress');
  assert.equal(useSideComposerStore.getState().open, false, '点开进度栏时右侧写作栏必须自动收回底部');
  assert.equal(getDraft(topicKey), draftText, '被动收回底部时草稿不得丢失');
  assertAttachmentsIntact('点开进度栏被动收回底部时');

  // 3.3 开着进度栏时再点右侧写作 -> 进度栏自动收起
  assert.equal(setSideComposerOpen(true), true);
  assert.equal(useNoteStore.getState().globalOpen, false, '开启右侧写作栏时必须自动收起进度栏');
  assert.equal(useSideComposerStore.getState().open, true);

  // 3.4 直接调用 setGlobalNoteRailOpen(true) 同样同步收回写作栏
  setGlobalNoteRailOpen(true, { scope: 'topic', key: topicKey, topicKey }, 'notes');
  assert.equal(useSideComposerStore.getState().open, false);

  // 3.5 再次开启右侧写作后，在右侧打开 CUA 网页签分屏 -> 写作栏自动收回底部，CUA 分屏保持打开
  assert.equal(setSideComposerOpen(true), true);
  assert.equal(useSideComposerStore.getState().open, true);
  openBrowserTabBeside(
    {
      type: 'browser',
      key: topicKey,
      title: 'CUA 网页',
      browser: { url: 'https://example.com', controlMode: 'cua', boundTopicKey: topicKey },
    },
    1440,
  );
  assert.equal(paneViewOf(getPaneLayout(), 1440), 'split', 'CUA 网页签须在右侧分屏正常打开');
  assert.equal(useSideComposerStore.getState().open, false, '右侧打开 CUA 分屏时写作栏必须自动收回底部');
  assert.equal(getDraft(topicKey), draftText, '打开 CUA 分屏收回写作栏后草稿不得丢失');
  assertAttachmentsIntact('打开 CUA 分屏收回写作栏后');

  // 3.6 当右侧已有 CUA 分屏时尝试开启右侧写作 -> 被拒绝，且绝不关闭用户的 CUA 分屏
  const opened = setSideComposerOpen(true);
  assert.equal(opened, false, '右侧已有 CUA 分屏时不得强开右侧写作栏');
  assert.equal(useSideComposerStore.getState().open, false);
  assert.equal(paneViewOf(getPaneLayout(), 1440), 'split', '不得关闭用户正在看的 CUA 分屏');

  // 3.7 关闭分屏回到单窗格，打开普通右侧文档分屏同样触发自动收回
  collapseSplitsToSingle();
  assert.equal(setSideComposerOpen(true), true);
  openTargetBeside({ kind: 'doc', key: `artifact/${topicKey}/j1/report.md` });
  assert.equal(paneViewOf(getPaneLayout(), 1440), 'split');
  assert.equal(useSideComposerStore.getState().open, false, '打开右侧文档分屏时写作栏必须自动收回底部');
  assert.equal(getDraft(topicKey), draftText);
  assertAttachmentsIntact('打开文档分屏收回写作栏后');

  // 手动来回切换不丢草稿与附件
  collapseSplitsToSingle();
  setSideComposerOpen(true);
  closeSideComposer();
  setSideComposerOpen(true);
  assert.equal(getDraft(topicKey), draftText);
  assertAttachmentsIntact('手动来回切换后');
});

test('4. 长文写作按键规则、Esc 不冲突与左侧划词光标处插引用', () => {
  const mk = (extra = {}) => ({
    key: 'Enter',
    shiftKey: false,
    ctrlKey: false,
    metaKey: false,
    altKey: false,
    ...extra,
  });

  // 右侧写作态（sendOnEnter=false, modSend=true）：
  // Enter/Shift+Enter/Alt+Enter 换行，⌘/Ctrl+Enter 发送/补充当前轮，运行中支持排队时 ⌘⇧/Ctrl+Shift+Enter 排到下一轮
  assert.equal(enterAction(mk(), false, false, true), 'break', '右侧写作态纯 Enter 必须换行');
  assert.equal(enterAction(mk({ shiftKey: true }), false, false, true), 'break');
  assert.equal(enterAction(mk({ altKey: true }), false, false, true), 'break');
  assert.equal(enterAction(mk({ metaKey: true }), false, false, true), 'send', '右侧写作态 ⌘+Enter 必须发送');
  assert.equal(enterAction(mk({ ctrlKey: true }), false, false, true), 'send', '右侧写作态 Ctrl+Enter 必须发送');
  assert.equal(enterAction(mk({ metaKey: true, shiftKey: true }), false, false, true), 'break', '非排队态带 Shift 时仍换行');
  assert.equal(enterAction(mk({ metaKey: true }), false, true, true), 'send', '右侧运行态 ⌘+Enter 补充当前轮');
  assert.equal(enterAction(mk({ metaKey: true, shiftKey: true }), false, true, true), 'queue', '右侧运行态 ⌘⇧Enter 排到下一轮');
  assert.equal(enterAction(mk({ ctrlKey: true, shiftKey: true }), false, true, true), 'queue', '右侧运行态 Ctrl+Shift+Enter 排到下一轮');
  assert.equal(enterAction(mk({ metaKey: true, shiftKey: true, altKey: true }), false, true, true), 'break');
  assert.equal(enterAction(mk({ metaKey: true, isComposing: true }), false, true, true), null, 'IME 组字期不拦截');
  assert.equal(enterAction(mk({ keyCode: 229 }), false, true, true), null, 'Safari keyCode 229 不拦截');

  // 放大态与触屏手机（sendOnEnter=false, modSend=false）保持原有全部换行行为
  assert.equal(enterAction(mk({ metaKey: true }), false, true, false), 'break');
  assert.equal(enterAction(mk({ metaKey: true, shiftKey: true }), false, true, false), 'break');
  assert.equal(modShiftEnterKey('MacIntel'), '⌘⇧Enter');
  assert.equal(modShiftEnterKey('Linux x86_64'), 'Ctrl+Shift+Enter');
  assert.equal(sideEnterHint('⌘+Enter'), 'Enter 换行 · ⌘+Enter 发送');
  assert.equal(sideEnterHint('Ctrl+Enter'), 'Enter 换行 · Ctrl+Enter 发送');
  assert.equal(sideQueueEnterHint('⌘+Enter', '⌘⇧Enter'), 'Enter 换行 · ⌘+Enter 补充当前轮 · ⌘⇧Enter 排到下一轮');

  // Esc 保护：双击 Esc 阻断选择器仅包含 .composer.big，不包含 .composer.is-side
  assert.doesNotMatch(RECALL_BLOCKING_OVERLAY_SELECTOR, /is-side/u, '右侧写作栏不得阻断双击 Esc 停并重改');
  const keysSrc = readCv('useComposerKeys.ts');
  assert.match(keysSrc, /if \(!big \|\| !paneFocused\) return undefined;/u, 'Esc 仅关闭放大态，不绑定关闭右侧写作栏');

  // 划词引用格式化与光标处精准插入（开头、中间、末尾，且有选区时先收拢到 to 只插入绝不删选中草稿）
  const q = formatQuotedSelection('\n第一行结论\n第二行依据\n');
  assert.equal(q, '> 第一行结论\n> 第二行依据\n\n');
  assert.equal(formatQuotedSelection('   \n  '), '');

  const mid = insertMarkdownAtCursor('前半段文字后半段文字', 5, 5, q);
  assert.equal(mid.value, '前半段文字\n\n> 第一行结论\n> 第二行依据\n\n后半段文字');
  assert.equal(mid.start, mid.end);
  assert.equal(mid.value.slice(mid.start), '后半段文字', '光标须停在引用块下方空行后');

  const emptyIns = insertMarkdownAtCursor('', 0, 0, q);
  assert.equal(emptyIns.value, '> 第一行结论\n> 第二行依据\n\n');
  assert.equal(emptyIns.start, emptyIns.value.length);

  // 必改 3：写作栏里选中“这段草稿”后插引用，只插入不删除选中文字
  const keepSel = insertMarkdownAtCursor('保留这段草稿不要丢', 2, 6, q);
  assert.equal(keepSel.value, '保留这段草稿\n\n> 第一行结论\n> 第二行依据\n\n不要丢', '存在选区时必须收拢到末尾 to 插入，绝不覆盖已有选中草稿');

  // 建议 7 + 必改 3：真实 ProseMirror Schema 验证不删选区且不劈开代码块、标题、列表
  const testSchema = new Schema({
    nodes: {
      doc: { content: 'block+' },
      paragraph: { group: 'block', content: 'text*' },
      heading: { group: 'block', content: 'text*', attrs: { level: { default: 2 } } },
      codeBlock: { group: 'block', content: 'text*', code: true },
      blockquote: { group: 'block', content: 'block+' },
      bulletList: { group: 'block', content: 'listItem+' },
      listItem: { content: 'paragraph+' },
      text: { inline: true },
    },
  });
  const codeDoc = testSchema.node('doc', null, [
    testSchema.node('codeBlock', null, [testSchema.text('x = 1\ny = 2')]),
    testSchema.node('paragraph', null, [testSchema.text('收尾')]),
  ]);
  const afterCode = codeDoc.child(0).nodeSize;
  assert.equal(resolveRichBlockInsertPos(codeDoc, 3, 7), afterCode, '光标/选区在代码块中间时须插到代码块之后，不劈开代码块');

  const headingDoc = testSchema.node('doc', null, [
    testSchema.node('heading', { level: 2 }, [testSchema.text('一节标题')]),
    testSchema.node('paragraph', null, [testSchema.text('正文')]),
  ]);
  assert.equal(resolveRichBlockInsertPos(headingDoc, 2, 4), headingDoc.child(0).nodeSize, '光标在标题中间时须插到标题之后，不劈开标题');

  const listDoc = testSchema.node('doc', null, [
    testSchema.node('bulletList', null, [
      testSchema.node('listItem', null, [testSchema.node('paragraph', null, [testSchema.text('第一条')])]),
      testSchema.node('listItem', null, [testSchema.node('paragraph', null, [testSchema.text('第二条')])]),
    ]),
  ]);
  assert.equal(resolveRichBlockInsertPos(listDoc, 4, 5), listDoc.child(0).nodeSize, '光标在列表项中间时须插到列表之后，不把引用嵌进列表项');

  const paraDoc = testSchema.node('doc', null, [
    testSchema.node('paragraph', null, [testSchema.text('保留这段草稿不要丢')]),
  ]);
  // 段内偏移 1..10，选中“这段草稿”（from=3, to=7）应收到单点 7
  assert.equal(resolveRichBlockInsertPos(paraDoc, 3, 7), 7, '普通段落内存在选区时须收拢到末尾 to，绝不替换选中文字');
});

test('5. 架构接线与样式层门禁：四对话页共用 Conversation、浮钮留在左栏、CSS 全进层且零裸色/零裁剪', () => {
  // 四个对话页均通过 Conversation 承载
  for (const page of ['TopicPage.tsx', 'ProjectPage.tsx', 'ButlerPage.tsx', 'ActivityPage.tsx']) {
    assert.match(readCv(page), /<Conversation\b/u, `${page} 须通过 Conversation 共享右侧写作栏`);
  }

  // Conversation.tsx：.feed-dock 位于 .conv-main 内部、位于 .conv-side-sash 之前；
  // 划词恢复原「追问这段」走 askSelection，且保留 {readonly ?? <Composer 写法、callback ref 与分屏隐藏切换钮
  const convSrc = readCv('Conversation.tsx');
  const mainPos = convSrc.indexOf('className="conv-main"');
  const dockPos = convSrc.indexOf('className="feed-dock"');
  const sashPos = convSrc.indexOf('className="conv-side-sash"');
  assert.ok(mainPos > 0 && dockPos > mainPos && sashPos > dockPos, '.feed-dock（回到最新）必须留在左侧 .conv-main 阅读区内');
  assert.match(convSrc, /\{readonly \?\? <Composer/u, '须保留 {readonly ?? <Composer 写法以满足 UI 规则校验');
  assert.match(convSrc, /routeOpsRef\.current\.askSelection\(target, fallback\)/u, '划词须保留结构化 askSelection 路径');
  assert.match(convSrc, /bindConvRef/u, '容器宽度观察须经 callback ref 挂接，避免报错重试后失效');
  assert.match(convSrc, /sideGate\.blockedBy !== 'split' && sideGate\.blockedBy !== 'cua'/u, '已有右侧分屏或 CUA 网页签时隐藏切换钮');

  const routeSrc = readCv('useConvRoute.tsx');
  assert.match(routeSrc, /input\.current\.insertAtCursor\(quoted\)/u, '纯文本退路引用须插到当前光标处而非末尾覆盖');
  assert.match(routeSrc, /sidePicks:/u, '右侧态须提供下沉到编辑区下方的 @ 候选槽位');

  // Composer.tsx：发完默认留在右侧；右侧态隐藏底栏重复切换钮与放大钮；运行中排队键与提示同步
  const compSrc = readCv('Composer.tsx');
  const doneBlock = /const done = \(\): void => \{[^}]+\};/u.exec(compSrc)?.[0] ?? '';
  assert.ok(doneBlock.length > 0, 'Composer.tsx 须包含 done 回调');
  assert.doesNotMatch(doneBlock, /onCloseSideWriting|closeSideComposer/u, '发送完成后默认留在右侧写作栏');
  assert.match(compSrc, /modSend \? `排到下一轮（\$\{SIDE_QUEUE_KEY\}）` : `排到下一轮（\$\{QUEUE_KEY\}）`/u, '右侧态排队钮快捷键须独立于发送键');
  assert.match(compSrc, /const sideHintText:\s*string\s*=\s*queueAction\s*\?\s*sideQueueEnterHint\(\)/u, '右侧运行态提示行须按 queueAction 判定双键，与底部态一致，避免自动排队或停止中误标补充当前轮');
  assert.match(compSrc, /sideQueueEnterHint\(\)/u, '右侧运行态提示行须写明补充与排队双键');
  assert.match(compSrc, /\{sideWritingVisible && !sideMode \?/u, '右侧态隐藏底栏重复切换钮，唯一保留顶栏「收到底部」');

  // ConfigBar.tsx：窄写作栏向左舒展避免截字
  const cfgSrc = readCv('ConfigBar.tsx');
  assert.match(cfgSrc, /if \(isSideComp && basePlace\.width < 480\)/u, '窄写作栏须向左舒展换配置弹层防截字');

  // side-composer.css：所有规则须在 @layer 内，零裸 #hex，零 @media，零 .composer 裁剪，
  // 且不含未定义令牌 --ui-r-sm、左栏设 920px 上限并收起 .jr、双击 Esc 提示静态高亮留在栏内
  const cssSrc = readCv('side-composer.css');
  assert.doesNotMatch(cssSrc, /#[0-9a-fA-F]{3,8}\b/u, 'side-composer.css 禁止裸写 #hex 色值');
  assert.doesNotMatch(cssSrc, /--ui-r-sm\b/u, 'side-composer.css 不得使用未定义令牌 --ui-r-sm');
  assert.match(cssSrc, /max-width:\s*min\(100%,\s*920px\)/u, '右侧态左栏正文须限 920px 舒适行宽');
  assert.match(cssSrc, /\.conv-main \.jr\s*\{\s*display:\s*none;/u, '右侧态须收起左侧跳转刻度条 .jr 防压字');
  assert.match(cssSrc, /\.d-comp-dock\.is-side \.hint\.is-armed\s*\{[^}]*position:\s*static;/u, '右侧态双击 Esc 确认提示须静态留在写作栏内部不被裁切');
  const root = postcss.parse(cssSrc);
  root.walkAtRules('media', () => {
    assert.fail('side-composer.css 禁止新增 @media 断点');
  });
  for (const node of root.nodes) {
    if (node.type === 'comment') continue;
    assert.equal(node.type, 'atrule', `顶层节点不得裸露在 @layer 外（发现 ${node.type}）`);
    assert.equal(node.name, 'layer', `顶层仅允许 @layer 块（发现 @${node.name}）`);
  }
  root.walkRules((rule) => {
    const hitsComposer = rule.selectors.some((s) => /\.(?:composer|bar)\b[^,]*$/u.test(s.trim()) && !/textarea|cp-richbox/u.test(s));
    if (!hitsComposer) return;
    rule.walkDecls((d) => {
      if (d.prop === 'overflow' || d.prop === 'overflow-x' || d.prop === 'overflow-y') {
        assert.equal(d.value.trim(), 'visible', `规则 ${rule.selector} 不得在 .composer/.bar 上设 overflow 裁剪`);
      }
      assert.notEqual(d.prop, 'clip-path', `规则 ${rule.selector} 不得设 clip-path`);
    });
  });
});
