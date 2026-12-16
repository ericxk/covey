// 悬停样式只给有鼠标的设备（T1002，scripts/hover-only.cjs）：哪些包进 @media (hover:hover)，哪些原样留着。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import postcss from 'postcss';

const require = createRequire(import.meta.url);
const hoverOnly = require('./hover-only.cjs');
// 比较时去掉所有空白：插件输出的换行、缩进和规则无关
const squash = (s) => s.replace(/\s+/gu, '');
const run = async (css) => squash((await postcss([hoverOnly]).process(css, { from: undefined })).css);

test('只有悬停的规则整条包进 hover:hover', async () => {
  assert.equal(await run('.row:hover{background:red}'), squash('@media (hover:hover){ .row:hover{background:red} }'));
});

test('悬停和别的选择器写在一起：悬停的拆出来包，别的留着', async () => {
  const out = await run('.btn:hover,.btn:focus-visible{border-color:blue}');
  assert.equal(out, squash('.btn:focus-visible{border-color:blue} @media (hover:hover){ .btn:hover{border-color:blue} }'));
});

test('靠悬停露出来的操作（opacity、display）不包：触屏上点一下还能露出来', async () => {
  for (const css of ['.msg:hover .act{opacity:1}', '.row:hover .more{display:flex}', '.a:hover .b{visibility:visible}']) {
    assert.equal(await run(css), squash(css));
  }
});

test('已经写在 hover 媒体查询里的、关键帧里的不动', async () => {
  const a = '@media (hover:hover){.x:hover{color:red}}';
  assert.equal(await run(a), squash(a));
  const b = '@media (hover:none){.x:hover{color:red}}';
  assert.equal(await run(b), squash(b));
});

test('其他媒体查询里的悬停规则也包（嵌一层）', async () => {
  assert.equal(await run('@media (max-width:767px){.t:hover{color:red}}'), squash('@media (max-width:767px){ @media (hover:hover){ .t:hover{color:red} }}'));
});

test('嵌套写法（.cv{ & .row:hover{} }）里的也包', async () => {
  assert.equal(await run('.cv{ & .row:hover{color:red} }'), squash('.cv{ @media (hover:hover){ & .row:hover{color:red} } }'));
});

test('没有悬停的规则不动', async () => {
  assert.equal(await run('.a{color:red}.b:active{color:blue}'), squash('.a{color:red}.b:active{color:blue}'));
});

test('按钮悬停微暗（opacity < 1）照常包进 hover:hover，避免触屏点按粘住变灰', async () => {
  assert.equal(
    await run('.btn:hover{opacity:0.9}'),
    squash('@media (hover:hover){ .btn:hover{opacity:0.9} }'),
  );
});

test('findBareHoverReveals 识别未包 @media (hover:...) 的触屏悬停显隐，放行桌面限定与 hover:hover 包裹', () => {
  const bare = hoverOnly.findBareHoverReveals(postcss.parse('.cv .act-turn:hover .act-acts{opacity:1}'));
  assert.equal(bare.length, 1);
  assert.deepEqual(bare[0].props, ['opacity:1']);

  const safe = hoverOnly.findBareHoverReveals(postcss.parse(`
    @media (hover: hover) { .cv .act-turn:hover .act-acts { opacity: 1 } }
    .cv:not(.m) .row:hover .more { opacity: 1 }
    .btn:hover { opacity: 0.92 }
  `));
  assert.equal(safe.length, 0);
});

test(':is(:hover, :focus-visible) 拆分为外部 :focus-visible 与 hover:hover 内 :hover，避免触屏点按粘住悬停底色', async () => {
  assert.equal(
    await run('.cv .btn:is(:hover, :focus-visible):not(:disabled){background:red}'),
    squash('.cv .btn:focus-visible:not(:disabled){background:red} @media (hover:hover){ .cv .btn:hover:not(:disabled){background:red} }'),
  );
  assert.equal(
    await run('.cv :is(.btn, .chip):is(:hover, :focus-visible):not(:disabled){color:blue}'),
    squash('.cv :is(.btn, .chip):focus-visible:not(:disabled){color:blue} @media (hover:hover){ .cv :is(.btn, .chip):hover:not(:disabled){color:blue} }'),
  );
  assert.equal(
    await run('.cv .btn:where(:hover, :focus-visible){outline:none}'),
    squash('.cv .btn:where(:focus-visible){outline:none} @media (hover:hover){ .cv .btn:where(:hover){outline:none} }'),
  );
});

test('含非悬停状态分支的 :is(:hover, :has(:focus-visible), .menu-open) 只拆 :hover 进 hover:hover，:not(:hover) 原样保留', async () => {
  const mixed = '.cv:not(.m) .a-tpw:is(:hover, :has(:focus-visible), .menu-open) .a-pin-mark{opacity:0;pointer-events:none}';
  assert.equal(
    await run(mixed),
    squash(
      '.cv:not(.m) .a-tpw:is(:has(:focus-visible), .menu-open) .a-pin-mark{opacity:0;pointer-events:none}'
      + ' @media (hover:hover){ .cv:not(.m) .a-tpw:hover .a-pin-mark{opacity:0;pointer-events:none} }',
    ),
  );
  const neg = '.wt-tab:not(:hover)::before{opacity:0.5}';
  assert.equal(await run(neg), squash(neg));
  const link = '.cv .mc-save .mc-link:not(:hover){color:blue}';
  assert.equal(await run(link), squash(link));
});
