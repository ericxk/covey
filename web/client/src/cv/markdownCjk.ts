/**
 * 中文 Markdown 兼容与排版辅助（纯函数，无 DOM 依赖）：
 * 1. 修复 CommonMark 边界规则下，中文/数字紧邻标点或行内代码时的强调（**、*、~~）失效与反包问题；
 * 2. 提供 AST 与 TipTap JSON 哨兵清理，确保零不可见字符残留到界面文本、复制结果或导出 Markdown；
 * 3. 提供纯文本 Markdown 识别与简易表格预览解析，支持富文本输入框粘贴与表格无损往返。
 */

export interface CjkPrepared {
  text: string;
  sentinel: string;
}

export interface MdastLike {
  type: string;
  value?: string;
  children?: MdastLike[];
}

export interface ParsedTablePreview {
  headers: string[];
  rows: string[][];
}

const FENCE_RE = /^ {0,3}(`{3,}|~{3,})/u;
const SPACE_RE = /\s/u;
const PUNCT_RE = /[\p{P}\p{S}]/u;

const isSpace = (ch: string): boolean => !ch || SPACE_RE.test(ch);
const isPunct = (ch: string): boolean => Boolean(ch) && PUNCT_RE.test(ch);
const isWord = (ch: string): boolean => Boolean(ch) && !SPACE_RE.test(ch) && !PUNCT_RE.test(ch);

/** 挑一个原文里没出现过的私用区哨兵字符，避免和用户正文冲突 */
function pickSentinel(source: string): string {
  for (let cp = 0xe000; cp <= 0xe0ff; cp += 1) {
    const ch: string = String.fromCodePoint(cp);
    if (!source.includes(ch)) return ch;
  }
  return '\uE000';
}

interface DelimRun {
  ch: '*' | '~';
  start: number;
  end: number;
  origLen: number;
  rem: number;
  before: string;
  after: string;
  canOpen: boolean;
  canClose: boolean;
  needOpenFix: boolean;
  needCloseFix: boolean;
}

/** 扫描一段非代码块 Markdown，跳过转义、行内代码、HTML/自动链接与链接目标地址，收集可参与强调配对的定界符 */
function collectRuns(seg: string): DelimRun[] {
  const runs: DelimRun[] = [];
  const n: number = seg.length;
  let i = 0;
  while (i < n) {
    const c: string = seg[i];
    if (c === '\\') {
      i += 2;
      continue;
    }
    // 行内代码（匹配相同数量的反引号）：内部跳过，外缘反引号仍作为相邻标点被前后的定界符看见
    if (c === '`') {
      let j: number = i;
      while (j < n && seg[j] === '`') j += 1;
      const tickLen: number = j - i;
      let k: number = j;
      let closed = -1;
      while (k < n) {
        if (seg[k] === '`') {
          let m: number = k;
          while (m < n && seg[m] === '`') m += 1;
          if (m - k === tickLen) {
            closed = m;
            break;
          }
          k = m;
        } else {
          k += 1;
        }
      }
      i = closed >= 0 ? closed : j;
      continue;
    }
    // 跳过自动链接与 HTML 标签，避免误伤属性或 URL 里的 * / ~
    if (c === '<') {
      const rest: string = seg.slice(i);
      const autoM: RegExpExecArray | null = /^<(?:[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*|\/?[A-Za-z][A-Za-z0-9-]*(?:\s[^>\n]*)?\/?)>/u.exec(rest);
      if (autoM) {
        i += autoM[0].length;
        continue;
      }
    }
    // 跳过 Markdown 链接目标 `](...)`，保留前面的链接文字 `[...]` 正常参与强调配对
    if (c === ']' && i + 1 < n && seg[i + 1] === '(') {
      let depth = 1;
      let j: number = i + 2;
      while (j < n && depth > 0 && seg[j] !== '\n') {
        if (seg[j] === '\\') {
          j += 2;
          continue;
        }
        if (seg[j] === '(') depth += 1;
        else if (seg[j] === ')') depth -= 1;
        j += 1;
      }
      if (depth === 0) {
        i = j;
        continue;
      }
    }
    if (c === '*' || c === '~') {
      let j: number = i;
      while (j < n && seg[j] === c) j += 1;
      const len: number = j - i;
      // GFM 删除线只修复成对的 ~~（不碰单 ~，避免影响 ~10ms ~20ms 等约数）
      if (c === '*' || len === 2) {
        const before: string = i > 0 ? seg[i - 1] : '';
        const after: string = j < n ? seg[j] : '';
        const canOpen: boolean = !isSpace(after);
        const canClose: boolean = !isSpace(before);
        if (canOpen || canClose) {
          runs.push({
            ch: c,
            start: i,
            end: j,
            origLen: len,
            rem: len,
            before,
            after,
            canOpen,
            canClose,
            needOpenFix: canOpen && isPunct(after) && isWord(before),
            needCloseFix: canClose && isPunct(before) && isWord(after),
          });
        }
      }
      i = j;
      continue;
    }
    i += 1;
  }
  return runs;
}

