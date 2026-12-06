// 样式层的先后：每张样式表开头写上 layers.css 那句声明（scripts/layer-order.cjs），构建末尾照浏览器的规矩核一遍（vite-layer-order.ts）。
// 说明见 docs/ui.md 样式分层与设计令牌。跑：npm run test:layerorder
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import { DECLARED, headSheets, layerProblems, layersIn, unlayeredResets } from '../vite-layer-order.ts';

const require = createRequire(import.meta.url);
const layerOrder = require('./layer-order.cjs');
const wrapLegacyLayer = require('./wrap-legacy-layer.cjs');
const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const SRC = join(WEB, 'client', 'src');
const read = (rel) => readFileSync(join(WEB, rel), 'utf8');
const STATEMENT = `@layer ${DECLARED.join(',')};`;

// 改前托管构建出来的样子（照 f1d6c83c 那次构建的 index.html 和样式表缩写）：分块 memoryCenter 的样式表排在主样式表前面，一开头就是 @layer legacy
const CHUNK = '@layer legacy{.cv .a-tbadge{box-sizing:border-box;padding:0 6px}}';
const MAIN = [
  '@layer antd,components;',
  '@layer properties{*,:before,:after{--tw-x:0}}',
  '@layer theme{:root{--font-sans:system-ui}}',
  '@layer base{*,:after,:before,::backdrop{box-sizing:border-box;border:0 solid;margin:0;padding:0}}',
  '@layer utilities{.flex{display:flex}}',
  ':root{--ud-normal-bg:#fff}',
  '[data-sonner-toast][data-styled=true]{padding:16px}',
  '@layer legacy{.cv .br-card{padding:12px 14px}}',
  '@layer ui,desktop,phone,state;',
].join('');
const HTML = [
  '<!DOCTYPE html><html><head><meta charset="UTF-8"><style>.boot-ph{position:fixed}</style>',
  '<script type="module" crossorigin src="/assets/index-Dj0kyZJr.js"></script>',
  '<link rel="modulepreload" crossorigin href="/assets/memoryCenter-DRQQNDVP.js">',
  '<link rel="stylesheet" crossorigin href="/assets/memoryCenter-B5P_3Fen.css">',
  '<link rel="stylesheet" crossorigin href="/assets/index-qfZI5jqC.css">',
  '</head><body><div id="root"></div></body></html>',
].join('\n');
const BEFORE = new Map([['assets/memoryCenter-B5P_3Fen.css', CHUNK], ['assets/index-qfZI5jqC.css', MAIN]]);
// 改后：每张开头都是那句声明（压缩会去掉这张最后用到的层后面那几个名字，留下的是声明的开头一段）
const AFTER = new Map([
  ['assets/memoryCenter-B5P_3Fen.css', `@layer ${DECLARED.slice(0, DECLARED.indexOf('legacy')).join(',')};${CHUNK}`],
  ['assets/index-qfZI5jqC.css', STATEMENT + MAIN],
]);

test('layers.css 的声明：旧样式表在 Tailwind 和工具包各层后面，新写的各层在它后面', () => {
  assert.deepEqual(DECLARED, ['properties', 'theme', 'base', 'antd', 'components', 'utilities', 'legacy', 'ui', 'desktop', 'phone', 'state']);
  assert.deepEqual(layerOrder.layerNames(read('client/src/cv/layers.css')), DECLARED);
  assert.throws(() => layerOrder.layerNames('.cv{color:red}'), /没有找到/u);
});

test('改前的托管构建：分块样式表先写到 legacy，legacy 成了最底下一层（被 base 层的 reset 压住），检查拦下来', () => {
  const problems = layerProblems(DECLARED, HTML, BEFORE);
  assert.match(problems[0], /^页面上层的先后是 legacy → antd → components → properties → theme → base → utilities → ui/u);
  assert.match(problems.join('\n'), /assets\/memoryCenter-B5P_3Fen\.css 里层的先后是 legacy，不是 layers\.css 声明的开头一段/u);
  assert.match(problems.join('\n'), /assets\/index-qfZI5jqC\.css 里层的先后是 antd → components → properties/u);
});

test('改后：每张样式表开头都是那句声明，分块样式表怎么排、懒加载哪张先来，层的先后都对', () => {
  assert.deepEqual(layerProblems(DECLARED, HTML, AFTER), []);
  const swapped = HTML.replace(/(<link rel="stylesheet"[^>]*memoryCenter[^>]*>)\n(<link rel="stylesheet"[^>]*index[^>]*>)/u, '$2\n$1');
  assert.notEqual(swapped, HTML);
  assert.deepEqual(layerProblems(DECLARED, swapped, AFTER), []);
});

