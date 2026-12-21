// 子话题回答底部“已交回负责人续推”状态条单测（渲染行为、零占位、纯文本防注入、多视图复用与样式规范）
// 跑：npm run test:handed-back
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import postcss from 'postcss';
import ts from 'typescript';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const SRC = path.resolve(HERE, '../client/src');
const CV = path.join(SRC, 'cv');
const readCv = (rel) => fs.readFileSync(path.join(CV, rel), 'utf8');

function loadTsx(rel, stubs = {}) {
  const filePath = path.join(SRC, rel);
  const src = fs.readFileSync(filePath, 'utf8');
  const { outputText } = ts.transpileModule(src, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      esModuleInterop: true,
    },
  });
  const mod = { exports: {} };
  const fakeRequire = (id) => {
    if (id in stubs) return stubs[id];
    if (id.endsWith('.css')) return {};
    return new Proxy(
      {},
      {
        get(_t, prop) {
          if (prop === '__esModule') return true;
          if (prop === 'default') return () => null;
          return () => null;
        },
      },
    );
  };
  const fn = new Function('require', 'module', 'exports', outputText);
  fn(fakeRequire, mod, mod.exports);
  return mod.exports;
}

function loadAnswerFoot({ desktop = true, initialMore = false } = {}) {
  const reactModule = {
    ...React,
    default: React,
    useState: (init) => {
      const val = typeof init === 'function' ? init() : init;
      // AnswerFoot 内部第 3 个 useState 是 desktop 运行详情展开态 `more`
      return [val, () => {}];
    },
  };
  let stateCall = 0;
  if (initialMore) {
    reactModule.useState = (init) => {
      stateCall += 1;
      const val = typeof init === 'function' ? init() : init;
      return [stateCall === 3 ? true : val, () => {}];
    };
  }
  const iconStub = new Proxy(
    {},
    {
      get(_t, prop) {
        if (prop === '__esModule') return true;
        return (props) => React.createElement('svg', { 'data-icon': String(prop), className: props?.className });
      },
    },
  );
  return loadTsx('cv/AnswerFoot.tsx', {
    react: reactModule,
    'lucide-react': iconStub,
    'react-router-dom': {
      Link: ({ to, children, ...rest }) => React.createElement('a', { href: to, ...rest }, children),
      useNavigate: () => () => {},
    },
    '@client/src/hooks/use-breakpoint': { useIsDesktop: () => desktop },
    '@client/src/hooks/use-workbench': {
      useMemoryIndex: () => ({ data: undefined }),
      useWebOps: () => undefined,
    },
    './m/Sheet': { Sheet: ({ children }) => React.createElement('div', { 'data-testid': 'sheet' }, children) },
    './noteExcerptCtx': { NoteExcerptCtx: React.createContext(null) },
    './artifactList': { artifactFold: () => null, fileSize: (n) => `${n}B` },
    './splitLayout': { useSplitViewport: () => ({ viewportWidth: desktop ? 1440 : 390 }) },
    './memoryCenter': { codeHref: (c) => `/m/${c}`, turnMemoryRows: () => ({ used: [], carried: [] }) },
    './lib': {
      harnessName: (h, t) => t || h,
      isRunning: () => false,
      isWaiting: () => false,
      turnStats: () => null,
    },
    './foldMemory': { useFold: (_k, def) => [def, () => {}] },
    './format': { fmtDur: (s) => `${s}秒`, fmtTok: (n) => String(n) },
    './deliveryWords': { criteriaSummary: () => ({ text: '', unmet: false }), deliveryBits: () => [] },
    './replyVariant': { stripLegacyGreyNote: (s) => s },
    './TopicChip': { TopicText: ({ text }) => text ?? null, TopicChip: ({ number }) => `T${number}` },
    '@client/src/lib/clipboard': { copyText: async () => true },
  });
}

function makeTurn(extra = {}) {
  return {
    key: 'turn-1',
    seq: 1,
    role: 'agent',
    status: 'done',
    body: '已完成调研，详细取舍见正文。',
    started_at: 1700000000,
    ended_at: 1700000045,
    seconds: 45,
    ran_with: { harness: 'Claude Code', model: 'Opus 5.5', effort: 'xhigh' },
    usage: { total: 4200, input: 3000, output: 1200, cache_read: 2100 },
    ...extra,
  };
}

