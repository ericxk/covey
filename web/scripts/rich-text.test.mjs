// T616：边写边渲染的输入框发出去的 Markdown（tidyMarkdown）：空段落并成一个空行、结尾不留空行，代码块里原样
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const src = readFileSync(new URL('../client/src/cv/RichText.tsx', import.meta.url), 'utf8');
const body = src.slice(src.indexOf('export function tidyMarkdown'), src.indexOf('/** 输入框的编辑区要给外面的'));
const js = ts.transpileModule(body, { compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 } }).outputText;
const { tidyMarkdown } = await import(`data:text/javascript,${encodeURIComponent(js)}`);

test('空段落并成一个空行，结尾空行去掉', () => {
  assert.equal(tidyMarkdown('要改：\n\n- 一\n- 二\n\n\n\n**粗**\n\n'), '要改：\n\n- 一\n- 二\n\n**粗**');
});
test('代码块里的空行原样留着', () => {
  assert.equal(tidyMarkdown('```\na\n\n\nb\n```\n\n\n'), '```\na\n\n\nb\n```');
});
test('空的就是空串', () => {
  assert.equal(tidyMarkdown('\n\n'), '');
});
test('词中下划线转义会被清理，代码块、行内代码与有意斜体转义原样保留', () => {
  assert.equal(tidyMarkdown('帮我看一下 case009\\_a6c4733dad91 和 foo\\_bar\\_baz'), '帮我看一下 case009_a6c4733dad91 和 foo_bar_baz');
  assert.equal(tidyMarkdown('行内 `keep\\_me` 与正文 case009\\_a6c4733dad91'), '行内 `keep\\_me` 与正文 case009_a6c4733dad91');
  assert.equal(tidyMarkdown('```py\nx = "case009\\_keep"\n```\n\n外面的 case009\\_clean'), '```py\nx = "case009\\_keep"\n```\n\n外面的 case009_clean');
  assert.equal(tidyMarkdown('保留 \\_斜体\\_ 不动'), '保留 \\_斜体\\_ 不动');
});

test('tidyMarkdown 还原非代码区被实体化的 > < &，保留代码块、行内代码与字面实体原样', () => {
  assert.equal(tidyMarkdown('单独的 &gt; 符号、x &lt; 10 &amp;&amp; y &gt;= 0、a -&gt; b'), '单独的 > 符号、x < 10 && y >= 0、a -> b');
  assert.equal(tidyMarkdown('字面 &amp;gt; 保持原样，而真实 &gt; 还原'), '字面 &gt; 保持原样，而真实 > 还原');
  assert.equal(tidyMarkdown('行内 `a &gt; b &amp; c` 与正文 a &gt; b'), '行内 `a &gt; b &amp; c` 与正文 a > b');
  assert.equal(tidyMarkdown('```html\n<span>&gt;&lt;&amp;</span>\n```\n\n外面 x &gt; 1'), '```html\n<span>&gt;&lt;&amp;</span>\n```\n\n外面 x > 1');
  assert.equal(tidyMarkdown('&gt; 非引用行首保持转义，行内 &gt; 还原'), '&gt; 非引用行首保持转义，行内 > 还原');
});