/** 在单段非代码块文本里配对强调定界符，仅对真正被标点阻断的成对边界插哨兵 */
function patchSegment(seg: string, sentinel: string): string {
  const runs: DelimRun[] = collectRuns(seg);
  if (runs.length < 2) return seg;

  const insertAfter = new Set<number>();
  const insertBefore = new Set<number>();
  const stack: DelimRun[] = [];

  for (const r of runs) {
    if (r.canClose) {
      let matchedAny = false;
      while (r.rem > 0) {
        let foundIdx = -1;
        for (let s = stack.length - 1; s >= 0; s -= 1) {
          const o: DelimRun = stack[s];
          if (o.ch !== r.ch || o.rem <= 0) continue;
          // 跳过跨空行的假配对（CommonMark 强调不跨段落）
          if (seg.slice(o.end, r.start).includes('\n\n')) break;
          // 遵守 CommonMark 三倍数规则，防止内层 * 误合外层 **
          if ((o.canClose || r.canOpen) && (o.origLen + r.origLen) % 3 === 0 && (o.origLen % 3 !== 0 || r.origLen % 3 !== 0)) {
            continue;
          }
          // 仅匹配有实际内容的配对
          if (r.start <= o.end) continue;
          foundIdx = s;
          break;
        }
        if (foundIdx < 0) break;
        const o: DelimRun = stack[foundIdx];
        const use: number = o.ch === '~' ? 2 : (o.rem >= 2 && r.rem >= 2 ? 2 : 1);
        o.rem -= use;
        r.rem -= use;
        matchedAny = true;
        if (o.needOpenFix) insertAfter.add(o.end);
        if (r.needCloseFix) insertBefore.add(r.start);
        // 清理中间未闭合的悬空开定界符，保持栈结构一致
        stack.splice(foundIdx + 1);
        if (o.rem === 0) stack.splice(foundIdx, 1);
      }
      if (matchedAny && r.rem === 0) continue;
    }
    if (r.canOpen && r.rem > 0) {
      stack.push(r);
    }
  }

  if (!insertAfter.size && !insertBefore.size) return seg;
  const positions: number[] = Array.from(new Set([...insertAfter, ...insertBefore])).sort((a: number, b: number) => a - b);
  let out = '';
  let last = 0;
  for (const pos of positions) {
    out += seg.slice(last, pos) + sentinel;
    last = pos;
  }
  return out + seg.slice(last);
}

/**
 * 为 Markdown 正文补齐中文/数字紧邻标点或行内代码时的强调边界：
 * 跳过围栏代码块与行内代码，只在成对受阻的 ** / * / ~~ 边界内侧插入可回收哨兵，解析后由 AST 清理。
 */
export function prepareCjkMarkdown(md: string): CjkPrepared {
  if (!md || (!md.includes('*') && !md.includes('~~'))) return { text: md, sentinel: '' };
  const sentinel: string = pickSentinel(md);
  const lines: string[] = md.split('\n');
  const outParts: string[] = [];
  let buf: string[] = [];
  let fenceChar = '';
  let fenceLen = 0;

  const flushBuf = (): void => {
    if (!buf.length) return;
    outParts.push(patchSegment(buf.join('\n'), sentinel));
    buf = [];
  };

  for (const line of lines) {
    if (!fenceChar) {
      const m: RegExpExecArray | null = FENCE_RE.exec(line);
      if (m) {
        flushBuf();
        fenceChar = m[1][0];
        fenceLen = m[1].length;
        outParts.push(line);
        continue;
      }
      buf.push(line);
    } else {
      outParts.push(line);
      const closeRe = new RegExp(`^ {0,3}${fenceChar}{${fenceLen},}\\s*$`, 'u');
      if (closeRe.test(line)) {
        fenceChar = '';
        fenceLen = 0;
      }
    }
  }
  flushBuf();

  const text: string = outParts.join('\n');
  return text.includes(sentinel) ? { text, sentinel } : { text: md, sentinel: '' };
}

