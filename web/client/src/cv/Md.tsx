import React, { useMemo } from 'react';
import renderMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Link } from 'react-router-dom';
import { Lru } from '@client/src/lib/lru';
import { useTopicIndexStore, type TopicIndex } from '@client/src/lib/topicIndex';
import { MdTable } from './MdTable';
import { CodeBlock, RichBody } from './RichBody';
import { hasRich, richBlocks, type RichBlock } from './richBlocks';
import { prepareCjkMarkdown, stripSentinelFromMdast } from './markdownCjk';

interface MdNode {
  type: string;
  value?: string;
  url?: string;
  children?: MdNode[];
}
const SKIP: readonly string[] = ['code', 'inlineCode', 'link', 'linkReference', 'definition', 'html'];
const T_NUMBER = /\bT(\d{1,6})\b/gu;
const SCHEME = 'covey-topic:';

/** 把正文里的 T12 变成指向那个话题的链接（快照里查得到的才变；代码块不转） */
function linkify(node: MdNode, byNumber: ReadonlyMap<number, string>): void {
  if (!node.children || SKIP.includes(node.type)) return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type !== 'text' || !child.value) {
      linkify(child, byNumber);
      out.push(child);
      continue;
    }
    const text: string = child.value;
    let last = 0;
    for (const m of text.matchAll(T_NUMBER)) {
      const key: string | undefined = byNumber.get(Number(m[1]));
      if (!key || m.index === undefined) continue;
      if (m.index > last) out.push({ type: 'text', value: text.slice(last, m.index) });
      out.push({ type: 'link', url: `${SCHEME}${encodeURIComponent(key)}`, children: [{ type: 'text', value: m[0] }] });
      last = m.index + m[0].length;
    }
    if (last === 0) out.push(child);
    else if (last < text.length) out.push({ type: 'text', value: text.slice(last) });
  }
  node.children = out;
}

/** 你说的话（T616）：单个换行保留成换行（Markdown 本来把它并进一段），代码里的不动 */
function softBreaks(node: MdNode): void {
  if (!node.children || node.type === 'code' || node.type === 'inlineCode') return;
  const out: MdNode[] = [];
  for (const child of node.children) {
    if (child.type === 'text' && child.value?.includes('\n')) {
      child.value.split(/\r?\n/u).forEach((part: string, i: number) => {
        if (i) out.push({ type: 'break' });
        if (part) out.push({ type: 'text', value: part });
      });
      continue;
    }
    softBreaks(child);
    out.push(child);
  }
  node.children = out;
}

const urlTransform = (url: string): string => (url.startsWith(SCHEME) ? url : defaultUrlTransform(url));

// 组件表放在模块里、引用不变：每秒的快照重画时，表格、代码块不被当成新组件卸载重建（打开的放大弹层、点开的折叠、高亮都留着）
const COMPONENTS = {
  img: ({ alt, ...props }: React.ImgHTMLAttributes<HTMLImageElement>) => <img alt={alt ?? ''} {...props} />,
  // 宽表格：横向滚动框、右缘渐隐、放大弹层、复制
  table: MdTable,
  // 代码块：语言标签、复制、diff 按行着色、按需高亮（T943）
  pre: CodeBlock,
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
    if (href?.startsWith(SCHEME)) {
      const key: string = decodeURIComponent(href.slice(SCHEME.length));
      // 真实的路由地址：能新标签打开、能复制链接；普通点击由路由接管
      return <Link to={`/topics/${encodeURIComponent(key)}`}>{children}</Link>;
    }
    return (
      <a href={href} target="_blank" rel="noreferrer">
        {children}
      </a>
    );
  },
} as const;

/** 正文里有没有像 T12 这样的编号（没有就和编号表无关：表换了也不用重画、缓存也不用分版本） */
const HAS_T = /\bT\d{1,6}\b/u;

/**
 * 渲染结果按正文缓存（T1081）：react-markdown 自己不缓存，以前同一段话每次重画（快照一变、回到大厅重新挂上）都要整段重新解析、
 * 跑 remark-gfm 和插件、再转成 React 元素。现在同一段正文（同样的“你说的”画法、同一张编号表）只解析一次，之后直接拿上次的元素；
 * 元素是不可变的描述，可以在几处、几次挂载里复用。最多留 MD_CACHE 段。
 */
export const MD_CACHE = 400;
interface Cached {
  /** 编号表的签名（正文里没有 T 号时是空串：和表无关） */
  sig: string;
  node: React.ReactNode;
}
const cache = new Lru<string, Cached>(MD_CACHE);

function renderText(text: string, said: boolean, idx: TopicIndex | null): React.ReactNode {
  const sig: string = idx ? idx.sig : '';
  const k = `${said ? 's' : 'a'}${text}`;
  const hit: Cached | undefined = cache.get(k);
  if (hit && hit.sig === sig) return hit.node;
  const byNumber: ReadonlyMap<number, string> = idx ? idx.byNumber : new Map<number, string>();
  const prepared = prepareCjkMarkdown(text);
  const plugin = () => (tree: MdNode) => {
    if (prepared.sentinel) stripSentinelFromMdast(tree, prepared.sentinel);
    if (byNumber.size) linkify(tree, byNumber);
    if (said) softBreaks(tree);
  };
  const node: React.ReactNode = (
    <div className="prose max-w-none dark:prose-invert break-words">
      {renderMarkdown({ children: prepared.text, remarkPlugins: [remarkGfm, plugin], urlTransform, components: COMPONENTS })}
    </div>
  );
  cache.set(k, { sig, node });
  return node;
}

/** said：你说的话（气泡、时间线里你说的那行、输入框的预览），换行照写的保留，字号和留白收紧；不认富文本块（贴进来的日志不变样）。
 * 回答里的富文本块（提示框、折叠块、指标条，T943）切开来画，块里的 Markdown 还是这里画。
 * 不订阅快照（T1081）：编号表只在正文里有 T 号时才订阅，表换了（新编号的话题）才重画 */
const MdInner: React.FC<{ body: string; dim?: boolean; said?: boolean }> = ({ body, dim, said }) => {
  const linked: boolean = HAS_T.test(body);
  const idx: TopicIndex | null = useTopicIndexStore((s: TopicIndex) => (linked ? s : null));
  const blocks: RichBlock[] | null = useMemo(() => (said || !hasRich(body) ? null : richBlocks(body)), [body, said]);
  const render = (text: string): React.ReactNode => renderText(text, !!said, idx);
  return (
    <div className={said ? 'mdans mdsaid' : 'mdans'} style={dim ? { opacity: 0.75 } : undefined}>
      {blocks ? <RichBody blocks={blocks} render={render} /> : render(body)}
    </div>
  );
};
export const Md = React.memo(MdInner);
