// 正文摘录浮钮、精读划词工具条、消息时间去向裁切与正文阅读排版防回归单测
// 跑：npm run test:reading-ux
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import ts from 'typescript';

import {
  clampSelectionCoords,
  isSelectionRectVisible,
} from '../client/src/cv/noteModel.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const CV = path.join(WEB, 'client', 'src', 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

function loadTsxPure(rel, mocks) {
  const src = readCv(rel);
  const transpiled = ts.transpileModule(src, {
    fileName: rel,
    compilerOptions: {
      jsx: ts.JsxEmit.ReactJSX,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  }).outputText;
  const mod = { exports: {} };
  const fakeReq = (spec) => {
    if (Object.hasOwn(mocks, spec)) return mocks[spec];
    if (spec.endsWith('.css')) return {};
    return new Proxy({}, { get: (_t, p) => (p === '__esModule' ? true : () => null) });
  };
  new Function('require', 'module', 'exports', transpiled)(fakeReq, mod, mod.exports);
  return mod.exports;
}

const reactMock = {
  default: { memo: (c) => c, createContext: () => ({ Provider: () => null }) },
  memo: (c) => c,
  useCallback: (f) => f,
  useContext: () => null,
  useEffect: () => {},
  useLayoutEffect: () => {},
  useMemo: (f) => f(),
  useRef: (v) => ({ current: v }),
  useState: (v) => [typeof v === 'function' ? v() : v, () => {}],
};

test('1. 摘录浮钮定位：宽栏仅放段落外侧且与所有字符框零相交，窄栏 515 与手机 390 返回 null 不压字', () => {
  const md = loadTsxPure('Md.tsx', {
    react: reactMock,
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null, Fragment: () => null },
    '@client/src/lib/lru': { Lru: class Lru { get() {} set() {} } },
    './RichBody': { CodeBlock: () => null, RichBody: () => null, MdStreamingCtx: { Provider: () => null } },
  });
  assert.equal(typeof md.computeExcerptFloatPlacement, 'function');
  assert.equal(typeof md.rectsIntersect, 'function');

  // 1440 桌面宽栏（右侧留白 233px）：浮钮落在段落右缘外侧 +8px，且与正文块和字符矩形零相交
  const wide = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 320, right: 1180, bottom: 392, width: 700, height: 72 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [
      { left: 480, top: 320, right: 1178, bottom: 344, width: 698, height: 24 },
      { left: 480, top: 344, right: 1020, bottom: 368, width: 540, height: 24 },
    ],
    isMobile: false,
  });
  assert.ok(wide, '宽栏右侧独立留白足够时应定位出段旁浮钮');
  assert.ok(wide.vpLeft >= 1188, `浮钮左缘须严格落在段落右缘外侧（实际 vpLeft=${wide.vpLeft}）`);
  assert.equal(
    md.rectsIntersect(
      { left: wide.vpLeft, top: wide.vpTop, right: wide.vpRight, bottom: wide.vpBottom, width: 64, height: 24 },
      { left: 480, top: 320, right: 1178, bottom: 344, width: 698, height: 24 },
      0,
    ),
    false,
    '浮钮与正文字符矩形交集必须为零',
  );

  // 515 窄分屏窗格（右侧仅 24px padding，放不下 64px 浮钮）：绝不往段落内部回缩
  const split515 = md.computeExcerptFloatPlacement({
    blockRect: { left: 76, top: 320, right: 543, bottom: 392, width: 467, height: 72 },
    feedRect: { left: 52, top: 56, right: 567, bottom: 820, width: 515, height: 764 },
    feedClientWidth: 515,
    wrapRect: { left: 52, top: 56, right: 567, bottom: 820, width: 515, height: 764 },
    textRects: [{ left: 76, top: 320, right: 540, bottom: 344, width: 464, height: 24 }],
    isMobile: false,
  });
  assert.equal(split515, null, '515 分屏无独立外侧留白时不得显示浮钮');

  // 390 手机（isMobile=true）：永不弹浮钮
  const phone390 = md.computeExcerptFloatPlacement({
    blockRect: { left: 12, top: 320, right: 378, bottom: 420, width: 366, height: 100 },
    feedRect: { left: 0, top: 50, right: 390, bottom: 720, width: 390, height: 670 },
    feedClientWidth: 390,
    wrapRect: { left: 0, top: 50, right: 390, bottom: 720, width: 390, height: 670 },
    textRects: [{ left: 12, top: 320, right: 376, bottom: 345, width: 364, height: 25 }],
    isMobile: true,
  });
  assert.equal(phone390, null, '手机端不得显示压字摘录浮钮');

  // 即使外侧留白够宽，若某字符框溢出到按钮候选区也必须隐藏
  const overflowChar = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 320, right: 1180, bottom: 392, width: 700, height: 72 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [{ left: 1170, top: 320, right: 1210, bottom: 344, width: 40, height: 24 }],
    isMobile: false,
  });
  assert.equal(overflowChar, null, '存在溢出字符与按钮相交时必须放弃显示');

  // 段落滚出视口外时返回 null
  const offscreen = md.computeExcerptFloatPlacement({
    blockRect: { left: 480, top: 10, right: 1180, bottom: 40, width: 700, height: 30 },
    feedRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    feedClientWidth: 1184,
    wrapRect: { left: 248, top: 56, right: 1440, bottom: 820, width: 1192, height: 764 },
    textRects: [],
    isMobile: false,
  });
  assert.equal(offscreen, null, '滚出滚动区可视范围的段落不展示浮钮');

  // 保留键盘入口：Conversation 监听 onKeyUp 触达划词条，ExcerptFloat 监听 focusin/Escape
  assert.match(readCv('Conversation.tsx'), /onKeyUp=\{room \|\| mode === 'topic'/u);
  assert.match(readCv('Md.tsx'), /addEventListener\('focusin'/u);
  assert.match(readCv('Md.tsx'), /e\.key !== 'Escape'/u);
});