/** 从 remark/mdast 语法树里清除所有哨兵字符，不留空文本节点与不可见字符 */
export function stripSentinelFromMdast(node: MdastLike, sentinel: string): void {
  if (!sentinel || !node.children) return;
  const out: MdastLike[] = [];
  for (const child of node.children) {
    if (child.type === 'text' && typeof child.value === 'string') {
      const cleaned: string = child.value.includes(sentinel) ? child.value.split(sentinel).join('') : child.value;
      if (cleaned) {
        child.value = cleaned;
        out.push(child);
      }
      continue;
    }
    if (child.children) stripSentinelFromMdast(child, sentinel);
    out.push(child);
  }
  node.children = out;
}

/** 从 TipTap JSON 文档里清除所有哨兵字符，并过滤掉空文本节点（ProseMirror 禁止空 text 节点） */
export function stripSentinelFromTiptapDoc<T>(doc: T, sentinel: string): T {
  if (!sentinel || !doc || typeof doc !== 'object') return doc;
  const walk = (node: Record<string, unknown>): Record<string, unknown> | null => {
    if (node.type === 'text' && typeof node.text === 'string') {
      const cleaned: string = node.text.includes(sentinel) ? node.text.split(sentinel).join('') : node.text;
      if (!cleaned) return null;
      return cleaned === node.text ? node : { ...node, text: cleaned };
    }
    if (Array.isArray(node.content)) {
      const next: unknown[] = [];
      for (const child of node.content) {
        if (child && typeof child === 'object') {
          const cleaned = walk(child as Record<string, unknown>);
          if (cleaned) next.push(cleaned);
        } else {
          next.push(child);
        }
      }
      return { ...node, content: next };
    }
    return node;
  };
  return (walk(doc as Record<string, unknown>) ?? doc) as T;
}

/** 判断纯文本粘贴内容是否明显包含 Markdown 结构或行内语法，决定富文本输入框是否按 Markdown 解析粘贴 */
export function looksLikeMarkdown(raw: string): boolean {
  const text: string = raw.replace(/\r\n?/gu, '\n').trim();
  if (!text) return false;
  // 围栏代码块
  if (/^ {0,3}(?:```|~~~)/mu.test(text)) return true;
  // 标题
  if (/^ {0,3}#{1,6}\s+\S/mu.test(text)) return true;
  // 勾选清单
  if (/^ {0,3}[-*+]\s+\[[ xX]\]\s+\S/mu.test(text)) return true;
  // 引用块
  if (/^ {0,3}>\s+\S/mu.test(text)) return true;
  // GFM 表格（至少两行且含对齐分隔行）
  if (/^\s*\|?.+\|.+\n\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/mu.test(text)) return true;
  // 多行列表（至少两行或首行起列表且含多行）
  const lines: string[] = text.split('\n');
  if (lines.length >= 2) {
    const listLines: number = lines.filter((l: string) => /^ {0,3}(?:[-*+]|\d+\.)\s+\S/u.test(l)).length;
    if (listLines >= 2 || (listLines >= 1 && /^ {0,3}(?:[-*+]|\d+\.)\s+\S/u.test(lines[0]))) return true;
    if (/^ {0,3}(?:---+|\*\*\*+|___+)\s*$/mu.test(text)) return true;
  }
  // 常见行内语法（粗体、删除线、行内代码、Markdown 链接）
  if (/\*\*(?!\s)[^*\n]+(?<!\s)\*\*/u.test(text)) return true;
  if (/~~(?!\s)[^~\n]+(?<!\s)~~/u.test(text)) return true;
  if (/`[^`\n]+`/u.test(text)) return true;
  if (/\[[^\]\n]+\]\((?:https?:\/\/|\/|covey-mention:)[^)\s]+\)/u.test(text)) return true;
  return false;
}

/** 解析简易 GFM 表格源码，供富文本编辑区里的表格节点预览渲染；原始源码单独保存在 attrs.raw 中实现无损往返 */
export function parseMarkdownTablePreview(raw: string): ParsedTablePreview | null {
  const lines: string[] = raw
    .replace(/\r\n?/gu, '\n')
    .split('\n')
    .map((l: string) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return null;
  const splitRow = (line: string): string[] => {
    const trimmed: string = line.replace(/^\|/u, '').replace(/\|$/u, '');
    return trimmed.split(/(?<!\\)\|/u).map((cell: string) => cell.replace(/\\\|/gu, '|').trim());
  };
  const sepLine: string = lines[1];
  if (!/^\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?$/u.test(sepLine)) return null;
  const headers: string[] = splitRow(lines[0]);
  if (!headers.length) return null;
  const rows: string[][] = lines.slice(2).map(splitRow);
  return { headers, rows };
}