test('1. handedBackText：原样返回非空文案，缺省/空串/纯空白/非字符串严格归空', () => {
  const { handedBackText } = loadAnswerFoot();
  const sample = '已交回「Covey 产品与体验」负责人续推，无需你操作';
  assert.equal(handedBackText({ handed_back: sample }), sample);
  assert.equal(handedBackText({ handed_back: `  ${sample}  ` }), sample);
  assert.equal(handedBackText({ handed_back: '已交回「当前专项」负责人续推，无需你操作' }), '已交回「当前专项」负责人续推，无需你操作');
  assert.equal(handedBackText({}), '');
  assert.equal(handedBackText({ handed_back: undefined }), '');
  assert.equal(handedBackText({ handed_back: '' }), '');
  assert.equal(handedBackText({ handed_back: '   \n\t  ' }), '');
  assert.equal(handedBackText(null), '');
  assert.equal(handedBackText(undefined), '');
  assert.equal(handedBackText({ handed_back: 123 }), '');
});

test('2. AnswerFoot 真实渲染：有 handed_back 时在尾栏与输入/输出下方渲染浅灰状态条，无字段或空串严格零占位', () => {
  const sample = '已交回「Covey 产品与体验」负责人续推，无需你操作';

  // 桌面默认态（尾栏收起）
  const deskMod = loadAnswerFoot({ desktop: true });
  const withHtml = renderToStaticMarkup(
    React.createElement(deskMod.AnswerFoot, {
      turn: makeTurn({ handed_back: sample }),
      process: { label: '工具 4 · 45秒', open: false, onToggle: () => {} },
    }),
  );
  assert.match(withHtml, /data-testid="turn-handed-back"/u);
  assert.match(withHtml, /class="afoot-handed"/u);
  assert.match(withHtml, /role="note"/u);
  assert.ok(withHtml.includes(sample), '必须原样展示后端下发的 handed_back 文案');
  assert.ok(
    withHtml.indexOf('afoot-sum') < withHtml.indexOf('turn-handed-back'),
    '状态条应位于尾栏操作行下方',
  );

  // 桌面展开“查看运行详情”（输入/输出）时，状态条严格排在输入/输出下方
  const deskMoreMod = loadAnswerFoot({ desktop: true, initialMore: true });
  const withMoreHtml = renderToStaticMarkup(
    React.createElement(deskMoreMod.AnswerFoot, {
      turn: makeTurn({ handed_back: sample }),
      process: { label: '工具 4 · 45秒', open: false, onToggle: () => {} },
    }),
  );
  assert.ok(withMoreHtml.includes('<b>输入</b>'), '展开详情应渲染输入行');
  assert.ok(withMoreHtml.includes('<b>输出</b>'), '展开详情应渲染输出行');
  assert.ok(
    withMoreHtml.indexOf('<b>输出</b>') < withMoreHtml.indexOf('turn-handed-back'),
    '状态条应排在输入/输出详情下方，与飞书答案卡一致',
  );

  // 手机端同样正常渲染
  const phoneMod = loadAnswerFoot({ desktop: false });
  const phoneHtml = renderToStaticMarkup(
    React.createElement(phoneMod.AnswerFoot, {
      turn: makeTurn({ handed_back: sample }),
      process: { label: '工具 4 · 45秒', open: false, onToggle: () => {} },
    }),
  );
  assert.match(phoneHtml, /data-testid="turn-handed-back"/u);
  assert.ok(phoneHtml.includes(sample));

  // 无字段、空串、纯空白：严格零占位，不输出 turn-handed-back 与 afoot-handed
  for (const emptyTurn of [
    makeTurn(),
    makeTurn({ handed_back: '' }),
    makeTurn({ handed_back: '   \n  ' }),
  ]) {
    const html = renderToStaticMarkup(
      React.createElement(deskMod.AnswerFoot, {
        turn: emptyTurn,
        process: { label: '工具 4 · 45秒', open: false, onToggle: () => {} },
      }),
    );
    assert.doesNotMatch(html, /turn-handed-back|afoot-handed/u);
  }
});

