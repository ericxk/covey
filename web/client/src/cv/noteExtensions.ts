/**
 * 旁栏精读笔记专用 TipTap 3 节点扩展：
 * - NoteAnchor：无损解析并渲染 <!-- anchor seq=... topic=... label=... snippet=... --> 为可点回跳条；
 * - NoteArchive：无损解析并渲染「--- 上次汇总已发给 ... ---」为浅色归档分隔线。
 */
import { Node } from '@tiptap/core';
import type { DOMOutputSpec } from '@tiptap/pm/model';
import { formatAnchorComment, parseAnchorComment } from './noteModel';

const ANCHOR_BLOCK_RE = /^<!--\s*anchor\s+([^\r\n]*?)-->[ \t]*(?:\r?\n|$)/u;
const ARCHIVE_BLOCK_RE = /^---\s*(上次汇总已发给[^\r\n]*?)\s*(?:---)?[ \t]*(?:\r?\n|$)/u;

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
