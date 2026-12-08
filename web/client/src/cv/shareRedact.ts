/**
 * 分享长图与只读网页的纯前端隐私脱敏与分块涂红引擎（零外部依赖，前后端共用单测可直接导入）：
 * - 内置 10 类常见敏感信息正则（Bearer 令牌、sk-/ghp_/xox/AKIA 密钥、密钥/口令赋值、私网/回环 IP、
 *   邮箱、本机/服务器 Unix 路径、Windows 盘符路径、大写环境变量赋值、内网数据表标识、开发分支前缀）；
 * - 支持全量自动脱敏计数、原文复原切换，以及按区块 ID 手动点击涂红/取消；
 * - 统一提供 Markdown 分块解析与长图点击命中判定，确保长图 Canvas 与只读 HTML 的区块编号与脱敏结果严格一致。
 */
import type { ShareDocumentInput, ShareTurn } from '@shared/shareHtml';

export const REDACT_INLINE_TOKEN = '[[已脱敏]]';
export const REDACT_BLOCK_TOKEN = '[[已隐私涂红]]';

export interface SensitiveRule {
  readonly id: string;
  readonly label: string;
  readonly pattern: RegExp;
  readonly accept?: (text: string, start: number, end: number) => boolean;
}

const HTTP_URL_PREFIX_RE = /https?:\/\/[^\s"'`<>()]*$/iu;

/** 10 类内置敏感信息规则：覆盖凭据、密钥赋值、内网地址、邮箱、本机/服务器路径、环境变量与内部标识 */
export const SENSITIVE_RULES: readonly SensitiveRule[] = [
  {
    id: 'bearer',
    label: 'Bearer 令牌',
    pattern: /\bBearer\s+[A-Za-z0-9._~+/=-]{8,}/gu,
  },
  {
    id: 'api_token',
    label: '平台密钥令牌',
    pattern: /\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{8,}|AKIA[0-9A-Z]{12,})\b/gu,
  },
  {
    id: 'secret_kv',
    label: '密钥或口令赋值',
    pattern: /\b(?:(?:api[_-]?key|access[_-]?token|auth[_-]?token|secret[_-]?key|client[_-]?secret|private[_-]?token|password|passwd)\s*[:=]\s*[^\s,;'"`<>]+|token\s*[:=]\s*[A-Za-z0-9._~+/=-]{8,})/giu,
  },
  {
    id: 'private_ip',
    label: '私网与回环 IP',
    pattern: /\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|127\.0\.0\.1)(?::\d{1,5})?\b/gu,
  },
  {
    id: 'email',
    label: '邮箱地址',
    pattern: /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/gu,
  },
  {
    id: 'unix_path',
    label: 'Unix 本机路径',
    pattern: /(?:~\/|\/(?:Users|home|mnt|data\d*|var|etc|opt|srv|tmp)\/)[\w@./:+~-]+/gu,
    accept: (text: string, start: number): boolean => {
      if (start === 0) return true;
      const before: string = text.slice(Math.max(0, start - 96), start);
      if (HTTP_URL_PREFIX_RE.test(before)) return false;
      return !/[A-Za-z0-9]/u.test(text[start - 1]);
    },
  },
  {
    id: 'win_path',
    label: 'Windows 路径',
    pattern: /[A-Za-z]:\\(?:[^\s\\'"`<>|]+\\)+[^\s\\'"`<>|]*/gu,
  },
  {
    id: 'env_assign',
    label: '敏感环境变量赋值',
    pattern: /\b[A-Z][A-Z0-9_]{3,}=[^\s,;'"`<>]+/gu,
  },
  {
    id: 'db_schema',
    label: '内网数据表标识',
    pattern: /\bpublic\.[a-zA-Z_][\w]*/gu,
  },
  {
    id: 'git_branch',
    label: '内部开发分支',
    pattern: /\b(?:feat|fix|chore|hotfix|release|topic)\/[A-Za-z0-9._/-]+/gu,
    accept: (text: string, start: number): boolean => {
      if (start === 0) return true;
      const before: string = text.slice(Math.max(0, start - 96), start);
      return !HTTP_URL_PREFIX_RE.test(before);
    },
  },
];

export interface SensitiveRange {
  start: number;
  end: number;
  ruleId: string;
}

export interface SensitiveSegment {
  kind: 'text' | 'masked';
  text: string;
}

/** 找出文本中所有敏感片段并合并重叠区间（纯函数） */
export function findSensitiveRanges(text: string): SensitiveRange[] {
  const s = String(text ?? '');
  if (!s) return [];
  const raw: SensitiveRange[] = [];
  for (const rule of SENSITIVE_RULES) {
    const re = new RegExp(rule.pattern.source, rule.pattern.flags);
    let m: RegExpExecArray | null;
    while ((m = re.exec(s)) !== null) {
      if (!m[0]) break;
      const start = m.index;
      const end = start + m[0].length;
      if (!rule.accept || rule.accept(s, start, end)) {
        raw.push({ start, end, ruleId: rule.id });
      }
    }
  }
  if (!raw.length) return [];
  raw.sort((a, b) => a.start - b.start || b.end - a.end);
  const merged: SensitiveRange[] = [];
  for (const r of raw) {
    const prev = merged[merged.length - 1];
    if (!prev || r.start > prev.end) {
      merged.push({ ...r });
    } else if (r.end > prev.end) {
      prev.end = r.end;
    }
  }
  return merged;
}

/** 统计单段文本命中的敏感区间数 */
export function countSensitiveHits(text: string): number {
  return findSensitiveRanges(text).length;
}

/** 将文本拆成普通段与脱敏段（同时识别已写入的 [[已脱敏]] 标记，便于 Canvas 画斜纹胶囊） */
export function splitSensitiveSegments(text: string, autoRedact = true): SensitiveSegment[] {
  const s = String(text ?? '');
  if (!s) return [];

  const spans: { start: number; end: number }[] = [];
  if (autoRedact) {
    for (const r of findSensitiveRanges(s)) spans.push({ start: r.start, end: r.end });
  }
  let idx = s.indexOf(REDACT_INLINE_TOKEN);
  while (idx >= 0) {
    spans.push({ start: idx, end: idx + REDACT_INLINE_TOKEN.length });
    idx = s.indexOf(REDACT_INLINE_TOKEN, idx + REDACT_INLINE_TOKEN.length);
  }
  if (!spans.length) return [{ kind: 'text', text: s }];

  spans.sort((a, b) => a.start - b.start || b.end - a.end);
  const merged: { start: number; end: number }[] = [];
  for (const sp of spans) {
    const prev = merged[merged.length - 1];
    if (!prev || sp.start > prev.end) merged.push({ ...sp });
    else if (sp.end > prev.end) prev.end = sp.end;
  }

  const out: SensitiveSegment[] = [];
  let pos = 0;
  for (const sp of merged) {
    if (sp.start > pos) out.push({ kind: 'text', text: s.slice(pos, sp.start) });
    out.push({ kind: 'masked', text: REDACT_INLINE_TOKEN });
    pos = sp.end;
  }
  if (pos < s.length) out.push({ kind: 'text', text: s.slice(pos) });
  return out;
}

/** 将文本中的敏感片段替换为统一脱敏标记；autoRedact=false 时原样返回 */
export function redactText(text: string, autoRedact = true): string {
  const s = String(text ?? '');
  if (!autoRedact || !s) return s;
  const ranges = findSensitiveRanges(s);
  if (!ranges.length) return s;
  let out = '';
  let pos = 0;
  for (const r of ranges) {
    out += s.slice(pos, r.start) + REDACT_INLINE_TOKEN;
    pos = r.end;
  }
  return out + s.slice(pos);
}

/* ---------- 分享对话统一分块解析（长图 Canvas 与只读网页共用同一套 blockId） ---------- */

export type ShareBlockKind = 'owner' | 'heading' | 'paragraph' | 'list' | 'code' | 'quote' | 'table' | 'image';

export interface ParsedShareMdBlock {
  kind: Exclude<ShareBlockKind, 'owner' | 'image'>;
  /** 保留原始 Markdown 行，供只读网页导出时按原结构重建 */
  rawLines: string[];
  /** 去除行内格式符号后的纯文本行，供长图 Canvas 绘制与预览摘要使用 */
  lines: string[];
  level?: number;
  rows?: string[][];
}

export interface ShareBlockSummary {
  id: string;
  turnIndex: number;
  kind: ShareBlockKind;
  label: string;
  preview: string;
}

export interface LongImageBlockRect {
  id: string;
  turnIndex: number;
  kind: ShareBlockKind;
  label: string;
  x: number;
  y: number;
  w: number;
  h: number;
  redacted: boolean;
}

const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/u;

export function stripInlineMarks(s: string): string {
  return s
    .replace(/\[([^\]]+)\]\(([^)]+)\)/gu, '$1')
    .replace(/\*\*([^*]+)\*\*/gu, '$1')
    .replace(/`([^`]+)`/gu, '$1')
    .replace(/~~([^~]+)~~/gu, '$1');
}

function splitTableCells(line: string): string[] {
  return line.trim().replace(/^\|/u, '').replace(/\|$/u, '').split('|').map((c) => stripInlineMarks(c.trim()));
}

/** 解析助手轮次 Markdown 为稳定区块数组（长图排版与手动涂红共用） */
export function parseShareMarkdownBlocks(md: string): ParsedShareMdBlock[] {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: ParsedShareMdBlock[] = [];
  let i = 0;
  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (!trimmed) {
      i += 1;
      continue;
    }
    const fence = /^(`{3,}|~{3,})/u.exec(trimmed);
    if (fence) {
      const mark = fence[1][0];
      const len = fence[1].length;
      const rawLines: string[] = [raw];
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const cur = lines[i];
        rawLines.push(cur);
        if (cur.trim().startsWith(mark.repeat(len))) {
          i += 1;
          break;
        }
        codeLines.push(cur);
        i += 1;
      }
      blocks.push({ kind: 'code', rawLines, lines: codeLines.length ? codeLines : [''] });
      continue;
    }
    const hd = /^(#{1,6})\s+(.+)$/u.exec(raw);
    if (hd) {
      blocks.push({ kind: 'heading', level: Math.min(4, hd[1].length), rawLines: [raw], lines: [stripInlineMarks(hd[2].trim())] });
      i += 1;
      continue;
    }
    if (i + 1 < lines.length && raw.includes('|') && TABLE_SEP_RE.test(lines[i + 1])) {
      const rawLines: string[] = [raw, lines[i + 1]];
      const rows: string[][] = [splitTableCells(raw)];
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rawLines.push(lines[i]);
        rows.push(splitTableCells(lines[i]));
        i += 1;
      }
      blocks.push({ kind: 'table', rawLines, lines: rows.map((r) => r.join(' · ')), rows });
      continue;
    }
    if (/^>\s?/u.test(trimmed)) {
      const rawLines: string[] = [];
      const q: string[] = [];
      while (i < lines.length && /^>\s?/u.test(lines[i].trim())) {
        rawLines.push(lines[i]);
        q.push(stripInlineMarks(lines[i].trim().replace(/^>\s?/u, '')));
        i += 1;
      }
      blocks.push({ kind: 'quote', rawLines, lines: q });
      continue;
    }
    if (/^\s*(?:[-*+]|\d+\.)\s+/u.test(raw)) {
      const rawLines: string[] = [];
      const listLines: string[] = [];
      while (i < lines.length && /^\s*(?:[-*+]|\d+\.)\s+/u.test(lines[i])) {
        rawLines.push(lines[i]);
        const cleaned = lines[i].replace(/^\s*[-*+]\s+/u, '• ').replace(/^\s*(\d+\.)\s+/u, '$1 ');
        listLines.push(stripInlineMarks(cleaned));
        i += 1;
      }
      blocks.push({ kind: 'list', rawLines, lines: listLines });
      continue;
    }
    const rawLines: string[] = [raw];
    const p: string[] = [stripInlineMarks(raw)];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|`{3,}|~{3,}|>\s?|\s*(?:[-*+]|\d+\.)\s+)/u.test(lines[i].trim())) {
      if (i + 1 < lines.length && lines[i].includes('|') && TABLE_SEP_RE.test(lines[i + 1])) break;
      rawLines.push(lines[i]);
      p.push(stripInlineMarks(lines[i]));
      i += 1;
    }
    blocks.push({ kind: 'paragraph', rawLines, lines: p });
  }
  return blocks;
}

const BLOCK_LABELS: Record<ShareBlockKind, string> = {
  owner: '提问正文',
  heading: '标题',
  paragraph: '段落',
  list: '列表',
  code: '代码块',
  quote: '引用',
  table: '表格',
  image: '附图',
};

export const ownerBlockId = (turnIndex: number): string => `t${turnIndex}:owner`;
export const agentBlockId = (turnIndex: number, blockIndex: number): string => `t${turnIndex}:b${blockIndex}`;
export const imageBlockId = (turnIndex: number, imageIndex: number): string => `t${turnIndex}:img${imageIndex}`;

/** 从待分享的轮次中提取所有可点击涂红的区块摘要（长图与网页共源） */
export function extractShareBlocks(turns: readonly ShareTurn[]): ShareBlockSummary[] {
  const out: ShareBlockSummary[] = [];
  turns.forEach((turn, ti) => {
    if (turn.role === 'owner') {
      if (turn.body.trim()) {
        out.push({
          id: ownerBlockId(ti),
          turnIndex: ti,
          kind: 'owner',
          label: BLOCK_LABELS.owner,
          preview: turn.body.trim().replace(/\s+/gu, ' ').slice(0, 64),
        });
      }
    } else {
      const blocks = parseShareMarkdownBlocks(turn.body);
      blocks.forEach((b, bi) => {
        out.push({
          id: agentBlockId(ti, bi),
          turnIndex: ti,
          kind: b.kind,
          label: BLOCK_LABELS[b.kind],
          preview: b.lines.join(' ').replace(/\s+/gu, ' ').trim().slice(0, 64) || BLOCK_LABELS[b.kind],
        });
      });
    }
    (turn.images ?? []).forEach((im, ii) => {
      out.push({
        id: imageBlockId(ti, ii),
        turnIndex: ti,
        kind: 'image',
        label: BLOCK_LABELS.image,
        preview: im.alt ? `附图：${im.alt}` : `附图 ${ii + 1}`,
      });
    });
  });
  return out;
}

/** 切换某个区块的手动涂红状态（返回新集合，不修改原集合） */
export function toggleRedactedBlock(current: ReadonlySet<string>, blockId: string): Set<string> {
  const next = new Set<string>(current);
  if (next.has(blockId)) next.delete(blockId);
  else next.add(blockId);
  return next;
}

/** 长图预览点击坐标命中检测：返回命中的区块（含已涂红块，便于再次点击复原） */
export function hitLongImageBlock(
  blocks: readonly LongImageBlockRect[],
  x: number,
  y: number,
): LongImageBlockRect | null {
  for (let i = blocks.length - 1; i >= 0; i -= 1) {
    const b = blocks[i];
    if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) return b;
  }
  return null;
}

export interface ApplyShareRedactionOptions {
  autoRedact: boolean;
  redactedBlockIds: ReadonlySet<string>;
}

export interface ApplyShareRedactionResult {
  doc: ShareDocumentInput;
  autoHitCount: number;
  manualBlockCount: number;
}

/** 对整份分享文档执行本地自动脱敏 + 手动区块涂红，产出可安全外发给长图或只读网页的副本 */
export function applyShareRedaction(
  doc: ShareDocumentInput,
  opts: ApplyShareRedactionOptions,
): ApplyShareRedactionResult {
  const { autoRedact, redactedBlockIds } = opts;
  let autoHitCount = countSensitiveHits(doc.title) + countSensitiveHits(doc.subtitle ?? '');
  let manualBlockCount = 0;

  const turns: ShareTurn[] = (doc.turns ?? []).map((turn, ti) => {
    autoHitCount += countSensitiveHits(turn.body);

    let nextBody: string;
    if (turn.role === 'owner') {
      const bid = ownerBlockId(ti);
      if (turn.body.trim() && redactedBlockIds.has(bid)) {
        manualBlockCount += 1;
        nextBody = REDACT_BLOCK_TOKEN;
      } else {
        nextBody = redactText(turn.body, autoRedact);
      }
    } else {
      const blocks = parseShareMarkdownBlocks(turn.body);
      if (!blocks.length) {
        nextBody = redactText(turn.body, autoRedact);
      } else {
        const rendered: string[] = blocks.map((b, bi) => {
          const bid = agentBlockId(ti, bi);
          if (redactedBlockIds.has(bid)) {
            manualBlockCount += 1;
            return REDACT_BLOCK_TOKEN;
          }
          return redactText(b.rawLines.join('\n'), autoRedact);
        });
        nextBody = rendered.join('\n\n');
      }
    }

    const keptImages = (turn.images ?? []).filter((_im, ii) => {
      const iid = imageBlockId(ti, ii);
      if (redactedBlockIds.has(iid)) {
        manualBlockCount += 1;
        return false;
      }
      return true;
    });

    const removedAnyImg = (turn.images?.length ?? 0) > keptImages.length;
    if (removedAnyImg && !nextBody.trim()) {
      nextBody = REDACT_BLOCK_TOKEN;
    }

    return {
      ...turn,
      body: nextBody,
      ...(keptImages.length ? { images: keptImages } : { images: undefined }),
    };
  });

  return {
    doc: {
      ...doc,
      title: redactText(doc.title, autoRedact),
      ...(doc.subtitle !== undefined ? { subtitle: redactText(doc.subtitle, autoRedact) } : {}),
      turns,
    },
    autoHitCount,
    manualBlockCount,
  };
}
