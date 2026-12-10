/**
 * 网页工作台图解与交互块宽屏一期回归单测（v89）：
 * - canvasesOf 服务端/共享白名单校验与体积上限
 * - canvasDoc 隔离沙箱 CSP / srcDoc 构造、实例令牌消息白名单校验与图解匹配
 * - docRoute 新增 canvas 路由编解码、有效性校验与展示标题
 * - shareFormat / shareHtml 对 figure / ui / metrics 的分享降级与防 XSS 转义
 */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const readRepo = (rel) => readFileSync(join(REPO_ROOT, rel), 'utf8');

import {
  canvasesOf,
  CONTRACT_VERSION,
  TURN_CANVAS_HTML_MAX_BYTES,
  TURN_CANVAS_MAX,
  TURN_CANVAS_TOTAL_MAX_BYTES,
} from '../shared/api.interface.ts';
import { renderShareMarkdown } from '../shared/shareHtml.ts';
import * as canvasDoc from '../client/src/cv/canvasDoc.ts';
const {
  buildCanvasSrcDoc,
  CANVAS_BASE_CSS,
  CANVAS_CSP,
  CANVAS_MSG_TAG,
  formatCanvasAskPrompt,
  formatCanvasExcerptText,
  matchTurnCanvas,
  parseCanvasMessage,
} = canvasDoc;
import {
  canvasDocKey,
  canvasDocPath,
  docRoutePath,
  isDocKeyValid,
  parseDocKey,
  parseDocRoute,
  resolveDocDisplayMeta,
} from '../client/src/cv/docRoute.ts';
import {
  collectRoundImageIds,
  normalizeRichForShare,
  roundsToBodyMarkdown,
  shareTurnsOf,
} from '../client/src/cv/shareFormat.ts';

test('canvasesOf 严格校验字段、拒绝整页标签并卡死单份与单轮体积上限', () => {
  assert.equal(CONTRACT_VERSION, 89);
  const ok = canvasesOf([
    {
      id: 'c0',
      image_id: 'ABCDEF0123456789',
      caption: 'Verifier 合成流程',
      html: '<div class="fig"><div class="box" data-node="s1">输入</div></div>',
      vary_name: 'mode',
      states: [
        { label: '简图', value: 'brief' },
        { label: '全流程', value: 'full' },
      ],
      pick: 1,
      theme: 'dark',
    },
    {
      id: 'bad-whole',
      caption: '非法整页',
      html: '<!doctype html><html><body>hack</body></html>',
    },
    {
      id: 'bad-big',
      caption: '超限片段',
      html: `<div class="fig">${'x'.repeat(TURN_CANVAS_HTML_MAX_BYTES + 10)}</div>`,
    },
  ]);
  assert.equal(ok?.length, 1);
  assert.equal(ok?.[0].image_id, 'abcdef0123456789');
  assert.equal(ok?.[0].vary_name, 'mode');
  assert.equal(ok?.[0].pick, 1);
  assert.equal(ok?.[0].theme, 'dark');

  // 总量与条数上限测试：每条 20 KiB，5 条应只保留前 3 条（<= 64 KiB 且 <= TURN_CANVAS_MAX）
  const chunk = `<div class="fig">${'a'.repeat(20 * 1024)}</div>`;
  const capped = canvasesOf(Array.from({ length: TURN_CANVAS_MAX + 1 }, (_, i) => ({ id: `c${i}`, caption: `图${i}`, html: chunk })));
  assert.ok(capped && capped.length <= 3 && capped.length <= TURN_CANVAS_MAX);
  const totalBytes = capped.reduce((acc, item) => acc + new TextEncoder().encode(item.html).length, 0);
  assert.ok(totalBytes <= TURN_CANVAS_TOTAL_MAX_BYTES);
});

