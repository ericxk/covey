/**
 * 旁栏精读笔记的纯领域模型（零 React / DOM / 网络依赖，供组件与 node:test 单测共用）：
 * - 锚点注释（<!-- anchor ... -->）与归档分隔线（--- 上次汇总已发给 ... ---）无损编解码；
 * - 块计数与未发条目计数严格对齐后端 covey/core/notes.py:_scan_note_blocks；
 * - 未发条目拆分、按勾选子集汇总发送并在笔记中插入归档分隔线（保留完整历史、未勾条目留在分隔线下方）；
 * - 桌面宽屏并排 / 分屏窄窗滑层（<780px）布局计算、飞书文档链接校验与富媒体块中文名映射。
 */
import type { LaunchData, NoteScope, SnapshotProject, SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { tidyMarkdown } from './markdownCjk';

export const NOTES_FROM = 82;
export const NOTE_WIDTH_MIN = 320;
export const NOTE_WIDTH_BASE_MAX = 480;
export const NOTE_WIDTH_MAX = 2400;
export const NOTE_WIDTH_DEFAULT = 400;
export const NOTE_SPLIT_OVERLAY_PX = 780;
export const NOTE_CONVO_MIN_PX = 360;
export const NOTE_WIDTH_MAX_RATIO = 0.65;
export const NOTE_DEBOUNCE_MS = 800;

/** 校验当前 Covey 后端是否支持旁栏笔记（按 NOTES_FROM 契约版本与 settings.ops 双重判定，拦住旧后端避免无用写请求） */
export function isNotesSupported(
  contract: number | undefined,
  ops: readonly string[] | null | undefined,
): boolean {
  if (typeof contract === 'number' && Number.isFinite(contract)) {
    if (contract < NOTES_FROM) return false;
    return ops == null ? true : Array.isArray(ops) && ops.includes('note_op');
  }
  return Array.isArray(ops) && ops.includes('note_op');
}

export interface NoteAnchorInfo {
  seq: number;
  topicKey?: string;
  label: string;
  snippet: string;
}

export interface UnsentNoteEntry {
  id: string;
  index: number;
  preview: string;
  rawMarkdown: string;
  cleanMarkdown: string;
  anchor?: NoteAnchorInfo;
}

export interface NoteRailLayout {
  mode: 'docked' | 'overlay';
  width: number;
  minWidth: number;
  maxWidth: number;
}

const FENCE_RE = /^\s{0,3}(`{3,}|~{3,})/u;
const ANCHOR_LINE_RE = /^\s*<!--\s*anchor\b(.*?)-->\s*$/u;
const SENT_MARKER_RE = /^\s*<!--\s*covey-sent\b(.*?)-->\s*$/u;
const ARCHIVE_COMMENT_RE = /^\s*<!--\s*(?:archive|sent)\b.*?-->\s*$/u;
const ARCHIVE_MARKER_RE = /^\s*---\s*上次汇总已发给[^\r\n]*(?:---)?\s*$/u;
const LIST_ITEM_RE = /^(?:[-*+]|\d+[.)])\s+\S/u;
const FEISHU_DOC_URL_RE = /^https:\/\/[^/\s]+\/(docx|wiki)\/[A-Za-z0-9_-]{8,128}(?:[/?#].*)?$/u;

const RICH_BLOCK_NAMES: Readonly<Record<string, string>> = {
  whiteboard: '画板',
  callout: '高亮块',
  bitable: '多维表格',
  sheet: '电子表格',
  image: '图片',
  file: '附件',
  iframe: '嵌入视图',
  mindnote: '思维笔记',
  diagram: '图表',
  grid: '分栏布局',
  board: '画板',
  synced_block: '同步块',
  isv: '三方组件',
};

export function noteKeyOf(scope: NoteScope, key: string): string {
  return `${scope}:${key}`;
}

/** 计算当前桌面容器下笔记边栏允许拉到的最大宽度：至少 480px，大屏放宽到约 65% 宽且保留对话列 360px 底线 */
export function maxNoteRailWidth(containerWidth: number): number {
  if (!Number.isFinite(containerWidth) || containerWidth <= 0) {
    return NOTE_WIDTH_MAX;
  }
  return Math.max(
    NOTE_WIDTH_BASE_MAX,
    Math.min(
      Math.floor(containerWidth * NOTE_WIDTH_MAX_RATIO),
      Math.floor(containerWidth - NOTE_CONVO_MIN_PX),
    ),
  );
}

export function clampNoteWidth(raw: number, maxWidth: number = NOTE_WIDTH_MAX): number {
  if (!Number.isFinite(raw)) return NOTE_WIDTH_DEFAULT;
  const hi: number = Number.isFinite(maxWidth) && maxWidth >= NOTE_WIDTH_MIN ? Math.round(maxWidth) : NOTE_WIDTH_MAX;
  return Math.max(NOTE_WIDTH_MIN, Math.min(hi, Math.round(raw)));
}

/**
 * 桌面精读边栏布局计算：
 * - 窗格净宽 < 780px：退化为窗格右侧轻滑层（无遮罩），避免把对话区压窄到无法阅读；
 * - 窗格净宽 >= 780px：右侧并排展开，最小 320px，上限动态放宽至容器约 65% 宽且对话列保底 360px。
 */
export function computeNoteRailLayout(containerWidth: number, savedWidth: number): NoteRailLayout {
  const desired: number = clampNoteWidth(savedWidth);
  if (!Number.isFinite(containerWidth) || containerWidth <= 0) {
    return { mode: 'docked', width: desired, minWidth: NOTE_WIDTH_MIN, maxWidth: NOTE_WIDTH_MAX };
  }
  if (containerWidth < NOTE_SPLIT_OVERLAY_PX) {
    const overlayW: number = Math.min(420, Math.max(280, Math.round(containerWidth - 24)));
    return { mode: 'overlay', width: overlayW, minWidth: 280, maxWidth: 420 };
  }
  const maxW: number = maxNoteRailWidth(containerWidth);
  const width: number = Math.max(NOTE_WIDTH_MIN, Math.min(desired, maxW));
  return { mode: 'docked', width, minWidth: NOTE_WIDTH_MIN, maxWidth: maxW };
}

function safeDecode(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

function cleanOneLine(text: string, maxChars: number): string {
  const compact: string = text.replace(/\s+/gu, ' ').trim();
  const chars: string[] = Array.from(compact);
  if (chars.length <= maxChars) return compact;
  return `${chars.slice(0, maxChars).join('')}…`;
}

export function formatAnchorComment(info: NoteAnchorInfo): string {
  const parts: string[] = [`seq=${Math.max(0, Math.round(info.seq))}`];
  if (info.topicKey && /^[0-9a-f]{16,128}$/u.test(info.topicKey)) {
    parts.push(`topic=${info.topicKey}`);
  }
  const cleanLabel: string = info.label.replace(/\s+/gu, ' ').trim();
  if (cleanLabel) parts.push(`label=${encodeURIComponent(cleanLabel)}`);
  const cleanSnippet: string = info.snippet.replace(/\s+/gu, ' ').trim();
  if (cleanSnippet) parts.push(`snippet=${encodeURIComponent(cleanSnippet)}`);
  return `<!-- anchor ${parts.join(' ')} -->`;
}

export function parseAnchorComment(line: string): NoteAnchorInfo | null {
  const m = ANCHOR_LINE_RE.exec(line);
  if (!m) return null;
  const attrs: string = m[1];
  const seq: number = Number(/\bseq=(\d+)/u.exec(attrs)?.[1] ?? 0);
  const topicKey: string | undefined = /\btopic=([0-9a-f]{16,128})/u.exec(attrs)?.[1];
  const rawLabel: string = /\blabel=([^\s]+)/u.exec(attrs)?.[1] ?? '';
  const rawSnippet: string = /\bsnippet=([^\s]+)/u.exec(attrs)?.[1] ?? '';
  const snippet: string = rawSnippet ? safeDecode(rawSnippet) : '';
  const label: string = rawLabel
    ? safeDecode(rawLabel)
    : seq > 0
      ? snippet
        ? `第 ${seq} 轮 · §${cleanOneLine(snippet, 16)}`
        : `第 ${seq} 轮`
      : '摘录';
  return { seq, ...(topicKey ? { topicKey } : {}), label, snippet };
}

/** 部分勾选汇总后对不连续已发条目打上的原位标记（不改变条目顺序、不改锚点指纹，飞书增量同步不误判分叉） */
export interface NoteSentMarkInfo {
  target: string;
  time: string;
}

export function formatSentMarker(targetLabel: string, nowDate: Date = new Date()): string {
  const hh: string = String(nowDate.getHours()).padStart(2, '0');
  const mm: string = String(nowDate.getMinutes()).padStart(2, '0');
  const safeTarget: string = targetLabel.replace(/\s+/gu, ' ').trim() || '当前话题';
  return `<!-- covey-sent target=${encodeURIComponent(safeTarget)} time=${hh}:${mm} -->`;
}

export function parseSentMarker(line: string): NoteSentMarkInfo | null {
  const m = SENT_MARKER_RE.exec(line);
  if (!m) return null;
  const attrs: string = m[1];
  const rawTarget: string = /\btarget=([^\s]+)/u.exec(attrs)?.[1] ?? '';
  const time: string = /\btime=([^\s]+)/u.exec(attrs)?.[1] ?? '';
  return {
    target: rawTarget ? safeDecode(rawTarget) : '已汇总',
    time,
  };
}

/** 转义普通段落行首可能被 Markdown 解析器误判为标题、列表或分隔线的语法记号（供摘录构造与富文本段落序列化共用） */
export function escapeBlockStartMarker(line: string): string {
  if (!line) return '';
  let s: string = line;
  s = s.replace(/^([ \t]*)(#{1,6})(?=[ \t]|$)/u, '$1\\$2');
  s = s.replace(/^([ \t]*)(-{3,}|={3,})([ \t]*)$/u, '$1\\$2$3');
  s = s.replace(/^([ \t]*)([-+])(?=[ \t]|$)/u, '$1\\$2');
  s = s.replace(/^([ \t]*)(\d{1,9})([.)])(?=[ \t]|$)/u, '$1$2\\$3');
  return s;
}

/** 按 TipTap Markdown 序列化与 tidyMarkdown 同款规则转义单行原始摘录，确保生成结果即往返不动点 */
export function escapeExcerptLine(line: string): string {
  if (!line) return '';
  const encoded: string = line
    .replace(/&/gu, '&amp;')
    .replace(/</gu, '&lt;')
    .replace(/>/gu, '&gt;')
    .replace(/([\\`*_[\]~])/gu, '\\$1');
  const blockSafe: string = escapeBlockStartMarker(encoded);
  const trail: string = /[ \t]+$/u.exec(blockSafe)?.[0] ?? '';
  const core: string = trail ? blockSafe.slice(0, -trail.length) : blockSafe;
  const tidied: string = core ? tidyMarkdown(core) : '';
  return `${tidied}${trail}`;
}

