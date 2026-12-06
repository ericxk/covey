/**
 * 构建完照浏览器的规矩核一遍样式层的先后（docs/ui.md 样式分层与设计令牌）。托管和自托管两份构建配置都用它。
 *
 * 浏览器按“第一次出现”排 @layer 的先后，要看页面上第一张写到层的样式表是怎么写的。托管那份构建把旧样式表拆进了好几个分块，
 * index.html 里 memoryCenter 那块排在主样式表前面、一开头就是 @layer legacy{…}，legacy 成了最底下的一层，被 Tailwind base 层的
 * reset 压住，整站内外边距都没了；自托管只有一张样式表，只在自托管上比改前改后看不出来。现在每张样式表开头都写着 layers.css
 * 那句声明（scripts/layer-order.cjs；压缩时会去掉这张样式表最后用到的层后面那几个名字，留下的总是声明的开头一段），这里在构建末尾核：
 * - 每张样式表里的层按出现先后是不是 layers.css 声明的开头一段（哪张先挂上来层的先后都对）；
 * - index.html 里的样式（内联 <style> 和 <link rel=stylesheet>，按出现先后）走下来层的先后和 layers.css 一样；
 * - 有没有 layers.css 没写的层（会排到 state 后面、压过所有层）、没进层的全局 reset（通配符、标签上改内外边距，压过所有层）。
 * 有一条不对，构建直接失败。
 */
import path from 'node:path';
import postcss, { type AtRule, type ChildNode, type Container, type Rule } from 'postcss';
import type { Plugin } from 'vite';
import layerOrderCss from './scripts/layer-order.cjs';

/** layers.css 声明的层，按先后 */
export const DECLARED: readonly string[] = layerOrderCss.NAMES;

/** <head> 里按出现先后的样式：内联 <style> 的内容，<link rel="stylesheet"> 的地址 */
export function headSheets(html: string): Array<{ css: string } | { href: string }> {
  const out: Array<{ css: string } | { href: string }> = [];
  const re = /<style\b[^>]*>([\s\S]*?)<\/style>|<link\b([^>]*)>/giu;
  for (const m of html.matchAll(re)) {
    if (m[1] !== undefined) {
      out.push({ css: m[1] });
      continue;
    }
    const attrs: string = m[2];
    if (!/\brel\s*=\s*["']?stylesheet\b/iu.test(attrs)) continue;
    const href: RegExpMatchArray | null = /\bhref\s*=\s*["']?([^"'\s>]+)/iu.exec(attrs);
    if (href) out.push({ href: href[1] });
  }
  return out;
}

const insideLayer = (node: ChildNode): boolean => {
  for (let p: Container | undefined = node.parent as Container | undefined; p && p.type !== 'root'; p = p.parent as Container | undefined) {
    if (p.type === 'atrule' && ((p as AtRule).name === 'layer' || /keyframes$/u.test((p as AtRule).name))) return true;
  }
  return false;
};

/** 一张样式表里第一次写到的顶层 @layer 名字，按出现先后（声明和带内容的都算；嵌在别的层里的子层不算） */
export function layersIn(css: string): string[] {
  const out: string[] = [];
  postcss.parse(css).walkAtRules('layer', (at: AtRule) => {
    if (insideLayer(at)) return;
    const names: string[] = at.nodes ? [at.params.trim() || '<匿名层>'] : at.params.split(',').map((s: string) => s.trim());
    for (const n of names) if (!out.includes(n)) out.push(n);
  });
  return out;
}

/** 没进层的全局 reset：选择器里没有类、id、属性（只有通配符、标签、:root、伪类伪元素），又改了外边距或内边距。没进层的样式压过所有层 */
export function unlayeredResets(css: string): string[] {
  const out: string[] = [];
  postcss.parse(css).walkRules((r: Rule) => {
    if (insideLayer(r)) return;
    if (r.selectors.some((s: string) => /[.#[]/u.test(s))) return;
    if (r.nodes.some((d: ChildNode) => d.type === 'decl' && /^(?:margin|padding)/u.test(d.prop))) out.push(r.selector);
  });
  return out;
}

/**
 * 构建出来的页面层序对不对：declared 是 layers.css 声明的层，html 是 index.html，css 是全部样式表（文件名 → 内容）。
 * 返回问题清单，空的就是对的。
 */
export function layerProblems(declared: readonly string[], html: string, css: ReadonlyMap<string, string>): string[] {
  const byName = new Map<string, string>([...css].map(([file, text]) => [path.basename(file), text]));
  const order: string[] = [];
  for (const sheet of headSheets(html)) {
    const text: string | undefined = 'css' in sheet ? sheet.css : byName.get(path.basename(sheet.href.split('?')[0]));
    if (text === undefined) continue;
    for (const n of layersIn(text)) if (!order.includes(n)) order.push(n);
  }
  const problems: string[] = [];
  if (order.filter((n: string) => declared.includes(n)).join(',') !== declared.join(',')) {
    problems.push(`页面上层的先后是 ${order.join(' → ') || '（没有）'}，layers.css 写的是 ${declared.join(' → ')}`);
  }
  for (const [file, text] of css) {
    const layers: string[] = layersIn(text);
    if (layers.join(',') !== declared.slice(0, layers.length).join(',')) {
      problems.push(`${file} 里层的先后是 ${layers.join(' → ')}，不是 layers.css 声明的开头一段：它先挂上来时层的先后就乱了`);
    }
    const extra: string[] = layers.filter((n: string) => !declared.includes(n));
    if (extra.length) problems.push(`${file} 用了 layers.css 没写的层 ${extra.join('、')}：它们会排到 state 后面、压过所有层`);
    const resets: string[] = unlayeredResets(text);
    if (resets.length) problems.push(`${file} 有没进层的全局 reset（${resets.slice(0, 3).join('；')}${resets.length > 3 ? ` 等 ${resets.length} 条` : ''}）：会压过所有层`);
  }
  return problems;
}

export function layerOrder(): Plugin {
  return {
    name: 'covey-layer-order',
    writeBundle(_options, bundle) {
      // 托管构建的 index.html 在构建结果里叫 client/index.html（它的预设最后才挪到外层并压缩，压缩不改样式表的先后）
      const page = Object.values(bundle).find((out) => out.type === 'asset' && path.basename(out.fileName) === 'index.html');
      if (!page || page.type !== 'asset') this.error('样式层序检查（vite-layer-order.ts）：构建结果里没有 index.html');
      const css = new Map<string, string>();
      for (const out of Object.values(bundle)) {
        if (out.type === 'asset' && out.fileName.endsWith('.css')) css.set(out.fileName, String(out.source));
      }
      const problems: string[] = layerProblems(DECLARED, String(page.source), css);
      if (problems.length) this.error(`样式层序检查没过（vite-layer-order.ts）：\n- ${problems.join('\n- ')}`);
    },
  };
}