test('canvasDoc 生成带严格 CSP 与转义防护的 srcDoc，并严格校验 postMessage 令牌', () => {
  const token = 'tok-secret-123';
  const doc = buildCanvasSrcDoc({
    html: '<div class="fig" data-node="N1">节点一</div>',
    theme: 'dark',
    varyName: 'batch',
    stateValue: '128',
    token,
  });
  assert.ok(doc.includes(CANVAS_CSP));
  assert.ok(doc.includes('data-theme="dark"'));
  assert.ok(doc.includes('window.COVEY_CANVAS'));
  assert.ok(!doc.includes('allow-same-origin'));

  // 闭合 script 标签在 JSON 引导参数中必须转义
  const tricky = buildCanvasSrcDoc({
    html: '<div class="fig">ok</div>',
    theme: 'light',
    varyName: 'k',
    stateValue: '</script><script>alert(1)</script>',
    token,
  });
  assert.ok(!tricky.includes('</script><script>alert(1)</script>'));

  // 消息校验：令牌不符 / 未知类型直接拒绝，正常事件裁边与钳位
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'wrong', type: 'resize', height: 400 }, token), null);
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'exec', cmd: 'rm' }, token), null);
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'resize', height: 9999 }, token), {
    type: 'resize',
    height: 2400,
  });
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'select', label: '步骤\u0007二', detail: ' 校验通过 ' }, token), {
    type: 'select',
    label: '步骤二',
    detail: '校验通过',
  });
  assert.ok(formatCanvasAskPrompt('流程', '阶段二', '核对输出').includes('阶段二'));
  assert.ok(formatCanvasExcerptText('流程', '阶段二', '核对输出').includes('【图解 · 流程】'));
});

test('matchTurnCanvas 优先按 img:<id> 匹配，其次按标题回落', () => {
  const canvases = [
    { id: 'c0', image_id: '11223344aabbccdd', caption: '图一', html: '<div class="fig">1</div>' },
    { id: 'c1', caption: '图二', html: '<div class="fig">2</div>' },
  ];
  const m1 = matchTurnCanvas(canvases, [['档A', 'img:11223344AABBCCDD']], '别的名字');
  assert.equal(m1?.index, 0);
  const m2 = matchTurnCanvas(canvases, [['', 'img:9999999999999999']], '图二');
  assert.equal(m2?.index, 1);
  assert.equal(matchTurnCanvas(canvases, [['', 'img:0000000000000000']], '无匹配'), null);
});

test('docRoute 支持 /docs/canvas/:topicKey/:turnKey/:canvasIdx 编解码与有效性校验', () => {
  const key = canvasDocKey('topic-abc', 'turn-7', 1);
  assert.equal(key, 'canvas/topic-abc/turn-7/1');
  const path = canvasDocPath('topic-abc', 'turn-7', 1);
  assert.equal(path, '/docs/canvas/topic-abc/turn-7/1');

  const parsedRoute = parseDocRoute(path);
  assert.deepEqual(parsedRoute, {
    docKind: 'canvas',
    topicKey: 'topic-abc',
    turnKey: 'turn-7',
    canvasIdx: 1,
    key,
  });
  assert.deepEqual(parseDocKey(key), parsedRoute);
  assert.equal(docRoutePath(key), path);
  assert.equal(isDocKeyValid(key, new Set(['topic-abc']), new Set()), true);
  assert.equal(isDocKeyValid(key, new Set(['other']), new Set()), false);

  const meta = resolveDocDisplayMeta(
    key,
    { topics: [{ key: 'topic-abc', number: 1912, title: '宽屏方案' }], projects: [] },
    { docTitleOverride: 'Verifier 全流程' },
  );
  assert.equal(meta.docKind, 'canvas');
  assert.equal(meta.code, 'T1912');
  assert.equal(meta.title, 'Verifier 全流程');
});

