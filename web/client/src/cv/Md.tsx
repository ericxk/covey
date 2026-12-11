import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import renderMarkdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Link } from 'react-router-dom';
import { BookmarkPlus } from 'lucide-react';
import { Lru } from '@client/src/lib/lru';
import { useTopicIndexStore, type TopicIndex } from '@client/src/lib/topicIndex';
import { MdTable } from './MdTable';
import { CodeBlock, MdStreamingCtx, RichBody } from './RichBody';
import { hasRich, richBlocks, type RichBlock } from './richBlocks';
import { prepareCjkMarkdown, stripSentinelFromMdast } from './markdownCjk';
import { cleanNodeText, extractTurnContextFromElement, NoteExcerptCtx } from './noteExcerptCtx';
import { decodeCoveyTopicHref } from './artifactModel';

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

const EXCERPT_BLOCK_SELECTOR = '.mdans:not(.mdsaid) .prose p, .mdans:not(.mdsaid) .prose h1, .mdans:not(.mdsaid) .prose h2, .mdans:not(.mdsaid) .prose h3, .mdans:not(.mdsaid) .prose h4';
const EXCERPT_EXCLUDE_SELECTOR = 'pre, table, .a-qa, [data-note-ui="1"]';
const STREAM_THROTTLE_MS = 120;
const REF_DEF_RE = /^\s{0,3}\[[^\]\n]+\]:\s+\S/mu;

function resolveExcerptBlock(target: EventTarget | null, root: HTMLElement): HTMLElement | null {
  if (!(target instanceof Element)) return null;
  if (target.closest(EXCERPT_EXCLUDE_SELECTOR)) return null;
  const blk: HTMLElement | null = target.closest<HTMLElement>(EXCERPT_BLOCK_SELECTOR);
  if (!blk || !root.contains(blk)) return null;
  if (blk.closest(EXCERPT_EXCLUDE_SELECTOR)) return null;
  return blk;
}

/**
 * 容器级委托单共享段落/标题摘录浮标：替代过去在每个 <p>/<h1>–<h4> 内各挂一个有状态组件与 <button><svg>，
 * 长对话立减数千 DOM 节点；悬停或触屏轻点段落时在 .feedwrap 内定位展示唯一一颗浮标，滚动即隐，零滚动布局开销。
 */