test('PostCSS 插件：旧样式表先包进 legacy，声明写在最前面、留在 legacy 外面；有 @charset 时跟在它后面', async () => {
  const run = (css, from) => postcss([wrapLegacyLayer, layerOrder]).process(css, { from }).then((r) => r.css);
  const legacy = await run('.cv .x{padding:4px}', join(SRC, 'cv', 'covey.css'));
  assert.equal(legacy, `@layer ${DECLARED.join(', ')};@layer legacy{.cv .x{padding:4px}}`);
  assert.deepEqual(layersIn(legacy), DECLARED);
  const charset = await run('@charset "utf-8";@layer ui{.cv .y{margin:0}}', join(SRC, 'cv', 'm', 'new.css'));
  assert.match(charset, /^@charset "utf-8";\n?@layer properties, theme, base, antd, components, utilities, legacy, ui, desktop, phone, state;/u);
  // 不是 cv/ 下的旧样式表（Tailwind 入口、组件库自带的）也一样写上
  const other = await run('a{color:red}', join(WEB, 'node_modules', 'x', 'y.css'));
  assert.ok(other.startsWith(`@layer ${DECLARED.join(', ')};`));
});

test('页面上的样式按出现先后读：内联 <style> 和 rel=stylesheet 的 <link>，别的 <link> 不算', () => {
  assert.deepEqual(headSheets(HTML), [
    { css: '.boot-ph{position:fixed}' },
    { href: '/assets/memoryCenter-B5P_3Fen.css' },
    { href: '/assets/index-qfZI5jqC.css' },
  ]);
  assert.deepEqual(layersIn(MAIN), ['antd', 'components', 'properties', 'theme', 'base', 'utilities', 'legacy', 'ui', 'desktop', 'phone', 'state']);
  // 嵌在层里的子层不算顶层，@media 里的层照样算
  assert.deepEqual(layersIn('@layer base{@layer inner{a{color:red}}}@media (min-width:1px){@layer phone{a{color:red}}}'), ['base', 'phone']);
});

test('没进层的全局 reset 压过所有层：通配符、标签上改 margin/padding 拦下，进了层的、带类和属性的、只写变量的不拦', () => {
  assert.deepEqual(unlayeredResets('*{margin:0;padding:0}button,input{padding:0}'), ['*', 'button,input']);
  assert.deepEqual(unlayeredResets('@layer base{*{margin:0;padding:0}}'), []);
  assert.deepEqual(unlayeredResets('.cv .x{padding:0}[data-sonner-toast]{padding:16px}:root{--p:0}body{color:red}'), []);
  assert.deepEqual(unlayeredResets('@keyframes k{from{margin:0}to{margin:4px}}'), []);
  const withReset = new Map([...AFTER, ['assets/vendor.css', 'html,body{margin:0;padding:0}']]);
  assert.match(layerProblems(DECLARED, HTML, withReset).join('\n'), /assets\/vendor\.css 有没进层的全局 reset（html,body）/u);
});

test('layers.css 没写的层会排到 state 后面、压过所有层：拦下来', () => {
  const extra = new Map([...AFTER, ['assets/Settings.css', `${STATEMENT}@layer overrides{.cv .st{padding:0}}`]]);
  assert.match(layerProblems(DECLARED, HTML, extra).join('\n'), /assets\/Settings\.css 用了 layers\.css 没写的层 overrides/u);
});

test('PostCSS 配置里插件放在包 legacy 之后；托管和自托管两份构建配置都挂着构建末尾的检查', () => {
  const pc = read('postcss.config.js');
  assert.ok(pc.indexOf("require('./scripts/layer-order.cjs')") > pc.indexOf("require('./scripts/wrap-legacy-layer.cjs')"));
  assert.doesNotMatch(pc, /\/\/ require\('\.\/scripts\/layer-order\.cjs'\)/u);
  for (const file of ['vite.config.ts', 'vite.selfhost.config.ts']) {
    const src = read(file);
    assert.match(src, /import \{ layerOrder \} from '\.\/vite-layer-order';/u, file);
    assert.match(src, /plugins: \[[^\]]*layerOrder\(\)[^\]]*\]/u, file);
  }
});