test('3. AnswerFoot 边界场景：超长专项名、纯文本防 HTML 注入、无正文极简轮次与信任后端不下沉业务判断', () => {
  const deskMod = loadAnswerFoot({ desktop: true });

  // 60 字超长专项名完整透传，前端不截断
  const longName = '跨端多仓协同研发与自动化发布验证全链路稳定性治理专项超长名称测试六十字边界一二三四五六七八九十甲乙丙丁戊己庚辛壬癸';
  const longText = `已交回「${longName}」负责人续推，无需你操作`;
  const longHtml = renderToStaticMarkup(
    React.createElement(deskMod.AnswerFoot, { turn: makeTurn({ handed_back: longText }) }),
  );
  assert.ok(longHtml.includes(longText), '前端不得擅自截断超长专项名');

  // 原样纯文本渲染，防止 HTML 注入
  const xssText = '已交回「<b>专项</b><script>alert(1)</script>」负责人续推，无需你操作';
  const xssHtml = renderToStaticMarkup(
    React.createElement(deskMod.AnswerFoot, { turn: makeTurn({ handed_back: xssText }) }),
  );
  assert.doesNotMatch(xssHtml, /<script>alert/u, '不得把 handed_back 当 HTML 注入');
  assert.ok(xssHtml.includes('&lt;b&gt;专项&lt;/b&gt;&lt;script&gt;alert(1)&lt;/script&gt;'));

  // 仅有 handed_back、无正文/无用时/无菜单的极简轮次：依然渲染状态条，且不留空 .afoot-sum 行
  const bareHtml = renderToStaticMarkup(
    React.createElement(deskMod.AnswerFoot, {
      turn: {
        key: 'turn-bare',
        seq: 2,
        role: 'agent',
        status: 'done',
        body: '',
        handed_back: '已交回「极简专项」负责人续推，无需你操作',
      },
    }),
  );
  assert.match(bareHtml, /data-testid="turn-handed-back"/u);
  assert.doesNotMatch(bareHtml, /afoot-sum/u, '无尾栏摘要操作时不应输出空的 .afoot-sum 占位行');

  // 信任后端字段，不在前端重复按 status / failure 隐藏
  const failTurnHtml = renderToStaticMarkup(
    React.createElement(deskMod.AnswerFoot, {
      turn: makeTurn({
        status: 'failed',
        failure: { title: '测试没过', detail: 'exit 1' },
        handed_back: '已交回「测试专项」负责人续推，无需你操作',
      }),
    }),
  );
  assert.match(failTurnHtml, /data-testid="turn-handed-back"/u);
});