export const ExcerptFloat: React.FC<{
  containerRef: React.RefObject<HTMLDivElement | null>;
}> = React.memo(function ExcerptFloat({ containerRef }) {
  const ctx = useContext(NoteExcerptCtx);
  const [active, setActive] = useState<{
    el: HTMLElement;
    isHeading: boolean;
    top: number;
    left: number;
    armed: boolean;
  } | null>(null);
  const activeElRef = useRef<HTMLElement | null>(null);
  const armedRef = useRef<boolean>(false);
  const lastTargetRef = useRef<EventTarget | null>(null);
  activeElRef.current = active?.el ?? null;
  armedRef.current = Boolean(active?.armed);

  const positionBlock = useCallback((blk: HTMLElement, armed: boolean): void => {
    const feed: HTMLDivElement | null = containerRef.current;
    const wrap: HTMLElement | null = feed?.parentElement ?? null;
    if (!feed || !wrap || !blk.isConnected) {
      setActive(null);
      return;
    }
    const feedRect: DOMRect = feed.getBoundingClientRect();
    const wrapRect: DOMRect = wrap.getBoundingClientRect();
    const blkRect: DOMRect = blk.getBoundingClientRect();
    if (blkRect.bottom <= feedRect.top || blkRect.top >= feedRect.bottom) {
      setActive(null);
      return;
    }
    const isHeading: boolean = blk.tagName !== 'P';
    const top: number = Math.max(4, Math.round(blkRect.top - wrapRect.top));
    const left: number = Math.max(8, Math.min(Math.round(wrapRect.width - 72), Math.round(blkRect.right - wrapRect.left - 62)));
    setActive({ el: blk, isHeading, top, left, armed });
  }, [containerRef]);

  useEffect(() => {
    if (!ctx) {
      setActive(null);
      return undefined;
    }
    const feed: HTMLDivElement | null = containerRef.current;
    const wrap: HTMLElement | null = feed?.parentElement ?? null;
    if (!feed || !wrap) return undefined;

    const onPointerMove = (e: PointerEvent): void => {
      if (e.pointerType === 'touch') return;
      if (e.target === lastTargetRef.current) return;
      lastTargetRef.current = e.target;
      if (e.target instanceof Element && e.target.closest('[data-note-ui="1"]')) return;
      const blk: HTMLElement | null = resolveExcerptBlock(e.target, feed);
      if (!blk) {
        if (activeElRef.current && !armedRef.current) setActive(null);
        return;
      }
      if (blk === activeElRef.current) return;
      positionBlock(blk, false);
    };

    const onClick = (e: MouseEvent): void => {
      if ((e.target as Element | null)?.closest('a, button, [data-note-ui="1"]')) return;
      const sel: string = window.getSelection?.()?.toString().trim() ?? '';
      if (sel) return;
      const blk: HTMLElement | null = resolveExcerptBlock(e.target, feed);
      if (!blk) {
        if (activeElRef.current) setActive(null);
        return;
      }
      if (blk === activeElRef.current && armedRef.current) {
        setActive(null);
        return;
      }
      positionBlock(blk, true);
    };

    const onLeave = (): void => {
      lastTargetRef.current = null;
      if (activeElRef.current && !armedRef.current) setActive(null);
    };

    const onScroll = (): void => {
      lastTargetRef.current = null;
      if (activeElRef.current) setActive(null);
    };

    feed.addEventListener('pointermove', onPointerMove, { passive: true });
    feed.addEventListener('click', onClick);
    feed.addEventListener('scroll', onScroll, { passive: true });
    wrap.addEventListener('pointerleave', onLeave);
    return () => {
      feed.removeEventListener('pointermove', onPointerMove);
      feed.removeEventListener('click', onClick);
      feed.removeEventListener('scroll', onScroll);
      wrap.removeEventListener('pointerleave', onLeave);
    };
  }, [ctx, containerRef, positionBlock]);

  if (!ctx || !active) return null;

  const handleExcerpt = (e: React.MouseEvent<HTMLButtonElement>): void => {
    e.preventDefault();
    e.stopPropagation();
    const el: HTMLElement = active.el;
    if (!el.isConnected || el.closest('.mdsaid')) {
      setActive(null);
      return;
    }
    const text: string = cleanNodeText(el);
    if (!text) {
      setActive(null);
      return;
    }
    const meta = extractTurnContextFromElement(el);
    ctx.onExcerpt({
      text,
      ...meta,
      kind: 'paragraph',
    });
    setActive(null);
  };

  return (
    <button
      type="button"
      className="ex-act"
      data-note-ui="1"
      data-testid={active.isHeading ? 'md-heading-excerpt' : 'md-para-excerpt'}
      aria-label={active.isHeading ? '摘录此节标题到笔记' : '摘录此段到笔记'}
      title="记入笔记"
      style={{
        position: 'absolute',
        top: active.top,
        left: active.left,
        zIndex: 12,
        opacity: 1,
        pointerEvents: 'auto',
        marginLeft: 0,
        background: 'var(--surface)',
        borderColor: 'var(--hairline)',
      }}
      onClick={handleExcerpt}
    >
      <BookmarkPlus strokeWidth={1.6} aria-hidden="true" />
      <span className="ex-act-lbl" data-label="摘录" aria-hidden="true" />
    </button>
  );
});