/** 将摘录中的转义实体与反斜杠还原为人类可读预览（仅用于底栏待发送列表预览） */
function unescapeExcerptPreview(text: string): string {
  return text
    .replace(/\\([\\*_~`[\]#\-+.()])/gu, '$1')
    .replace(/&lt;/gu, '<')
    .replace(/&gt;/gu, '>')
    .replace(/&amp;/gu, '&');
}

/** 构造一条带回跳锚点的摘录 Markdown（选区、段落或表格共用）；对原始选区/段落转义 HTML 与 Markdown 并保留多行换行 */
export function buildExcerptMarkdown(opts: {
  seq?: number;
  topicKey?: string;
  heading?: string;
  text: string;
  kind?: 'selection' | 'paragraph' | 'table';
}): string {
  const body: string = opts.text.replace(/\r\n?/gu, '\n').trim();
  if (!body) return '';
  const seq: number = typeof opts.seq === 'number' && Number.isFinite(opts.seq) && opts.seq > 0 ? Math.round(opts.seq) : 0;
  const snippetSource: string = opts.kind === 'table'
    ? (body.split('\n').find((l: string) => l.trim().startsWith('|')) ?? body).replace(/\|/gu, ' ').trim()
    : body;
  const snippet: string = cleanOneLine(snippetSource, 40);
  const sectionTag: string = opts.heading?.trim()
    ? cleanOneLine(opts.heading, 18)
    : opts.kind === 'table'
      ? '表格'
      : cleanOneLine(snippetSource, 16);
  const label: string = seq > 0
    ? sectionTag ? `第 ${seq} 轮 · §${sectionTag}` : `第 ${seq} 轮`
    : sectionTag ? `§${sectionTag}` : '摘录';
  const anchorLine: string = seq > 0
    ? formatAnchorComment({ seq, topicKey: opts.topicKey, label, snippet })
    : '';
  if (opts.kind === 'table') {
    return anchorLine ? `${anchorLine}\n${body}` : body;
  }
  const rawLines: string[] = body.split('\n');
  const quotedLines: string[] = rawLines.map((line: string, idx: number) => {
    if (!line.trim()) return '>';
    const escaped: string = escapeExcerptLine(line);
    const nextLine: string | undefined = rawLines[idx + 1];
    const needHardBreak: boolean = nextLine !== undefined && Boolean(nextLine.trim());
    return needHardBreak ? `> ${escaped}  ` : `> ${escaped}`;
  });
  const quoted: string = quotedLines.join('\n');
  return anchorLine ? `${anchorLine}\n${quoted}` : quoted;
}

/** 清理 TipTap 序列化时在已发标记、锚点注释与紧随引文/表格之间多出的空行，保证后端与前端条目计数严格一致；
 *  源码模式打字传 preserveTrailing=true 时只统一换行符，不裁剪文末空格与换行 */
export function tidyNoteMarkdown(markdown: string, opts?: { preserveTrailing?: boolean }): string {
  if (!markdown) return '';
  const normalized: string = markdown.replace(/\r\n?/gu, '\n');
  if (opts?.preserveTrailing) return normalized;
  const lines: string[] = normalized.split('\n');
  const out: string[] = [];
  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];
    out.push(line);
    if (SENT_MARKER_RE.test(line)) {
      let j: number = i + 1;
      while (j < lines.length && !lines[j].trim()) j += 1;
      const next: string | undefined = lines[j];
      if (next && !isArchiveDividerLine(next) && !SENT_MARKER_RE.test(next)) {
        i = j - 1;
      }
      continue;
    }
    if (ANCHOR_LINE_RE.test(line)) {
      let j: number = i + 1;
      while (j < lines.length && !lines[j].trim()) j += 1;
      const next: string | undefined = lines[j];
      if (next && (next.trimStart().startsWith('>') || next.trimStart().startsWith('|'))) {
        i = j - 1;
      }
    }
  }
  return out.join('\n').replace(/\n{3,}/gu, '\n\n').trimEnd();
}

export function isArchiveDividerLine(line: string): boolean {
  return ARCHIVE_COMMENT_RE.test(line) || ARCHIVE_MARKER_RE.test(line);
}

/** 与后端 covey/core/notes.py:_scan_note_blocks 对齐的总条目与未发条目计数，并识别原位已发标记 <!-- covey-sent ... --> */
export function scanNoteBlocks(markdown: string): { itemCount: number; unsentCount: number } {
  if (!markdown || !markdown.trim()) return { itemCount: 0, unsentCount: 0 };
  let fenceChar = '';
  let fenceLen = 0;
  let itemCount = 0;
  let unsentCount = 0;
  let inBlock = false;
  let pendingAnchorSent: boolean | null = null;
  let pendingMarkerSent = false;

  const finishBlock = (): void => {
    if (!inBlock) return;
    itemCount += 1;
    if (pendingAnchorSent !== true) unsentCount += 1;
    inBlock = false;
    pendingAnchorSent = null;
    pendingMarkerSent = false;
  };

  for (const line of markdown.replace(/\r\n?/gu, '\n').split('\n')) {
    const stripped: string = line.trim();
    if (fenceChar) {
      if (stripped.startsWith(fenceChar.repeat(fenceLen)) && stripped.split(fenceChar).join('') === '') {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }
    const fm = FENCE_RE.exec(line);
    if (fm) {
      fenceChar = fm[1][0];
      fenceLen = fm[1].length;
      if (!inBlock) {
        inBlock = true;
        if (pendingMarkerSent) pendingAnchorSent = true;
      }
      continue;
    }
    if (isArchiveDividerLine(line)) {
      finishBlock();
      pendingMarkerSent = false;
      unsentCount = 0;
      continue;
    }
    if (SENT_MARKER_RE.test(line)) {
      finishBlock();
      pendingMarkerSent = true;
      continue;
    }
    const am = ANCHOR_LINE_RE.exec(line);
    if (am) {
      finishBlock();
      const attrs: string = am[1];
      if (attrs.includes('sent=true')) pendingAnchorSent = true;
      else if (attrs.includes('sent=false')) pendingAnchorSent = false;
      else pendingAnchorSent = pendingMarkerSent ? true : null;
      pendingMarkerSent = false;
      inBlock = true;
      continue;
    }
    if (!stripped) {
      finishBlock();
      continue;
    }
    if (stripped.startsWith('<!--') && stripped.endsWith('-->')) {
      continue;
    }
    if (LIST_ITEM_RE.test(line)) {
      if (inBlock && pendingAnchorSent === null) finishBlock();
      if (!inBlock && pendingMarkerSent) {
        pendingAnchorSent = true;
        pendingMarkerSent = false;
      }
      inBlock = true;
      continue;
    }
    if (!inBlock) {
      inBlock = true;
      if (pendingMarkerSent) {
        pendingAnchorSent = true;
        pendingMarkerSent = false;
      }
    }
  }
  finishBlock();
  return { itemCount, unsentCount };
}

function stripAnchorComments(raw: string): string {
  return raw
    .split('\n')
    .filter((line: string) => !ANCHOR_LINE_RE.test(line) && !SENT_MARKER_RE.test(line))
    .join('\n')
    .trim();
}

function stripSentMarkerLines(raw: string): string {
  return raw
    .split('\n')
    .filter((line: string) => !SENT_MARKER_RE.test(line))
    .join('\n')
    .trim();
}

/** 归一化一条笔记块的语义文本，供汇总发送回执期间编辑器二次序列化后的兜底比对 */
function canonicalBlockKey(raw: string): string {
  return stripSentMarkerLines(raw)
    .split('\n')
    .map((line: string) => {
      if (ANCHOR_LINE_RE.test(line)) return line.trim();
      const m = /^(\s*>+\s*)(.*)$/u.exec(line);
      if (m) {
        const inner: string = unescapeExcerptPreview(m[2].replace(/[ \t]+$/u, ''));
        return `> ${inner.trim()}`;
      }
      return unescapeExcerptPreview(line.trim());
    })
    .filter((line: string) => Boolean(line))
    .join('\n');
}

interface TailBlock {
  rawMarkdown: string;
  cleanMarkdown: string;
  anchor?: NoteAnchorInfo;
  sent: boolean;
  sentMarker?: string;
}

function splitTailBlocks(markdown: string): { prefix: string; blocks: TailBlock[] } {
  if (!markdown || !markdown.trim()) return { prefix: '', blocks: [] };
  const lines: string[] = markdown.replace(/\r\n?/gu, '\n').split('\n');
  let fenceChar = '';
  let fenceLen = 0;
  let lastArchiveIdx = -1;
  for (let i = 0; i < lines.length; i += 1) {
    const line: string = lines[i];
    const stripped: string = line.trim();
    if (fenceChar) {
      if (stripped.startsWith(fenceChar.repeat(fenceLen)) && stripped.split(fenceChar).join('') === '') {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }
    const fm = FENCE_RE.exec(line);
    if (fm) {
      fenceChar = fm[1][0];
      fenceLen = fm[1].length;
      continue;
    }
    if (isArchiveDividerLine(line)) {
      lastArchiveIdx = i;
    }
  }

  const prefix: string = lastArchiveIdx >= 0 ? lines.slice(0, lastArchiveIdx + 1).join('\n').trimEnd() : '';
  const tailLines: string[] = lastArchiveIdx >= 0 ? lines.slice(lastArchiveIdx + 1) : lines;

  const blocks: TailBlock[] = [];
  let buf: string[] = [];
  let curAnchor: NoteAnchorInfo | undefined;
  let curSent = false;
  let curSentMarker: string | undefined;
  let pendingSentMarker: string | undefined;
  fenceChar = '';
  fenceLen = 0;

  const flush = (): void => {
    const raw: string = buf.join('\n').trim();
    const anchor: NoteAnchorInfo | undefined = curAnchor;
    const sent: boolean = curSent;
    const sentMarker: string | undefined = curSentMarker;
    buf = [];
    curAnchor = undefined;
    curSent = false;
    curSentMarker = undefined;
    if (!raw) return;
    const clean: string = stripAnchorComments(raw);
    if (!clean && !anchor) return;
    blocks.push({
      rawMarkdown: raw,
      cleanMarkdown: clean || raw,
      ...(anchor ? { anchor } : {}),
      sent,
      ...(sentMarker ? { sentMarker } : {}),
    });
  };

  for (const line of tailLines) {
    const stripped: string = line.trim();
    if (fenceChar) {
      buf.push(line);
      if (stripped.startsWith(fenceChar.repeat(fenceLen)) && stripped.split(fenceChar).join('') === '') {
        fenceChar = '';
        fenceLen = 0;
      }
      continue;
    }
    const fm = FENCE_RE.exec(line);
    if (fm) {
      fenceChar = fm[1][0];
      fenceLen = fm[1].length;
      if (buf.length === 0 && pendingSentMarker) {
        curSent = true;
        curSentMarker = pendingSentMarker;
        pendingSentMarker = undefined;
      }
      buf.push(line);
      continue;
    }
    if (SENT_MARKER_RE.test(line)) {
      flush();
      pendingSentMarker = stripped;
      continue;
    }
    const am = ANCHOR_LINE_RE.exec(line);
    if (am) {
      flush();
      curAnchor = parseAnchorComment(line) ?? undefined;
      if (am[1].includes('sent=true')) {
        curSent = true;
      } else if (am[1].includes('sent=false')) {
        curSent = false;
      } else if (pendingSentMarker) {
        curSent = true;
        curSentMarker = pendingSentMarker;
      }
      pendingSentMarker = undefined;
      buf.push(line);
      continue;
    }
    if (!stripped) {
      flush();
      continue;
    }
    if (stripped.startsWith('<!--') && stripped.endsWith('-->')) {
      continue;
    }
    if (LIST_ITEM_RE.test(line)) {
      if (buf.length > 0 && !curAnchor) flush();
      if (buf.length === 0 && pendingSentMarker) {
        curSent = true;
        curSentMarker = pendingSentMarker;
        pendingSentMarker = undefined;
      }
      buf.push(line);
      continue;
    }
    if (buf.length === 0 && pendingSentMarker) {
      curSent = true;
      curSentMarker = pendingSentMarker;
      pendingSentMarker = undefined;
    }
    buf.push(line);
  }
  flush();
  return { prefix, blocks };
}

function composeArchivedNote(
  prefix: string,
  blocks: readonly TailBlock[],
  dividerLabel: string,
): string {
  // 保持所有条目的原始相对顺序不变：仅对头部连续已发前缀放置归档分隔线，中间跳选的已发条目用原位 <!-- covey-sent --> 标注
  let contiguousSentPrefix = 0;
  while (contiguousSentPrefix < blocks.length && blocks[contiguousSentPrefix].sent) {
    contiguousSentPrefix += 1;
  }
  const parts: string[] = [];
  if (prefix) parts.push(prefix);
  if (contiguousSentPrefix > 0) {
    parts.push(
      blocks
        .slice(0, contiguousSentPrefix)
        .map((b: TailBlock) => stripSentMarkerLines(b.rawMarkdown))
        .join('\n\n'),
    );
    parts.push(dividerLabel);
  }
  const tailRest: TailBlock[] = blocks.slice(contiguousSentPrefix);
  if (tailRest.length > 0) {
    parts.push(
      tailRest
        .map((b: TailBlock) => {
          const body: string = stripSentMarkerLines(b.rawMarkdown);
          if (b.sent && b.sentMarker) return `${b.sentMarker}\n${body}`;
          return body;
        })
        .join('\n\n'),
    );
  }
  return tidyNoteMarkdown(parts.join('\n\n'));
}

function previewOfBlock(raw: string, anchor?: NoteAnchorInfo): string {
  const clean: string = stripAnchorComments(raw);
  const firstReadable: string = clean
    .split('\n')
    .map((line: string) => line.replace(/^\s*(?:>+\s*|#{1,6}\s*|[-*+]\s+(?:\[[ xX]\]\s*)?|\d+[.)]\s+)/u, '').trim())
    .find((line: string) => Boolean(line) && !/^\|?[-:\s|]+\|?$/u.test(line)) ?? '';
  if (firstReadable) return cleanOneLine(unescapeExcerptPreview(firstReadable).replace(/\|/gu, ' '), 52);
  return anchor?.label ?? '笔记条目';
}

/** 拆出最后一条归档分隔线之后的全部未发条目（跳过已原位标注 covey-sent 的条目，供勾选子集「填入输入框」与「汇总发送」） */
export function extractUnsentEntries(markdown: string): { prefix: string; entries: UnsentNoteEntry[] } {
  const { prefix, blocks } = splitTailBlocks(markdown);
  const entries: UnsentNoteEntry[] = [];
  for (const block of blocks) {
    if (block.sent) continue;
    const index: number = entries.length;
    entries.push({
      id: `u-${index}`,
      index,
      preview: previewOfBlock(block.rawMarkdown, block.anchor),
      rawMarkdown: block.rawMarkdown,
      cleanMarkdown: block.cleanMarkdown,
      ...(block.anchor ? { anchor: block.anchor } : {}),
    });
  }
  return { prefix, entries };
}

export function buildSummaryPayload(
  entries: readonly UnsentNoteEntry[],
  selectedIds?: ReadonlySet<string>,
): { markdown: string; count: number; sentEntries: UnsentNoteEntry[]; remainingEntries: UnsentNoteEntry[] } {
  const sentEntries: UnsentNoteEntry[] = [];
  const remainingEntries: UnsentNoteEntry[] = [];
  for (const entry of entries) {
    if (!selectedIds || selectedIds.has(entry.id)) sentEntries.push(entry);
    else remainingEntries.push(entry);
  }
  const markdown: string = sentEntries
    .map((e: UnsentNoteEntry) => e.cleanMarkdown.trim())
    .filter(Boolean)
    .join('\n\n');
  return { markdown, count: sentEntries.length, sentEntries, remainingEntries };
}

export function formatArchiveDivider(targetLabel: string, count: number, nowDate: Date = new Date()): string {
  const hh: string = String(nowDate.getHours()).padStart(2, '0');
  const mm: string = String(nowDate.getMinutes()).padStart(2, '0');
  const safeTarget: string = targetLabel.replace(/\s+/gu, ' ').trim() || '当前话题';
  return `--- 上次汇总已发给 ${safeTarget} · ${hh}:${mm}（${count} 条） ---`;
}

/**
 * 汇总发送成功后更新笔记文本：保留历史与条目原始顺序不重排；
 * 头部连续已发条目后插入浅色归档分隔线，跳过未勾条目之后的已发条目使用原位已发标记，既保留顺序又不触发飞书分叉。
 */
export function applySummaryArchive(
  markdown: string,
  targetLabel: string,
  selectedIds?: ReadonlySet<string>,
  nowDate: Date = new Date(),
): { nextMarkdown: string; sentMarkdown: string; sentCount: number; remainingUnsent: number } {
  const { prefix, blocks } = splitTailBlocks(markdown);
  const unsentBlocks: { blockIdx: number; entry: UnsentNoteEntry }[] = [];
  for (let i = 0; i < blocks.length; i += 1) {
    const b: TailBlock = blocks[i];
    if (b.sent) continue;
    const index: number = unsentBlocks.length;
    unsentBlocks.push({
      blockIdx: i,
      entry: {
        id: `u-${index}`,
        index,
        preview: previewOfBlock(b.rawMarkdown, b.anchor),
        rawMarkdown: b.rawMarkdown,
        cleanMarkdown: b.cleanMarkdown,
        ...(b.anchor ? { anchor: b.anchor } : {}),
      },
    });
  }
  const { markdown: sentMarkdown, count, sentEntries, remainingEntries } = buildSummaryPayload(
    unsentBlocks.map((x) => x.entry),
    selectedIds,
  );
  if (count === 0) {
    return { nextMarkdown: markdown, sentMarkdown: '', sentCount: 0, remainingUnsent: remainingEntries.length };
  }
  const sentIdSet = new Set<string>(sentEntries.map((e: UnsentNoteEntry) => e.id));
  const marker: string = formatSentMarker(targetLabel, nowDate);
  const nextBlocks: TailBlock[] = blocks.map((b: TailBlock) => ({ ...b }));
  for (const item of unsentBlocks) {
    if (sentIdSet.has(item.entry.id)) {
      nextBlocks[item.blockIdx] = { ...nextBlocks[item.blockIdx], sent: true, sentMarker: marker };
    }
  }
  const divider: string = formatArchiveDivider(targetLabel, count, nowDate);
  return {
    nextMarkdown: composeArchivedNote(prefix, nextBlocks, divider),
    sentMarkdown,
    sentCount: count,
    remainingUnsent: remainingEntries.length,
  };
}

/**
 * 汇总发送收到 done 回执后，对当下最新笔记正文原位标记本次已发送条目并收敛归档分隔线：
 * - 不重排任何条目顺序，避免打乱“摘录+批注”配对或触发飞书同步分叉；
 * - 发送等待期间编辑器若重新序列化了条目文本，先精确匹配再按语义归一化兜底识别；
 * - 发送等待期间新增的摘录与批注保留在末尾继续计为未发。
 */
export function applySummaryArchiveToLatest(
  latestMarkdown: string,
  sentRawBlocks: readonly string[],
  targetLabel: string,
  nowDate: Date = new Date(),
): { nextMarkdown: string; archivedCount: number; remainingUnsent: number } {
  const normalizedSent: string[] = sentRawBlocks
    .map((s: string) => tidyNoteMarkdown(s))
    .filter(Boolean);
  if (normalizedSent.length === 0) {
    const { entries } = extractUnsentEntries(latestMarkdown);
    return { nextMarkdown: latestMarkdown, archivedCount: 0, remainingUnsent: entries.length };
  }
  const exactBudget = new Map<string, number>();
  for (const block of normalizedSent) {
    exactBudget.set(block, (exactBudget.get(block) ?? 0) + 1);
  }
  const { prefix, blocks } = splitTailBlocks(latestMarkdown);
  const nextBlocks: TailBlock[] = blocks.map((b: TailBlock) => ({ ...b }));
  const marker: string = formatSentMarker(targetLabel, nowDate);
  let archivedCount = 0;

  // 1. 先按精确规范文本匹配未发条目
  for (let i = 0; i < nextBlocks.length; i += 1) {
    const b: TailBlock = nextBlocks[i];
    if (b.sent) continue;
    const sig: string = tidyNoteMarkdown(b.rawMarkdown);
    const left: number = exactBudget.get(sig) ?? 0;
    if (left > 0) {
      exactBudget.set(sig, left - 1);
      nextBlocks[i] = { ...b, sent: true, sentMarker: marker };
      archivedCount += 1;
    }
  }

  // 2. 若发送 RTT 期间富文本编辑器对历史旧摘录做了重新序列化，用语义归一化键兜底认回剩余已发条目
  const canonicalBudget = new Map<string, number>();
  for (const [raw, left] of exactBudget.entries()) {
    if (left <= 0) continue;
    const ck: string = canonicalBlockKey(raw);
    if (!ck) continue;
    canonicalBudget.set(ck, (canonicalBudget.get(ck) ?? 0) + left);
  }
  if (canonicalBudget.size > 0) {
    for (let i = 0; i < nextBlocks.length; i += 1) {
      const b: TailBlock = nextBlocks[i];
      if (b.sent) continue;
      const ck: string = canonicalBlockKey(b.rawMarkdown);
      const left: number = canonicalBudget.get(ck) ?? 0;
      if (left > 0) {
        canonicalBudget.set(ck, left - 1);
        nextBlocks[i] = { ...b, sent: true, sentMarker: marker };
        archivedCount += 1;
      }
    }
  }

  const remainingUnsent: number = nextBlocks.filter((b: TailBlock) => !b.sent).length;
  if (archivedCount === 0) {
    return { nextMarkdown: latestMarkdown, archivedCount: 0, remainingUnsent };
  }
  const divider: string = formatArchiveDivider(targetLabel, archivedCount, nowDate);
  return {
    nextMarkdown: composeArchivedNote(prefix, nextBlocks, divider),
    archivedCount,
    remainingUnsent,
  };
}

export function appendNoteBlock(existing: string, block: string): string {
  const cleanBlock: string = tidyNoteMarkdown(block);
  if (!cleanBlock) return existing;
  const base: string = tidyNoteMarkdown(existing);
  if (!base) return cleanBlock;
  return tidyNoteMarkdown(`${base}\n\n${cleanBlock}`);
}

export function appendToDraftMarkdown(existingDraft: string, addition: string): string {
  const cleanAdd: string = addition.trim();
  if (!cleanAdd) return existingDraft;
  const base: string = existingDraft.trimEnd();
  if (!base) return cleanAdd;
  return `${base}\n\n${cleanAdd}`;
}

export function mergeLocalAndRemoteMarkdown(localMd: string, remoteMd: string): string {
  const local: string = tidyNoteMarkdown(localMd);
  const remote: string = tidyNoteMarkdown(remoteMd);
  if (!local) return remote;
  if (!remote || local === remote) return local;
  if (local.includes(remote)) return local;
  if (remote.includes(local)) return remote;
  return tidyNoteMarkdown(`${local}\n\n### 远端版本补充\n\n${remote}`);
}

export function validateFeishuDocUrl(
  rawUrl: string,
): { ok: true; url: string; docType: 'docx' | 'wiki' } | { ok: false; error: string } {
  const clean: string = rawUrl.trim();
  if (!clean) {
    return { ok: false, error: '请先粘贴飞书云文档或知识库链接' };
  }
  if (clean.length > 1000) {
    return { ok: false, error: '链接太长，请检查是否贴了多余文字' };
  }
  const m = FEISHU_DOC_URL_RE.exec(clean);
  if (!m) {
    return { ok: false, error: '仅支持 https:// 开头的飞书 /docx/ 或 /wiki/ 链接' };
  }
  return { ok: true, url: clean, docType: m[1] === 'wiki' ? 'wiki' : 'docx' };
}

export function formatRichBlockNames(blocks: readonly string[]): string {
  const seen = new Set<string>();
  const labels: string[] = [];
  for (const raw of blocks) {
    const key: string = raw.trim().toLowerCase();
    if (!key) continue;
    const label: string = RICH_BLOCK_NAMES[key] ?? raw.trim();
    if (!seen.has(label)) {
      seen.add(label);
      labels.push(label);
    }
  }
  return labels.join('、');
}

export function tableRowsToMarkdown(rows: readonly (readonly string[])[]): string {
  const cleanRows: string[][] = rows
    .map((r: readonly string[]) => r.map((cell: string) => cell.replace(/[\t\r\n]+/gu, ' ').replace(/\|/gu, '\\|').trim()))
    .filter((r: string[]) => r.some(Boolean));
  if (cleanRows.length === 0) return '';
  const colCount: number = Math.max(...cleanRows.map((r: string[]) => r.length));
  const pad = (r: string[]): string => `| ${Array.from({ length: colCount }, (_, i) => r[i] ?? '').join(' | ')} |`;
  const sep = `| ${Array.from({ length: colCount }, () => '---').join(' | ')} |`;
  const [head, ...body] = cleanRows;
  return [pad(head), sep, ...body.map(pad)].join('\n');
}

/** 计算划词浮条在视口中的安全锚点（桌面与手机 390px 边缘不裁切） */
export function clampSelectionCoords(
  rect: { left: number; width: number; top: number; bottom?: number },
  viewport: { width: number; height: number },
  barWidth = 228,
): { x: number; y: number } {
  const half: number = Math.ceil(barWidth / 2) + 8;
  const minX: number = Math.min(half, Math.max(12, Math.floor(viewport.width / 2)));
  const maxX: number = Math.max(minX, viewport.width - half);
  const rawX: number = rect.left + rect.width / 2;
  const x: number = Math.round(Math.min(Math.max(rawX, minX), maxX));
  const preferredTop: number = rect.top - 8;
  const y: number = preferredTop >= 48
    ? Math.round(preferredTop)
    : Math.round(Math.min(viewport.height - 16, (rect.bottom ?? rect.top + 24) + 42));
  return { x, y };
}

export type NoteSendTargetKind = 'current_topic' | 'project_lead' | 'butler' | 'new_topic';

export interface NoteSendTargetOption {
  kind: NoteSendTargetKind;
  label: string;
  shortLabel: string;
  targetTopicKey?: string;
}

export function buildSendTargetOptions(opts: {
  topic: Pick<SnapshotTopic, 'key' | 'number'> | undefined;
  topicKey: string;
  topicReadOnly: boolean;
  project?: Pick<SnapshotProject, 'key' | 'title' | 'lead_topic_key'>;
  snap?: Pick<SnapshotResponse, 'butler_key'>;
  launchData?: LaunchData;
}): NoteSendTargetOption[] {
  const list: NoteSendTargetOption[] = [];
  if (!opts.topicReadOnly && opts.topicKey) {
    const tLabel: string = opts.topic?.number ? `T${opts.topic.number}` : '当前话题';
    list.push({ kind: 'current_topic', label: '当前话题', shortLabel: tLabel, targetTopicKey: opts.topicKey });
  }
  if (opts.project?.lead_topic_key) {
    list.push({
      kind: 'project_lead',
      label: `专项负责人（${opts.project.title}）`,
      shortLabel: '专项负责人',
      targetTopicKey: opts.project.lead_topic_key,
    });
  }
  if (opts.snap?.butler_key) {
    list.push({ kind: 'butler', label: '管家', shortLabel: '管家', targetTopicKey: opts.snap.butler_key });
  }
  if (opts.launchData) {
    list.push({ kind: 'new_topic', label: '新开话题', shortLabel: '新话题' });
  }
  return list;
}

/** 判定富文本编辑器是否需要把外部最新 value 同步进 TipTap（源码模式改完切回富文本必须强制重灌，防止失焦用旧文档反覆盖） */
export function shouldSyncRichEditor(params: {
  value: string;
  externalRev: number;
  editorSyncedMd: string;
  lastExtRev: number;
  returningFromSource: boolean;
}): boolean {
  if (params.externalRev !== params.lastExtRev) return true;
  if (params.returningFromSource && params.value !== params.editorSyncedMd) return true;
  return params.value !== params.editorSyncedMd;
}
