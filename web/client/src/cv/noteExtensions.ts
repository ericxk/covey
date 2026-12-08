/**
 * 旁栏精读笔记专用 TipTap 3 节点扩展：
 * - NoteParagraph / NoteRichStarterKit：普通段落序列化时保护行首块级语法标记（1. / # / - / + / --- / ===），避免往返二次解析漂移；
 * - NoteAnchor：无损解析并渲染 <!-- anchor seq=... topic=... label=... snippet=... --> 为可点回跳条；
 * - NoteSentMark：无损解析并渲染 <!-- covey-sent target=... time=... --> 为原位已汇总微签（不重排条目顺序）；
 * - NoteArchive：无损解析并渲染「--- 上次汇总已发给 ... ---」为浅色归档分隔线。
 */
import { Node, decodeHtmlEntities, type JSONContent, type MarkdownRendererHelpers, type RenderContext } from '@tiptap/core';
import type { DOMOutputSpec } from '@tiptap/pm/model';
import StarterKit, { type StarterKitOptions } from '@tiptap/starter-kit';
import {
  escapeBlockStartMarker,
  formatAnchorComment,
  parseAnchorComment,
  parseSentMarker,
} from './noteModel';

const ANCHOR_BLOCK_RE = /^<!--\s*anchor\s+([^\r\n]*?)-->[ \t]*(?:\r?\n|$)/u;
const SENT_MARK_BLOCK_RE = /^<!--\s*covey-sent\s+([^\r\n]*?)-->[ \t]*(?:\r?\n|$)/u;
const ARCHIVE_BLOCK_RE = /^---\s*(上次汇总已发给[^\r\n]*?)\s*(?:---)?[ \t]*(?:\r?\n|$)/u;

