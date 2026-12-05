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