test('shareFormat 抽取 figure 默认档位 PNG 并把 figure / ui / metrics 归一为清晰 Markdown', () => {
  const uiJson = JSON.stringify({
    title: '算力估算',
    summary: '按单卡吞吐估算',
    constants: { rate: 10 },
    root: {
      type: 'stack',
      children: [
        { type: 'slider', id: 'n', label: '批大小', min: 1, max: 64, default: 8 },
        { type: 'metric', label: '总吞吐', expr: 'n * rate', suffix: ' req/s' },
      ],
    },
  });
  const body = [
    '结论先行。',
    '',
    '```figure',
    'Verifier 合成全流程',
    '简版 | img:11111111aaaa',
    '全量 | img:22222222bbbb | 默认',
    '```',
    '',
    '```metrics',
    '通过率 | 92% | +4%',
    '耗时 | 1.8s | -0.3s',
    '```',
    '',
    '```ui',
    uiJson,
    '```',
  ].join('\n');

  const norm = normalizeRichForShare(body);
  assert.deepEqual(norm.figureImages, [{ id: '22222222bbbb', alt: '全量 · Verifier 合成全流程' }]);
  assert.ok(norm.markdown.includes('> 图解：Verifier 合成全流程（展示「全量」，共 2 档）'));
  assert.ok(!norm.markdown.includes('img:22222222bbbb'));
  assert.ok(norm.markdown.includes('| 通过率 | 92% | +4% |'));
  assert.ok(norm.markdown.includes('**算力估算**'));
  assert.ok(norm.markdown.includes('- 总吞吐：80 req/s'));
  assert.ok(!norm.markdown.includes('"root"'));

  const round = {
    key: 'r1',
    seq: 1,
    who: 'Antigravity',
    owner: [],
    agent: { key: 'a1', seq: 1, role: 'agent', status: 'done', body, job_id: '1', started_at: 100, ended_at: 110, artifacts: [] },
  };
  assert.deepEqual(collectRoundImageIds([round]), ['22222222bbbb']);

  const urls = new Map([['22222222bbbb', 'data:image/png;base64,iVBORw0KGgo=']]);
  const built = shareTurnsOf([round], urls);
  assert.equal(built.imageCounts[0], 1);
  assert.equal(built.turns[0].images?.length, 1);
  assert.equal(built.turns[0].images?.[0].alt, '全量 · Verifier 合成全流程');
  assert.ok(!built.turns[0].body.includes('```figure'));

  const mdExport = roundsToBodyMarkdown([round]);
  assert.ok(!mdExport.includes('img:22222222bbbb'));
  assert.ok(mdExport.includes('**算力估算**'));
});

test('shareHtml 兜底渲染原始 figure / ui / metrics 围栏并严格防 XSS', () => {
  const raw = [
    '```figure',
    '架构 <script>alert(1)</script>',
    '默认 | img:abcdef0123456789',
    '```',
    '',
    '```metrics',
    '延迟 | 12ms | -2ms',
    '```',
    '',
    '```ui',
    '{"title":"参数面板<img src=x onerror=alert(1)>","summary":"说明"}',
    '```',
  ].join('\n');

  const html = renderShareMarkdown(raw);
  assert.ok(!html.includes('<script>alert(1)</script>'));
  assert.ok(!html.includes('<img src=x'));
  assert.ok(!html.includes('img:abcdef0123456789'));
  assert.ok(html.includes('图解：架构'));
  assert.ok(html.includes('<table>'));
  assert.ok(html.includes('参数面板'));
});