// 组件表放在模块里、引用不变：每秒的快照重画时，表格、代码块不被当成新组件卸载重建（打开的放大弹层、点开的折叠、高亮都留着）
const COMPONENTS = {
  img: ({ alt, ...props }: React.ImgHTMLAttributes<HTMLImageElement>) => <img alt={alt ?? ''} {...props} />,
  // 宽表格：横向滚动框、右缘渐隐、放大弹层、复制、摘录
  table: MdTable,
  // 代码块：语言标签、复制、diff 按行着色、按需高亮
  pre: CodeBlock,
  a: ({ href, children }: { href?: string; children?: React.ReactNode }) => {
    if (href?.startsWith(SCHEME)) {
      const key: string | null = decodeCoveyTopicHref(href);
      if (!key) return <span>{children}</span>;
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

/**
 * 流式 Markdown 稳定块切分：把已闭合的前序块（不在围栏代码块或 <details> 内且后接非缩进块）拆进 stable，
 * 末尾仍在生长的段留在 tail。含引用链接定义时保守不拆块，确保解析语义完整一致。
 */
export function splitStableMarkdownBlocks(body: string): { stable: string[]; tail: string } {
  if (!body || REF_DEF_RE.test(body)) return { stable: [], tail: body };
  const lines: string[] = body.split('\n');
  const stable: string[] = [];
  let cur: string[] = [];
  let fenceChar = '';
  let fenceLen = 0;
  let detailsDepth = 0;

  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];
    if (fenceChar) {
      cur.push(line);
      const closeMatch: RegExpMatchArray | null = line.match(/^\s{0,3}(`{3,}|~{3,})\s*$/u);
      if (closeMatch && closeMatch[1][0] === fenceChar && closeMatch[1].length >= fenceLen) {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }

    const openFence: RegExpMatchArray | null = line.match(/^\s{0,3}(`{3,}|~{3,})/u);
    if (openFence) {
      fenceChar = openFence[1][0];
      fenceLen = openFence[1].length;
      cur.push(line);
      continue;
    }

    if (/<details\b/iu.test(line)) detailsDepth += 1;
    if (/<\/details>/iu.test(line)) detailsDepth = Math.max(0, detailsDepth - 1);

    if (detailsDepth === 0 && /^\s*$/u.test(line)) {
      if (!cur.some((l: string) => l.trim().length > 0)) {
        cur.push(line);
        continue;
      }
      let nextIdx = i + 1;
      while (nextIdx < lines.length && /^\s*$/u.test(lines[nextIdx])) nextIdx += 1;
      if (nextIdx < lines.length && !/^(?: {2,}|\t)/u.test(lines[nextIdx])) {
        const chunk: string = cur.join('\n').trim();
        if (chunk) stable.push(chunk);
        cur = [];
        i = nextIdx - 1;
        continue;
      }
    }
    cur.push(line);
  }

  let tail: string = cur.join('\n');
  if (!tail.trim() && stable.length > 0) {
    const last: string = stable.pop() as string;
    tail = tail ? `${last}\n${tail}` : last;
  }
  return { stable, tail };
}

function useThrottledStreamText(value: string, active: boolean, delayMs: number): string {
  const [shown, setShown] = useState<string>(value);
  const lastAtRef = useRef<number>(0);
  const timerRef = useRef<number>(0);

  useEffect(() => {
    if (!active) {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current);
        timerRef.current = 0;
      }
      lastAtRef.current = 0;
      setShown(value);
      return undefined;
    }
    const now: number = Date.now();
    const elapsed: number = now - lastAtRef.current;
    if (lastAtRef.current === 0 || elapsed >= delayMs) {
      if (timerRef.current) {
        window.clearTimeout(timerRef.current);
        timerRef.current = 0;
      }
      lastAtRef.current = now;
      setShown(value);
      return undefined;
    }
    if (timerRef.current) window.clearTimeout(timerRef.current);
    timerRef.current = window.setTimeout(() => {
      timerRef.current = 0;
      lastAtRef.current = Date.now();
      setShown(value);
    }, delayMs - elapsed);
    return undefined;
  }, [value, active, delayMs]);

  useEffect(() => () => {
    if (timerRef.current) {
      window.clearTimeout(timerRef.current);
      timerRef.current = 0;
    }
  }, []);

  return active ? shown : value;
}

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