test('2. 精读划词选区可见性、真实宽高夹紧与复用 SelectionToolbar（清除 sel-btn）', () => {
  const bounds = { left: 0, top: 96, right: 390, bottom: 844 };
  const vp = { width: 390, height: 844 };
  // 正常在视口内
  assert.equal(isSelectionRectVisible({ left: 16, top: 200, right: 180, bottom: 225, width: 164, height: 25 }, bounds, vp), true);
  // 滚出阅读容器上沿
  assert.equal(isSelectionRectVisible({ left: 16, top: 40, right: 180, bottom: 92, width: 164, height: 52 }, bounds, vp), false);
  // 滚出阅读容器下沿
  assert.equal(isSelectionRectVisible({ left: 16, top: 850, right: 180, bottom: 875, width: 164, height: 25 }, bounds, vp), false);
  // 宽工具条（324px）在 390 屏宽下居中夹紧，左右零裁切
  const phoneWideBar = clampSelectionCoords({ left: 10, width: 40, top: 108, bottom: 133 }, { width: 390, height: 844, top: 96, bottom: 844 }, 324, 52);
  assert.ok(phoneWideBar.x - 162 >= 8 && phoneWideBar.x + 162 <= 382, `324px 工具条须夹紧在 390px 内（x=${phoneWideBar.x}）`);
  assert.ok(phoneWideBar.y - 52 >= 133 + 8, `上方不够放时须落到选区下方且不压选区（y=${phoneWideBar.y}）`);
  // 1100 分屏左窗格（48..563）：靠近左缘选字时工具条不探出窗格盖住侧栏
  const splitLeftBar = clampSelectionCoords(
    { left: 72, width: 120, top: 220, bottom: 244 },
    { width: 1100, height: 900, left: 48, right: 563, top: 120, bottom: 890 },
    276,
    40,
  );
  assert.ok(splitLeftBar.x - 138 >= 56 && splitLeftBar.x + 138 <= 555, `分屏左格内工具条不得越出窗格（x=${splitLeftBar.x}）`);

  // resolveReadSelection 选区滚出容器时返回 null，在容器内时返回带 rect 快照的状态
  const selMod = loadTsxPure('SelectionToolbar.tsx', {
    react: reactMock,
    'react/jsx-runtime': { jsx: () => null, jsxs: () => null, Fragment: () => null },
    './noteModel': { clampSelectionCoords, isSelectionRectVisible },
    './noteExcerptCtx': { cleanNodeText: () => '', extractSelectionText: () => '', extractTurnContextFromElement: () => ({}) },
    './conversation-c.css': {},
  });
  const fakeRoot = {
    contains: () => true,
    getBoundingClientRect: () => ({ left: 0, top: 96, right: 390, bottom: 844, width: 390, height: 748 }),
  };
  const makeSel = (rect) => ({
    isCollapsed: false,
    rangeCount: 1,
    toString: () => '选中的段落文字',
    getRangeAt: () => ({
      commonAncestorContainer: {},
      getBoundingClientRect: () => rect,
    }),
  });
  const inView = selMod.resolveReadSelection(
    makeSel({ left: 20, top: 220, right: 180, bottom: 245, width: 160, height: 25 }),
    fakeRoot,
    { width: 390, height: 844, top: 96 },
  );
  assert.ok(inView && inView.text === '选中的段落文字' && inView.rect?.top === 220);
  const scrolledOut = selMod.resolveReadSelection(
    makeSel({ left: 20, top: -180, right: 180, bottom: -155, width: 160, height: 25 }),
    fakeRoot,
    { width: 390, height: 844, top: 96 },
  );
  assert.equal(scrolledOut, null, '选区滚出精读容器视口后必须返回 null 隐藏工具条');

  // NoteBody 必须复用 SelectionToolbar，彻底清掉旧 sel-btn，并监听滚动/ResizeObserver/失焦
  const noteSrc = readCv('NoteBody.tsx');
  assert.match(noteSrc, /<SelectionToolbar\b/u, 'NoteBody 必须复用通用 SelectionToolbar');
  assert.doesNotMatch(noteSrc, /className="sel-btn\b/u, 'NoteBody 不得残留无样式的 sel-btn');
  assert.match(noteSrc, /new ResizeObserver/u, 'NoteBody 须监听容器尺寸变化（分屏拖动）');
  assert.match(noteSrc, /root\.addEventListener\?\.\('scroll'|root\.addEventListener\('scroll'/u, 'NoteBody 须监听精读容器滚动');
  assert.match(noteSrc, /addEventListener\('selectionchange'/u, 'NoteBody 须监听选区变化与失焦');
  assert.match(noteSrc, /window\.addEventListener\('blur'/u, 'NoteBody 须监听窗口失焦');
  assert.match(noteSrc, /tocOpen\s*\|\|\s*hasAiEdit/u, '目录或改写弹层开启时须暂停并隐藏划词条，避免遮挡菜单项');
});

test('3. 消息时间与去向裁切：时间独占短列、去向 minmax(0,1fr)、最多两行且点击原地看全称', () => {
  const turnSrc = readCv('chatTurn.tsx');
  const roomBitsSrc = readCv('RoomBits.tsx');
  assert.match(turnSrc, /tm-has-route/u);
  assert.match(turnSrc, /className="tm-time short"/u);
  assert.match(roomBitsSrc, /aria-expanded=\{expanded\}/u, 'RouteWho 须支持点击展开全称并输出 aria-expanded');
  assert.match(roomBitsSrc, /className=\{`rt rt-btn/u);

  const chatRoot = postcss.parse(readCv('chat-v4.css'));
  const collabRoot = postcss.parse(readCv('collab.css'));
  const declsOf = (root, sel) => {
    const out = new Map();
    root.walkRules((r) => {
      if (r.selectors.some((s) => s.trim() === sel)) r.walkDecls((d) => out.set(d.prop, d.value));
    });
    return out;
  };

  const tmRoute = declsOf(chatRoot, '.cv .um:not(.is-failed) .tm.tm-has-route');
  assert.equal(tmRoute.get('display'), 'grid');
  assert.equal(tmRoute.get('grid-template-columns'), 'auto minmax(0, 1fr)');
  assert.equal(tmRoute.get('min-width'), '0');
  assert.equal(tmRoute.get('max-width'), '100%');

  const rtClamp = declsOf(collabRoot, '.cv .rt .who-n');
  assert.equal(rtClamp.get('-webkit-line-clamp'), '2', '去向名称默认最多两行');
  assert.equal(rtClamp.get('white-space'), 'normal');
  const rtOpen = declsOf(collabRoot, '.cv .rt.is-open .who-n');
  assert.equal(rtOpen.get('-webkit-line-clamp'), 'unset', '点击展开后清除行数截断显示全称');
  const rtPhone = declsOf(collabRoot, '.cv.m .rt.rt-btn');
  assert.equal(rtPhone.get('min-height'), 'var(--hit)', '手机端去向点击区不少于 44px');
});

test('4. 正文阅读去蓝与行距统一：中性等宽 0.93em、真链接下划线、对话与精读 14/24 桌面 15/25 手机 16/24 小标题', () => {
  const declsOf = (file, sel) => {
    const root = postcss.parse(readCv(file));
    const out = new Map();
    root.walkRules((r) => {
      if (r.selectors.some((s) => s.trim() === sel)) r.walkDecls((d) => out.set(d.prop, d.value));
    });
    return out;
  };

  // 行内代码去蓝
  const code = declsOf('conversation-c.css', '.cv .mdans :not(pre) > code');
  assert.equal(code.get('font-size'), '0.93em');
  assert.equal(code.get('color'), 'inherit');
  assert.equal(code.get('border'), '0');
  assert.equal(code.get('overflow-wrap'), 'break-word');
  const proseVars = declsOf('conversation-c.css', '.cv .mdans .prose');
  assert.equal(proseVars.get('--tw-prose-code'), 'var(--t1)');
  assert.equal(proseVars.get('--tw-prose-invert-code'), 'var(--t1)');

  // 真链接深浅色统一保留蓝色并加下划线
  const link = declsOf('chat-v4.css', '.cv .mdans a');
  assert.equal(link.get('color'), 'var(--ui-brand-ink)');
  assert.equal(link.get('text-decoration'), 'underline');

  // 对话与精读桌面 14/24、小标题 16/24
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans .prose').get('line-height'), '24px');
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('conversation-c.css', '.cv .conv .mdans h2').get('line-height'), '24px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans .prose').get('font-size'), '14px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans .prose').get('line-height'), '24px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('notes.css', '.cv .nr-read-article .mdans h2').get('line-height'), '24px');

  // 手机 15/25、小标题 16/24、划词条 44x44
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans .prose').get('font-size'), '15px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans .prose').get('line-height'), '25px');
  assert.equal(declsOf('m/conversation.css', '.cv.m .conv .mdans h2').get('font-size'), '16px');
  assert.equal(declsOf('notes.css', '.cv.m .nr-read-article .mdans .prose').get('font-size'), '15px');
  assert.equal(declsOf('notes.css', '.cv.m .nr-read-article .mdans .prose').get('line-height'), '25px');
  assert.equal(declsOf('conversation-c.css', '.cv.m .sel-bar-btn').get('min-height'), 'var(--hit)');
  assert.equal(declsOf('conversation-c.css', '.cv.m .sel-bar-btn').get('min-width'), 'var(--hit)');

  // 粗体保持字重 600 不叠亮色
  const strong = declsOf('conversation-c.css', '.cv .mdans strong');
  assert.equal(strong.get('font-weight'), '600');
  assert.equal(strong.get('color'), 'var(--t1)');
});