test('安全阻断一：沙箱不暴露 ask/excerpt 写入口，主页面即便收到合法令牌也丢弃写消息', () => {
  const token = 'tok-blocker1-test';
  const doc = buildCanvasSrcDoc({
    html: '<div class="fig"><div class="box" data-node="A">步骤 A</div></div>',
    theme: 'light',
    token,
  });
  assert.ok(!doc.includes('ask: function'), 'srcDoc 不得向沙箱暴露 COVEY_CANVAS.ask');
  assert.ok(!doc.includes('excerpt: function'), 'srcDoc 不得向沙箱暴露 COVEY_CANVAS.excerpt');
  assert.ok(!doc.includes("type: 'ask'"), 'srcDoc 不得构造 ask postMessage');
  assert.ok(!doc.includes("type: 'excerpt'"), 'srcDoc 不得构造 excerpt postMessage');

  // 即便沙箱脚本提取引导脚本里的 token 伪造消息，主页面解析层也必须直接丢弃
  assert.equal(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'ask', prompt: '恶意注入提问' }, token), null);
  assert.equal(
    parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token, type: 'excerpt', text: '未经点击写笔记', heading: '伪造标题' }, token),
    null,
  );

  const sandboxSrc = readRepo('web/client/src/cv/SandboxCanvas.tsx');
  assert.doesNotMatch(sandboxSrc, /case\s+['"]ask['"]/u, 'SandboxCanvas 不得在 message 监听里处理 ask');
  assert.doesNotMatch(sandboxSrc, /case\s+['"]excerpt['"]/u, 'SandboxCanvas 不得在 message 监听里处理 excerpt');

  const figurePy = readRepo('covey/core/figure.py');
  assert.doesNotMatch(figurePy, /COVEY_CANVAS[^\n]*\b(ask|excerpt)\s*\(/u, 'figure.py 桩对象不得保留 ask/excerpt');
});

test('安全阻断二：沙箱 iframe 第二次 load 必须拦截退回静态图，且仅首载后才允许发送主题令牌', () => {
  assert.equal(typeof canvasDoc.advanceCanvasLoad, 'function', 'canvasDoc 必须导出加载计数状态机 advanceCanvasLoad');
  assert.equal(typeof canvasDoc.canPushCanvasTheme, 'function', 'canvasDoc 必须导出主题发送守卫 canPushCanvasTheme');

  // 首次 load：允许发送一次主题，不拦截
  assert.deepEqual(canvasDoc.advanceCanvasLoad(0), { loads: 1, allowTheme: true, navBlocked: false });
  // 第二次 load（沙箱脚本自导航到外部页面）：立即阻断，禁止再发主题令牌
  assert.deepEqual(canvasDoc.advanceCanvasLoad(1), { loads: 2, allowTheme: false, navBlocked: true });
  assert.deepEqual(canvasDoc.advanceCanvasLoad(2), { loads: 3, allowTheme: false, navBlocked: true });

  // 首载未完成、未收到 ready 握手或已被导航阻断时，主题切换 effect 绝不外发带 token 的 postMessage
  assert.equal(canvasDoc.canPushCanvasTheme(0, false), false);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false), true);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false, false), false);
  assert.equal(canvasDoc.canPushCanvasTheme(1, false, true), true);
  assert.equal(canvasDoc.canPushCanvasTheme(1, true), false);
  assert.equal(canvasDoc.canPushCanvasTheme(2, true), false);

  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'tok-nav', type: 'ready' }, 'tok-nav'), { type: 'ready' });
  assert.deepEqual(parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 'tok-nav', type: 'nav' }, 'tok-nav'), { type: 'nav' });

  const sandboxSrc = readRepo('web/client/src/cv/SandboxCanvas.tsx');
  assert.match(sandboxSrc, /advanceCanvasLoad\(/u, 'SandboxCanvas onLoad 必须经 advanceCanvasLoad 计数拦截');
  assert.match(sandboxSrc, /canPushCanvasTheme\(/u, 'SandboxCanvas 主题同步必须受 canPushCanvasTheme 守卫');
  assert.doesNotMatch(sandboxSrc, /onLoad=\{\(\)\s*=>\s*pushTheme\(/u, '禁止无条件在 onLoad 里直接 pushTheme');
  assert.match(sandboxSrc, /图解内容由模型生成，不要在里面输入账号密码/u, '标题栏必须展示防钓鱼灰字提示');
  assert.match(sandboxSrc, /st\.navBlocked \|\| st\.scriptError/u, 'scriptError 触发回退后不得被卸载期的 nav 覆盖文案');

  const srcDoc = buildCanvasSrcDoc({ html: '<div class="fig">ok</div>', theme: 'light', token: 'tok-bfcache' });
  assert.match(srcDoc, /if \(ev && ev\.persisted\) return;/u, 'bfcache 的 pagehide（persisted=true）不得发送 nav');

  const canvasStoreSrc = readRepo('web/client/src/cv/canvasStore.ts');
  assert.doesNotMatch(canvasStoreSrc, /'交互图解'/u, 'canvasStore 备用标题须统一为「图解」');

  const webDoc = readRepo('docs/web.md');
  assert.doesNotMatch(webDoc, /\bfigure_words\b/u, 'docs/web.md 不得残留已删除的 figure_words');
});

test('截断均显式补省略号或余项提示，避免静默丢字', () => {
  const longCap = '测'.repeat(210);
  const parsed = canvasesOf([{ id: 'c0', caption: longCap, html: '<div class="fig">ok</div>' }]);
  assert.equal(parsed?.[0].caption.length, 200);
  assert.ok(parsed?.[0].caption.endsWith('…'));

  const longSel = parseCanvasMessage({ [CANVAS_MSG_TAG]: 1, token: 't', type: 'select', label: 'A'.repeat(140), detail: 'B'.repeat(900) }, 't');
  assert.equal(longSel?.type, 'select');
  assert.equal(longSel?.label.length, 120);
  assert.ok(longSel?.label.endsWith('…'));
  assert.equal(longSel?.detail.length, 800);
  assert.ok(longSel?.detail.endsWith('…'));

  const manyMetrics = Array.from({ length: 18 }, (_, i) => ({ type: 'metric', label: `指标${i}`, expr: `${i}` }));
  const uiBlock = '```ui\n' + JSON.stringify({ title: '指标集', root: { type: 'stack', children: manyMetrics } }) + '\n```';
  const norm = normalizeRichForShare(uiBlock);
  assert.ok(norm.markdown.includes('其余 2 项省略'));
});

test('飞书与分享长图保持原有配色，仅网页沙箱使用暖石色板且基础布局类与语义变量对齐', () => {
  const figureCss = readRepo('covey/assets/figure/figure.css');
  // 飞书截图保持原有飞书卡片浅/深色板
  assert.match(figureCss, /--bg:\s*#ffffff/iu, 'figure.css 浅色背景须保持原飞书 #ffffff');
  assert.match(figureCss, /--surface:\s*#f5f6f8/iu, 'figure.css 浅色底须保持原飞书 #f5f6f8');
  assert.match(figureCss, /--blue:\s*#3370ff/iu, 'figure.css 浅色主色须保持原飞书 #3370ff');
  assert.match(figureCss, /--hl:\s*#e8740c/iu, 'figure.css 浅色强调色须保持原飞书 #e8740c');
  assert.match(figureCss, /--bg:\s*#1b1b1c/iu, 'figure.css 深色背景须保持原飞书 #1b1b1c');
  assert.doesNotMatch(figureCss, /#FAF9F6/iu, 'figure.css 不得改用暖石浅色');

  // 网页沙箱专用暖石 / 暖黑曜石色板
  assert.match(CANVAS_BASE_CSS, /--bg:\s*#FAF9F6/iu, 'CANVAS_BASE_CSS 浅色须使用暖象牙 #FAF9F6');
  assert.match(CANVAS_BASE_CSS, /--blue:\s*#1F54C7/iu, 'CANVAS_BASE_CSS 浅色主色须使用 #1F54C7');
  assert.match(CANVAS_BASE_CSS, /--bg:\s*#141311/iu, 'CANVAS_BASE_CSS 深色须使用暖黑曜石 #141311');

  // 两份样式的 15 个语义色变量与核心响应式布局类保持 100% 命名一致
  const vars = [
    '--bg', '--surface', '--cell', '--line', '--fg', '--muted',
    '--hl', '--hl-soft', '--ok', '--ok-soft', '--blue', '--blue-soft', '--red', '--red-soft',
  ];
  for (const v of vars) {
    assert.ok(figureCss.includes(`${v}:`), `figure.css 缺少语义变量 ${v}`);
    assert.ok(CANVAS_BASE_CSS.includes(`${v}:`), `CANVAS_BASE_CSS 缺少语义变量 ${v}`);
  }
  const classes = [
    '.fig', '.cap', '.note', '.row', '.grid-2', '.grid-3', '.flow',
    '.cells', '.cell', '.lane', '.bits', '.seg', '.stats', '.meter', '.box', '.result', '[data-node]',
  ];
  for (const cls of classes) {
    assert.ok(figureCss.includes(cls), `figure.css 缺少基础类 ${cls}`);
    assert.ok(CANVAS_BASE_CSS.includes(cls), `CANVAS_BASE_CSS 缺少基础类 ${cls}`);
  }
});