test('4. AgentTurn 与 ActRow 多视图复用接线：话题页、分屏、只读页与展开动作行统一展示', () => {
  const answerFootMod = loadAnswerFoot({ desktop: true });
  const chatTurnMod = loadTsx('cv/chatTurn.tsx', {
    react: { ...React, default: React },
    'react-router-dom': {
      Link: ({ to, children, ...rest }) => React.createElement('a', { href: to, ...rest }, children),
    },
    'lucide-react': new Proxy(
      {},
      {
        get(_t, prop) {
          if (prop === '__esModule') return true;
          return () => null;
        },
      },
    ),
    '@/components/ui/logic': { AUTO_FOLD_MS: 2600, prefersReducedMotion: () => true },
    '@/components/ui/motion': { Fold: ({ open, children }) => (open ? React.createElement('div', null, children) : null) },
    '@client/src/hooks/use-breakpoint': { useIsDesktop: () => true },
    '@client/src/data/pendingOps': { hasActiveStopForTurn: () => false },
    '@client/src/hooks/use-workbench': { useSnapshotLive: () => true, useWebOps: () => undefined },
    './AnswerFoot': {
      AnswerFoot: answerFootMod.AnswerFoot,
      handedBackText: answerFootMod.handedBackText,
      TurnAttachments: () => React.createElement('div', { 'data-testid': 'stub-attachments' }),
    },
    './foldMemory': { useFold: (_k, def) => [def, () => {}] },
    './answerBrief': { aboutChars: (n) => n, answerBrief: () => null, routeBreaks: (s) => s },
    './Md': { Md: ({ body }) => React.createElement('div', { 'data-testid': 'stub-md' }, body) },
    './ReplyVariant': {
      ReplyVariantBar: () => null,
      useReplyVariant: (t) => ({
        hasDual: false,
        mode: 'full',
        modeLabel: '原稿',
        switchLabel: '看简版',
        activeBody: t.body ?? '',
        copySpec: { text: t.body ?? '', label: '复制这条回答' },
        setShowPlain: () => {},
      }),
    },
    './replyVariant': { stripLegacyGreyNote: (s) => s },
    './canvasCtx': { TurnCanvasCtx: React.createContext(null) },
    './Waterfall': { ProcessStream: () => null },
    './processStream': { liveStepHeadline: () => '' },
    './ui': { Pill: () => null, useTick: () => 0 },
    './webOps': { canDo: () => false },
    './lib': { ctxLimitOk: () => false, turnStats: () => null },
    './format': { fmtDur: (s) => `${s}秒`, fmtTok: (n) => String(n), fmtWindow: (n) => String(n), shortWhen: () => '17:33' },
    './topicText': {
      isAnswerBody: () => false,
      liveEtaDisplay: () => null,
      liveProgressNote: () => null,
      quotePreview: () => null,
      resolveTurnLiveProgress: () => undefined,
      saidLabel: () => '你',
      shownText: (o) => o.body ?? '',
    },
    './turnBits': { Notes: () => null },
    './opWords': { opLine: () => '', STOPPING_WORD: '正在停…' },
    './sendOp': { useTopicOverlayOps: () => [] },
    './topicSelectors': { isFailedTurn: (s) => s === 'failed', isOutboxFailed: () => false },
    './topicSlot': { isHlMatch: () => false },
    './TurnImages': { SentImages: () => null, ShownImages: () => null, withoutImageLine: (s) => s },
    './recallState': { isStoppedTemplateTurn: () => false },
    '@client/src/lib/conv-store': { useLocalImages: () => [] },
    './TopicAutoWakeBar': { TurnAutoWakeRow: () => null },
    './autoWake': { resolveTurnAutoWake: () => null },
    './crossProject': { crossProjectLabel: (turn) => turn.cross_project ? {
      summary: `来自「${turn.cross_project.source_project_name}」征询 → 已交回`, internal: turn.cross_project.internal,
    } : null },
  });

  // 正常回答（含 readOnly 只读详情页）：状态条排在附带条下方
  const handed = '已交回「Covey 产品与体验」负责人续推，无需你操作';
  const topicHtml = renderToStaticMarkup(
    React.createElement(chatTurnMod.AgentTurn, {
      turn: makeTurn({ handed_back: handed }),
      hl: false,
      who: 'T2756',
      readOnly: true,
    }),
  );
  assert.match(topicHtml, /data-testid="turn-handed-back"/u);
  assert.ok(topicHtml.indexOf('stub-attachments') < topicHtml.indexOf('turn-handed-back'));

  // 无正文但有 handed_back 的轮次：仍渲染 AnswerFoot 与状态条
  const emptyBodyHtml = renderToStaticMarkup(
    React.createElement(chatTurnMod.AgentTurn, {
      turn: makeTurn({ body: '', seconds: undefined, ran_with: undefined, usage: undefined, handed_back: handed }),
      hl: false,
      who: 'T2756',
    }),
  );
  assert.match(emptyBodyHtml, /data-testid="turn-handed-back"/u);

  // 带失败块（FailBox）时：状态条在尾栏底部、失败块在其后，层次清晰不重复
  const failedHtml = renderToStaticMarkup(
    React.createElement(chatTurnMod.AgentTurn, {
      turn: makeTurn({ status: 'failed', handed_back: handed }),
      hl: false,
      who: 'T2756',
      fail: React.createElement('div', { className: 'a-fail', 'data-testid': 'stub-failbox' }, '停住了'),
    }),
  );
  assert.match(failedHtml, /data-testid="turn-handed-back"/u);
  assert.ok(failedHtml.indexOf('turn-handed-back') < failedHtml.indexOf('stub-failbox'));

  // 无 handed_back 时严格零占位
  const plainHtml = renderToStaticMarkup(
    React.createElement(chatTurnMod.AgentTurn, {
      turn: makeTurn(),
      hl: false,
      who: 'T2756',
    }),
  );
  assert.doesNotMatch(plainHtml, /turn-handed-back|afoot-handed/u);

  // ActRow 展开后的子话题交回行共用 AnswerFoot，无需另起一套渲染
  const actRowSrc = readCv('ActRow.tsx');
  assert.match(actRowSrc, /<AnswerFoot\s+turn=\{t\}/u, 'ActRow 展开态必须复用 AnswerFoot 以统一展示 handed_back');
});