test('中文标点与行内代码紧邻强调在 remark-gfm 与 @tiptap/markdown 双引擎下解析准确且零哨兵残留', async () => {
  const { prepareCjkMarkdown, stripSentinelFromMdast, stripSentinelFromTiptapDoc, looksLikeMarkdown, parseMarkdownTablePreview } = await import('../client/src/cv/markdownCjk.ts');
  const { unified } = await import('unified');
  const { default: remarkParse } = await import('remark-parse');
  const { default: remarkGfm } = await import('remark-gfm');
  const { default: StarterKit } = await import('@tiptap/starter-kit');
  const { MarkdownManager } = await import('@tiptap/markdown');
  const { Node } = await import('@tiptap/core');

  const proc = unified().use(remarkParse).use(remarkGfm);
  const TableNode = Node.create({
    name: 'markdownTable',
    group: 'block',
    atom: true,
    addAttributes: () => ({ raw: { default: '' } }),
    markdownTokenName: 'table',
    parseMarkdown: (t) => ({ type: 'markdownTable', attrs: { raw: String(t.raw || '').trim() } }),
    renderMarkdown: (n) => String(n.attrs?.raw || ''),
  });
  const mgr = new MarkdownManager({
    extensions: [StarterKit.configure({ link: { openOnClick: false, autolink: false, linkOnPaste: false }, underline: false }), TableNode],
    indentation: { style: 'space', size: 2 },
  });

  const textOf = (n) => n.value ?? (n.children || []).map(textOf).join('');
  const collectType = (n, type, out = []) => {
    if (n.type === type) out.push(textOf(n));
    for (const c of n.children || []) collectType(c, type, out);
    return out;
  };

  const md = '第一处是**“输入区限高”**导致换行不长高，第二处是**（中文标点）**紧邻，第三处是**`Option+W`**被豁免，还有*“斜体”*与~~（删除）~~。';
  const prep = prepareCjkMarkdown(md);
  assert.ok(prep.sentinel, '中文紧邻标点强调应触发哨兵修复');
  const ast = proc.parse(prep.text);
  stripSentinelFromMdast(ast, prep.sentinel);
  assert.ok(!textOf(ast).includes(prep.sentinel), 'remark 解析清理后不得残留哨兵');
  assert.deepEqual(collectType(ast, 'strong'), ['“输入区限高”', '（中文标点）', 'Option+W']);
  assert.deepEqual(collectType(ast, 'emphasis'), ['“斜体”']);
  assert.deepEqual(collectType(ast, 'delete'), ['（删除）']);

  const doc = stripSentinelFromTiptapDoc(mgr.parse(prep.text), prep.sentinel);
  const docJson = JSON.stringify(doc);
  assert.ok(!docJson.includes(prep.sentinel), 'TipTap 解析清理后不得残留哨兵');
  assert.ok(!docJson.includes('"text":""'), 'TipTap JSON 不得留空文本节点');
  const roundtrip = tidyMarkdown(mgr.serialize(doc));
  assert.equal(roundtrip, md, '富文本往返应完整保留原文');

  // 链接与 GFM 表格往返不丢数据
  const linkAndTable = '查看 [参考文档](https://example.com/a?x=1&y=2)\n\n| 列1 | 列2 |\n| --- | --- |\n| a | b |';
  const doc2 = mgr.parse(linkAndTable);
  assert.equal(tidyMarkdown(mgr.serialize(doc2)), linkAndTable);

  // 代码块、行内代码、URL 与未闭合星号不被误伤
  const safeMd = '行内 `是**“字面”**啊` 与 [链接](https://example.com/a**“b”**c) 和 2 * 3 * 4\n\n```ts\nconst s = "是**“代码”**啊";\n```';
  assert.equal(prepareCjkMarkdown(safeMd).sentinel, '', '代码块、行内代码与 URL 内星号不得误加哨兵');

  // 粘贴识别与表格预览解析
  assert.equal(looksLikeMarkdown('## 标题\n\n- 项一\n- 项二'), true);
  assert.equal(looksLikeMarkdown('这是**“加粗”**和 `code`'), true);
  assert.equal(looksLikeMarkdown('普通一句自然语言，没有格式'), false);
  assert.deepEqual(parseMarkdownTablePreview('| 列1 | 列2 |\n| --- | --- |\n| a | b |'), { headers: ['列1', '列2'], rows: [['a', 'b']] });

  // RichText 接线守卫：保留链接、表格、中文输入规则、智能粘贴与 Shift+Enter 键码
  assert.match(src, /link:\s*\{\s*openOnClick:\s*false/u, 'RichText 须启用只读链接避免切源码丢 URL');
  assert.match(src, /const MarkdownTable = Node\.create/u, 'RichText 须注册 MarkdownTable 防止表格清空');
  assert.match(src, /const CjkMarkdownInput = Extension\.create/u, 'RichText 须注册中文实时 Markdown 输入规则');
  assert.match(src, /looksLikeMarkdown\(plain\)/u, 'RichText 粘贴纯文本须支持 Markdown 解析');
  assert.match(src, /keyCode:\s*13,\s*which:\s*13/u, 'Shift+Enter 合成 Enter 事件须携带 keyCode/which 13');
});

// T789（用户截图 T774）：发完一段多行长消息，输入框清空了却还卡在近半屏高。Composer 在 useLayoutEffect 里按编辑区的 scrollHeight 定高；
// RichText 把外面换的字（发出后清空、换话题的草稿）写进编辑器要早于它，才量得到新字的高。React 先跑子组件的 layout effect、再跑父组件的，
// 所有 layout effect 跑完才跑 useEffect：所以这一步必须是 RichText 里的 useLayoutEffect，RichText 必须是 Composer 画出来的子组件
/** 包住 marker 的那个 hook 叫什么（marker 前面最近的 useEffect( / useLayoutEffect(） */
const hookAround = (code, marker) => {
  const at = code.indexOf(marker);
  assert.ok(at > 0, `找不到 ${marker}`);
  const before = code.slice(0, at);
  const eff = before.lastIndexOf('useEffect(');
  const lay = before.lastIndexOf('useLayoutEffect(');
  return lay > eff ? 'useLayoutEffect' : 'useEffect';
};
test('外面换的字先写进编辑器；输入框不钉死高度（T1081）：发出后清空，输入框自己回到一行高', () => {
  assert.equal(hookAround(src, 'editor.commands.setContent(value'), 'useLayoutEffect', 'RichText 同步外部 value 要在 layout effect 里');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  // 以前每个按键把编辑区高度量出来写死在 style.height 上（T789 清空后卡在半屏高）；现在只设上限，编辑区随内容自己长高、清空就缩回
  assert.doesNotMatch(composer, /el\.style\.height = `\$\{Math\.min\(el\.scrollHeight/u);
  assert.match(composer, /el\.style\.maxHeight = `\$\{max\}px`;/u);
  assert.match(composer, /if \(liveRich \|\| fieldSizing\) el\.style\.height = '';/u);
  assert.match(composer, /\}, \[big, desktop, mode, liveRich, room, att\.items\.length, richReady\]\);/u, '上限不随每个按键重算');
  assert.match(composer, /<RichLazy\b/u, '编辑器按需加载，仍是 Composer 画出来的子组件');
});

test('电脑第一次点输入框不丢焦点（T1253）：编辑器挂上以后才建，加载期间文本框留在原处，挂好再把焦点接过去', () => {
  // 渲染时就建（immediatelyRender: true）的编辑器会被 useEditor 在 1ms 后当成没挂上销毁：Suspense 显出来那一轮渲染被切片时正好赶上，
  // 后面再碰就报 view 不可用、commands 读不到，整块退回文本框，第一次点进来的焦点和打的字都丢了
  assert.match(src, /immediatelyRender: false/u);
  assert.doesNotMatch(src, /immediatelyRender: true/u);
  assert.match(src, /cb\.current\.onShown\?\.\(\)/u, '编辑器建好、挂进页面才告诉外面');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.doesNotMatch(composer, /fallback=\{textArea\}/u, '不再拿另一个文本框当占位（换了元素，焦点就丢）');
  assert.match(composer, /\{liveRich \? null : textArea\}/u, '文本框在第一格，编辑器挂好前一直是同一个元素');
  assert.match(composer, /hidden=\{!richLive\}/u, '编辑器挂好前藏着');
  assert.match(composer, /document\.activeElement === localRef\.current\) focusRich\.current = true/u, '文本框有焦点才接过去，不抢别处的焦点');
});

test('连续快速发送走命令式 clear/setValue：同步清空并取消 150ms 节流定时器，不依赖 value 回弹', () => {
  assert.match(src, /clear:\s*\(\)\s*=>\s*void/u, 'EditHandle 暴露 clear 命令');
  assert.match(src, /setValue:\s*\(md:\s*string\)\s*=>\s*void/u, 'EditHandle 暴露 setValue 命令');
  assert.match(src, /clear:\s*\(\)\s*=>\s*\{[\s\S]*?cancelTimer\(\)[\s\S]*?ed\.commands\.clearContent\(true\)/u, 'clear 同步调用 clearContent(true) 并取消待执行节流定时器');
  assert.match(src, /setValue:\s*\(md:\s*string\)\s*=>\s*\{[\s\S]*?cancelTimer\(\)/u, 'setValue 取消节流定时器并写入内容');
  const composer = readFileSync(new URL('../client/src/cv/Composer.tsx', import.meta.url), 'utf8');
  assert.match(composer, /rich\.current\?\.clear\(\)/u, 'Composer 清空直接调命令式 clear()');
  assert.match(composer, /rich\.current\?\.setValue\(v\)/u, 'Composer 外部填入直接调命令式 setValue()');
  const conv = readFileSync(new URL('../client/src/cv/Conversation.tsx', import.meta.url), 'utf8');
  assert.match(conv, /input\.current\.setValue\(text\)/u, '排队草稿填入输入框走命令通道');
  const route = readFileSync(new URL('../client/src/cv/useConvRoute.tsx', import.meta.url), 'utf8');
  assert.match(route, /input\.current\.setValue\(v\)/u, '移出点名胶囊改写输入框走命令通道');
});