/** 笔记专用 StarterKit：保留行内代码与加粗/斜体共存，并保护普通段落行首块级语法记号，实现摘录零漂移往返 */
export const NoteRichStarterKit = StarterKit.extend({
  addExtensions() {
    return (this.parent?.() ?? []).map((ext) => {
      if (ext.name === 'code') return ext.extend({ excludes: 'code' });
      if (ext.name === 'link') {
        return ext.extend({
          parseMarkdown(token: Record<string, unknown>, helpers: { applyMark: (name: string, content: JSONContent[], attrs?: Record<string, unknown>) => JSONContent; parseInline: (tokens: unknown[]) => JSONContent[]; createTextNode: (text: string) => JSONContent }) {
            const raw: string = typeof token.raw === 'string' ? token.raw : '';
            // 仅把显式 Markdown 链接 [text](url) 与 <url> 转为 link mark；Marked 猜测的裸文本 GFM autolink 保持纯文本，防误吞 HTML 属性与摘录原文
            if (raw && !raw.startsWith('[') && !raw.startsWith('<')) {
              // Marked 切裸链接时不认反斜杠转义，`Python\_(` 里的 `\` 会原样进正文，序列化再转义一次，每次往返反斜杠翻倍。
              // 这里按 CommonMark 把转义还原成字符。链接末尾落单的反斜杠转义的是被 Marked 退回到链接外的标点
              // （`foo\_` 切成 `foo\` 和 `_`），一并去掉；我们自己序列化出来的字面反斜杠总是成对的。
              const body: string = /(?<!\\)(?:\\\\)*\\$/u.test(raw) ? raw.slice(0, -1) : raw;
              return [helpers.createTextNode(decodeHtmlEntities(body.replace(/\\([!-/:-@[-`{-~])/gu, '$1')))];
            }
            return helpers.applyMark('link', helpers.parseInline(Array.isArray(token.tokens) ? token.tokens : []), {
              href: token.href,
              title: token.title || null,
            });
          },
        });
      }
      if (ext.name === 'paragraph') {
        return ext.extend({
          renderMarkdown(node: JSONContent, helpers: MarkdownRendererHelpers, ctx: RenderContext): string {
            if (!node) return '';
            const content: JSONContent[] = Array.isArray(node.content) ? node.content : [];
            if (content.length === 0) {
              const prev = ctx?.previousNode;
              const prevContent = Array.isArray(prev?.content) ? prev.content : [];
              return prev?.type === 'paragraph' && prevContent.length === 0 ? '&nbsp;' : '';
            }
            const rendered: string = helpers.renderChildren(content);
            return rendered
              .split('\n')
              .map((line: string) => escapeBlockStartMarker(line))
              .join('\n');
          },
        });
      }
      return ext;
    });
  },
});

/** NoteEditor 给 NoteRichStarterKit 的配置；往返单测按同一份配置起编辑器 */
export const NOTE_STARTER_OPTIONS: Partial<StarterKitOptions> = {
  link: { openOnClick: true, autolink: true, linkOnPaste: false },
  underline: false,
};

export const NoteAnchor = Node.create({
  name: 'noteAnchor',
  group: 'block',
  atom: true,
  selectable: true,
  draggable: false,
  addAttributes() {
    return {
      seq: { default: 0 },
      topicKey: { default: '' },
      label: { default: '' },
      snippet: { default: '' },
    };
  },
  parseHTML() {
    return [
      {
        tag: 'div[data-note-anchor-seq]',
        getAttrs: (el: HTMLElement | string) => {
          if (typeof el === 'string') return false;
          return {
            seq: Number(el.getAttribute('data-note-anchor-seq') ?? 0),
            topicKey: el.getAttribute('data-note-anchor-topic') ?? '',
            label: el.getAttribute('data-note-anchor-label') ?? '',
            snippet: el.getAttribute('data-note-anchor-snippet') ?? '',
          };
        },
      },
    ];
  },
  renderHTML({ node }): DOMOutputSpec {
    const seq: number = Number(node.attrs.seq ?? 0);
    const topicKey: string = String(node.attrs.topicKey ?? '');
    const label: string = String(node.attrs.label ?? '') || (seq > 0 ? `第 ${seq} 轮` : '摘录');
    const snippet: string = String(node.attrs.snippet ?? '');
    return [
      'div',
      {
        class: 'nr-anchor',
        contenteditable: 'false',
        'data-note-anchor-seq': String(seq),
        'data-note-anchor-topic': topicKey,
        'data-note-anchor-label': label,
        'data-note-anchor-snippet': snippet,
        'data-testid': 'note-anchor-chip',
      },
      [
        'button',
        {
          type: 'button',
          class: 'nr-anchor-btn',
          'data-note-jump': '1',
          title: `跳回原文：${label}`,
        },
        `↩ ${label}`,
      ],
    ];
  },
  renderText({ node }) {
    const seq: number = Number(node.attrs.seq ?? 0);
    const label: string = String(node.attrs.label ?? '') || (seq > 0 ? `第 ${seq} 轮` : '摘录');
    return `↩ ${label}`;
  },
  markdownTokenName: 'noteAnchor',
  markdownTokenizer: {
    name: 'noteAnchor',
    level: 'block',
    start: (src: string) => src.indexOf('<!-- anchor'),
    tokenize(src: string) {
      const m = ANCHOR_BLOCK_RE.exec(src);
      if (!m) return undefined;
      const parsed = parseAnchorComment(m[0].trim());
      if (!parsed) return undefined;
      return {
        type: 'noteAnchor',
        raw: m[0],
        seq: parsed.seq,
        topicKey: parsed.topicKey ?? '',
        label: parsed.label,
        snippet: parsed.snippet,
      };
    },
  },
  parseMarkdown: (token: Record<string, unknown>) => ({
    type: 'noteAnchor',
    attrs: {
      seq: Number(token.seq ?? 0),
      topicKey: String(token.topicKey ?? ''),
      label: String(token.label ?? ''),
      snippet: String(token.snippet ?? ''),
    },
  }),
  renderMarkdown: (node: { attrs?: Record<string, unknown> }) => {
    const a = node.attrs ?? {};
    return formatAnchorComment({
      seq: Number(a.seq ?? 0),
      topicKey: String(a.topicKey ?? '') || undefined,
      label: String(a.label ?? ''),
      snippet: String(a.snippet ?? ''),
    });
  },
});

export const NoteArchive = Node.create({
  name: 'noteArchive',
  group: 'block',
  atom: true,
  selectable: true,
  draggable: false,
  addAttributes() {
    return {
      label: { default: '上次汇总已发送' },
    };
  },
  parseHTML() {
    return [
      {
        tag: 'div[data-note-archive]',
        getAttrs: (el: HTMLElement | string) =>
          typeof el === 'string' ? false : { label: el.getAttribute('data-note-archive') ?? '' },
      },
    ];
  },
  renderHTML({ node }): DOMOutputSpec {
    const label: string = String(node.attrs.label ?? '上次汇总已发送');
    return [
      'div',
      {
        class: 'nr-archive',
        contenteditable: 'false',
        role: 'separator',
        'data-note-archive': label,
        'data-testid': 'note-archive-divider',
      },
      ['span', { class: 'nr-archive-lbl' }, label],
    ];
  },
  renderText({ node }) {
    return `--- ${String(node.attrs.label ?? '上次汇总已发送')} ---`;
  },
  markdownTokenName: 'noteArchive',
  markdownTokenizer: {
    name: 'noteArchive',
    level: 'block',
    start: (src: string) => src.indexOf('--- 上次汇总已发给'),
    tokenize(src: string) {
      const m = ARCHIVE_BLOCK_RE.exec(src);
      if (!m) return undefined;
      return {
        type: 'noteArchive',
        raw: m[0],
        label: m[1].trim(),
      };
    },
  },
  parseMarkdown: (token: Record<string, unknown>) => ({
    type: 'noteArchive',
    attrs: { label: String(token.label ?? '上次汇总已发送') },
  }),
  renderMarkdown: (node: { attrs?: Record<string, unknown> }) =>
    `--- ${String(node.attrs?.label ?? '上次汇总已发送')} ---`,
});

export const NoteSentMark = Node.create({
  name: 'noteSentMark',
  group: 'block',
  atom: true,
  selectable: true,
  draggable: false,
  addAttributes() {
    return {
      target: { default: '已汇总' },
      time: { default: '' },
    };
  },
  parseHTML() {
    return [
      {
        tag: 'div[data-note-sent-target]',
        getAttrs: (el: HTMLElement | string) => {
          if (typeof el === 'string') return false;
          return {
            target: el.getAttribute('data-note-sent-target') ?? '已汇总',
            time: el.getAttribute('data-note-sent-time') ?? '',
          };
        },
      },
    ];
  },
  renderHTML({ node }): DOMOutputSpec {
    const target: string = String(node.attrs.target ?? '已汇总');
    const time: string = String(node.attrs.time ?? '');
    const text: string = time ? `已发给 ${target} · ${time}` : `已发给 ${target}`;
    return [
      'div',
      {
        class: 'nr-sent-mark',
        contenteditable: 'false',
        'data-note-sent-target': target,
        'data-note-sent-time': time,
        'data-testid': 'note-sent-mark',
      },
      ['span', { class: 'nr-sent-mark-lbl' }, text],
    ];
  },
  renderText({ node }) {
    const target: string = String(node.attrs.target ?? '已汇总');
    const time: string = String(node.attrs.time ?? '');
    return time ? `已发给 ${target} · ${time}` : `已发给 ${target}`;
  },
  markdownTokenName: 'noteSentMark',
  markdownTokenizer: {
    name: 'noteSentMark',
    level: 'block',
    start: (src: string) => src.indexOf('<!-- covey-sent'),
    tokenize(src: string) {
      const m = SENT_MARK_BLOCK_RE.exec(src);
      if (!m) return undefined;
      const parsed = parseSentMarker(m[0].trim());
      if (!parsed) return undefined;
      return {
        type: 'noteSentMark',
        raw: m[0],
        target: parsed.target,
        time: parsed.time,
      };
    },
  },
  parseMarkdown: (token: Record<string, unknown>) => ({
    type: 'noteSentMark',
    attrs: {
      target: String(token.target ?? '已汇总'),
      time: String(token.time ?? ''),
    },
  }),
  renderMarkdown: (node: { attrs?: Record<string, unknown> }) => {
    const target: string = String(node.attrs?.target ?? '已汇总').replace(/\s+/gu, ' ').trim() || '当前话题';
    const time: string = String(node.attrs?.time ?? '').trim();
    return time
      ? `<!-- covey-sent target=${encodeURIComponent(target)} time=${time} -->`
      : `<!-- covey-sent target=${encodeURIComponent(target)} -->`;
  },
});