function renderText(text: string, said: boolean, idx: TopicIndex | null, cacheable = true, breaks = false): React.ReactNode {
  const sig: string = idx ? idx.sig : '';
  const k = `${said ? 's' : breaks ? 'b' : 'a'}${text}`;
  if (cacheable) {
    const hit: Cached | undefined = cache.get(k);
    if (hit && hit.sig === sig) return hit.node;
  }
  const byNumber: ReadonlyMap<number, string> = idx ? idx.byNumber : new Map<number, string>();
  const prepared = prepareCjkMarkdown(text);
  const plugin = () => (tree: MdNode) => {
    if (prepared.sentinel) stripSentinelFromMdast(tree, prepared.sentinel);
    if (byNumber.size) linkify(tree, byNumber);
    if (said || breaks) softBreaks(tree);
  };
  const node: React.ReactNode = (
    <div className="prose max-w-none dark:prose-invert wrap-anywhere">
      {renderMarkdown({ children: prepared.text, remarkPlugins: [remarkGfm, plugin], urlTransform, components: COMPONENTS })}
    </div>
  );
  if (cacheable) cache.set(k, { sig, node });
  return node;
}

const MdBlock = React.memo(function MdBlock({
  text,
  said,
  breaks,
  idx,
  cacheable,
}: {
  text: string;
  said: boolean;
  breaks: boolean;
  idx: TopicIndex | null;
  cacheable: boolean;
}) {
  const blocks: RichBlock[] | null = useMemo(() => (said || !hasRich(text) ? null : richBlocks(text)), [text, said]);
  const render = useCallback(
    (md: string): React.ReactNode => renderText(md, said, idx, cacheable, breaks),
    [said, idx, cacheable, breaks],
  );
  return <>{blocks ? <RichBody blocks={blocks} render={render} /> : render(text)}</>;
});

/** said：你说的话（气泡、时间线里你说的那行、输入框的预览），换行照写的保留，字号和留白收紧；不认富文本块（贴进来的日志不变样）。
 * breaks：仅开启单个换行保留为换行（用于聊天结构化卡片等，不改字号、不关闭富文本块）。
 * 回答里的富文本块（提示框、折叠块、指标条）切开来画，块里的 Markdown 还是这里画；streaming 时按已闭合块缓存、末块节流且不污染全局 LRU。
 * 不订阅快照：编号表只在正文里有 T 号时才订阅，表换了（新编号的话题）才重画 */
const MdInner: React.FC<{
  body: string;
  dim?: boolean;
  said?: boolean;
  breaks?: boolean;
  streaming?: boolean;
  cacheable?: boolean;
}> = ({
  body,
  dim,
  said,
  breaks = false,
  streaming = false,
  cacheable = true,
}) => {
  const linked: boolean = HAS_T.test(body);
  const idx: TopicIndex | null = useTopicIndexStore((s: TopicIndex) => (linked ? s : null));
  const split = useMemo(
    () => (streaming && !said ? splitStableMarkdownBlocks(body) : null),
    [body, streaming, said],
  );
  const throttledTail: string = useThrottledStreamText(split ? split.tail : body, Boolean(split), STREAM_THROTTLE_MS);
  const blocks: RichBlock[] | null = useMemo(
    () => (split || said || !hasRich(body) ? null : richBlocks(body)),
    [split, body, said],
  );
  const render = useCallback(
    (text: string): React.ReactNode => renderText(text, !!said, idx, cacheable, Boolean(breaks)),
    [said, idx, cacheable, breaks],
  );
  const content: React.ReactNode = split ? (
    <>
      {split.stable.map((chunk: string, i: number) => (
        <MdBlock key={i} text={chunk} said={false} breaks={Boolean(breaks)} idx={idx} cacheable={cacheable} />
      ))}
      {throttledTail ? (
        <MdStreamingCtx.Provider value={true}>
          <MdBlock text={throttledTail} said={false} breaks={Boolean(breaks)} idx={idx} cacheable={false} />
        </MdStreamingCtx.Provider>
      ) : null}
    </>
  ) : blocks ? (
    <RichBody blocks={blocks} render={render} />
  ) : (
    render(body)
  );
  return (
    <div className={said ? 'mdans mdsaid' : 'mdans'} style={dim ? { opacity: 0.75 } : undefined}>
      {said ? <NoteExcerptCtx.Provider value={null}>{content}</NoteExcerptCtx.Provider> : content}
    </div>
  );
};
export const Md = React.memo(MdInner);