test('5. 样式分层、零裸色值、折行防溢出、失败块间距与无新增开关守卫', () => {
  const actCss = readCv('act.css');
  const actRoot = postcss.parse(actCss);
  const handedRules = new Map();
  const unlayered = [];
  const rawHex = [];

  actRoot.walkRules((rule) => {
    if (!rule.selector.includes('afoot-handed')) return;
    let layerName = '';
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer') layerName = p.params.trim();
    }
    if (!layerName) unlayered.push(rule.selector);
    const decls = {};
    rule.walkDecls((d) => {
      decls[d.prop] = d.value;
      if (/#[0-9a-fA-F]{3,8}\b/u.test(d.value)) rawHex.push(`${rule.selector}: ${d.prop}=${d.value}`);
    });
    handedRules.set(`${layerName}|${rule.selector}`, decls);
  });

  assert.deepEqual(unlayered, [], 'afoot-handed 所有样式必须写在 @layer 内');
  assert.deepEqual(rawHex, [], 'afoot-handed 不得写裸十六进制色值');

  const mainRule = handedRules.get('ui|.cv .afoot-handed');
  assert.ok(mainRule, '缺少 @layer ui 下的 .cv .afoot-handed');
  assert.equal(mainRule['font-size'], 'var(--fs-note)', '字号应使用小号注释刻度 var(--fs-note)');
  assert.equal(mainRule['line-height'], 'var(--lh-note)', '行高应使用注释刻度 var(--lh-note)');
  assert.equal(mainRule.color, 'var(--ui-ink-3)', '前景色应使用令牌浅灰 var(--ui-ink-3) 以守住深浅色 >=4.5:1 对比度');
  assert.equal(mainRule['min-width'], '0');
  assert.equal(mainRule.border, undefined, '浅灰状态条不加多余边框');
  assert.equal(mainRule.background, undefined, '浅灰状态条不加多余底色块');

  const textRule = handedRules.get('ui|.cv .afoot-handed-t');
  assert.ok(textRule, '缺少 .cv .afoot-handed-t 折行样式');
  assert.equal(textRule['white-space'], 'normal');
  assert.equal(textRule['overflow-wrap'], 'anywhere');

  assert.ok(handedRules.has('phone|.cv.m .afoot-handed'), '缺少 @layer phone 下的手机端间距收口');

  const chatCss = readCv('chat-v4.css');
  assert.match(chatCss, /\.cv \.afoot \+ \.a-fail/u, '尾栏与失败提示之间应留清晰间距');
  assert.match(chatCss, /\.cv \.msg\.is-home-read :is\([^)]*\.afoot-handed/u, '全部动态原房已读条需保住状态条文字对比度');
  assert.match(chatCss, /\.cv\.m \.msg\.is-home-read :is\([^)]*\.afoot-handed/u, '手机端原房已读条需保住状态条文字对比度');

  // 确认未引入新的环境变量或前端重复业务判断
  const footSrc = readCv('AnswerFoot.tsx');
  const turnSrc = readCv('chatTurn.tsx');
  assert.doesNotMatch(footSrc, /COVEY_|process\.env|import\.meta\.env/u);
  assert.doesNotMatch(turnSrc, /COVEY_|process\.env|import\.meta\.env/u);
  assert.doesNotMatch(footSrc, /已交回「|无需你操作/u, '前端应直接信任并渲染后端下发原文，不硬编码业务文案');
});
