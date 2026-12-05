/**
 * 纯前端离屏高清 Canvas 对话长图渲染器（2x DPR，零第三方依赖，不受 CORS/iframe 样式污染）。
 * 支持浅色/深色主题、标准/手机版宽、用户气泡、Agent Markdown 标题/段落/列表/代码块/引用以及内嵌图片。
 */
import type { ShareDocumentInput } from '@shared/shareHtml';

export interface LongImageOptions {
  width?: number;
  theme?: 'light' | 'dark';
}

interface Palette {
  pageBg: string;
  cardBg: string;
  line: string;
  t1: string;
  t2: string;
  t3: string;
  brand: string;
  bubbleBg: string;
  bubbleBd: string;
  codeBg: string;
}

const LIGHT: Palette = {
  pageBg: '#f5f6f8',
  cardBg: '#ffffff',
  line: '#e5e7eb',
  t1: '#111318',
  t2: '#3f4552',
  t3: '#6b7280',
  brand: '#2563eb',
  bubbleBg: '#eef4ff',
  bubbleBd: '#dbe7ff',
  codeBg: '#f3f4f6',
};

const DARK: Palette = {
  pageBg: '#0e1013',
  cardBg: '#14161a',
  line: '#262a33',
  t1: '#edeef1',
  t2: '#c8cdd8',
  t3: '#8a909e',
  brand: '#60a5fa',
  bubbleBg: '#1b2438',
  bubbleBd: '#2a3a5c',
  codeBg: '#1c2028',
};

const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Segoe UI", "Microsoft YaHei", sans-serif';
const MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", monospace';
const MAX_CANVAS_HEIGHT = 14000;

interface TextRunBlock {
  kind: 'heading' | 'paragraph' | 'list' | 'code' | 'quote' | 'table';
  lines: string[];
  level?: number;
  rows?: string[][];
}

const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$/u;

function splitTableCells(line: string): string[] {
  return line.trim().replace(/^\|/u, '').replace(/\|$/u, '').split('|').map((c) => stripInlineMarks(c.trim()));
}

function stripInlineMarks(s: string): string {
  return s
    .replace(/\[([^\]]+)\]\(([^)]+)\)/gu, '$1')
    .replace(/\*\*([^*]+)\*\*/gu, '$1')
    .replace(/`([^`]+)`/gu, '$1')
    .replace(/~~([^~]+)~~/gu, '$1');
}

function wrapText(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const out: string[] = [];
  for (const para of String(text || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!para) {
      out.push('');
      continue;
    }
    let cur = '';
    for (const ch of Array.from(para)) {
      const next = cur + ch;
      if (ctx.measureText(next).width > maxWidth && cur) {
        out.push(cur);
        cur = ch;
      } else {
        cur = next;
      }
    }
    if (cur) out.push(cur);
  }
  return out;
}

function parseMarkdownBlocks(md: string): TextRunBlock[] {
  const lines = String(md || '').replace(/\r\n/g, '\n').split('\n');
  const blocks: TextRunBlock[] = [];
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
      const codeLines: string[] = [];
      i += 1;
      while (i < lines.length) {
        const t = lines[i].trim();
        if (t.startsWith(mark.repeat(len))) {
          i += 1;
          break;
        }
        codeLines.push(lines[i]);
        i += 1;
      }
      blocks.push({ kind: 'code', lines: codeLines.length ? codeLines : [''] });
      continue;
    }
    const hd = /^(#{1,4})\s+(.+)$/u.exec(raw);
    if (hd) {
      blocks.push({ kind: 'heading', level: hd[1].length, lines: [stripInlineMarks(hd[2].trim())] });
      i += 1;
      continue;
    }
    if (i + 1 < lines.length && raw.includes('|') && TABLE_SEP_RE.test(lines[i + 1])) {
      const rows: string[][] = [splitTableCells(raw)];
      i += 2;
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) {
        rows.push(splitTableCells(lines[i]));
        i += 1;
      }
      blocks.push({ kind: 'table', lines: [], rows });
      continue;
    }
    if (/^>\s?/u.test(trimmed)) {
      const q: string[] = [];
      while (i < lines.length && /^>\s?/u.test(lines[i].trim())) {
        q.push(stripInlineMarks(lines[i].trim().replace(/^>\s?/u, '')));
        i += 1;
      }
      blocks.push({ kind: 'quote', lines: q });
      continue;
    }
    if (/^\s*(?:[-*+]|\d+\.)\s+/u.test(raw)) {
      const listLines: string[] = [];
      while (i < lines.length && /^\s*(?:[-*+]|\d+\.)\s+/u.test(lines[i])) {
        const cleaned = lines[i].replace(/^\s*[-*+]\s+/u, '• ').replace(/^\s*(\d+\.)\s+/u, '$1 ');
        listLines.push(stripInlineMarks(cleaned));
        i += 1;
      }
      blocks.push({ kind: 'list', lines: listLines });
      continue;
    }
    const p: string[] = [stripInlineMarks(raw)];
    i += 1;
    while (i < lines.length && lines[i].trim() && !/^(#{1,4}\s|`{3,}|~{3,}|>\s?|\s*(?:[-*+]|\d+\.)\s+)/u.test(lines[i].trim())) {
      if (i + 1 < lines.length && lines[i].includes('|') && TABLE_SEP_RE.test(lines[i + 1])) break;
      p.push(stripInlineMarks(lines[i]));
      i += 1;
    }
    blocks.push({ kind: 'paragraph', lines: p });
  }
  return blocks;
}

function loadHtmlImage(src: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

function drawRoundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number): void {
  const rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

export async function renderLongImage(doc: ShareDocumentInput, opts: LongImageOptions = {}): Promise<Blob> {
  const width = Math.max(360, Math.min(960, Math.round(opts.width ?? 740)));
  const pal = (opts.theme ?? doc.theme ?? 'light') === 'dark' ? DARK : LIGHT;
  const padX = width <= 480 ? 20 : 32;
  const contentW = width - padX * 2;
  const dpr = 2;

  // 预加载内嵌图片
  const imgMap = new Map<string, HTMLImageElement>();
  for (const t of doc.turns) {
    for (const im of t.images ?? []) {
      if (!imgMap.has(im.dataUrl)) {
        const loaded = await loadHtmlImage(im.dataUrl);
        if (loaded) imgMap.set(im.dataUrl, loaded);
      }
    }
  }

  // 两遍法：第一遍精确量总高，第二遍实际绘制
  const measureCanvas = document.createElement('canvas');
  measureCanvas.width = 16;
  measureCanvas.height = 16;
  const mctx = measureCanvas.getContext('2d');
  if (!mctx) throw new Error('画布初始化失败');

  const drawPass = (ctx: CanvasRenderingContext2D, dryRun: boolean, totalH: number): number => {
    let y = 0;
    if (!dryRun) {
      ctx.fillStyle = pal.cardBg;
      ctx.fillRect(0, 0, width, totalH);
    }

    // Header
    y += 24;
    ctx.font = `600 18px ${SANS}`;
    const titleLines = wrapText(ctx, doc.title || 'Covey 对话分享', contentW);
    for (const line of titleLines) {
      if (!dryRun) {
        ctx.fillStyle = pal.t1;
        ctx.textBaseline = 'top';
        ctx.fillText(line, padX, y);
      }
      y += 26;
    }
    const metaText = [doc.subtitle, `共 ${doc.turns.length} 条记录`, 'Covey 工作台'].filter(Boolean).join(' · ');
    y += 4;
    ctx.font = `400 12px ${SANS}`;
    if (!dryRun) {
      ctx.fillStyle = pal.t3;
      ctx.textBaseline = 'top';
      ctx.fillText(metaText, padX, y);
    }
    y += 24;
    if (!dryRun) {
      ctx.fillStyle = pal.line;
      ctx.fillRect(padX, y, contentW, 1);
    }
    y += 20;

    // Turns
    let truncated = false;
    for (const turn of doc.turns) {
      if (y > MAX_CANVAS_HEIGHT - 160) {
        truncated = true;
        break;
      }

      if (turn.role === 'owner') {
        const bubbleMaxW = Math.round(contentW * 0.84);
        const innerPadX = 14;
        const innerPadY = 12;
        ctx.font = `400 14px ${SANS}`;
        const bodyLines = turn.body.trim() ? wrapText(ctx, turn.body.trim(), bubbleMaxW - innerPadX * 2) : [];
        let maxLineW = 80;
        for (const l of bodyLines) maxLineW = Math.max(maxLineW, ctx.measureText(l).width);
        const metaStr = [turn.who || '我', turn.time].filter(Boolean).join(' · ');
        ctx.font = `500 12px ${SANS}`;
        maxLineW = Math.max(maxLineW, ctx.measureText(metaStr).width);

        const bubbleW = Math.min(bubbleMaxW, Math.ceil(maxLineW + innerPadX * 2 + 4));
        const imgHeights: { img: HTMLImageElement; w: number; h: number }[] = [];
        for (const im of turn.images ?? []) {
          const el = imgMap.get(im.dataUrl);
          if (!el) continue;
          const maxIw = bubbleMaxW - innerPadX * 2;
          const scale = Math.min(1, maxIw / Math.max(1, el.naturalWidth), 320 / Math.max(1, el.naturalHeight));
          imgHeights.push({ img: el, w: Math.round(el.naturalWidth * scale), h: Math.round(el.naturalHeight * scale) });
        }
        const finalBubbleW = imgHeights.length ? Math.max(bubbleW, ...imgHeights.map((x) => x.w + innerPadX * 2)) : bubbleW;
        const bubbleH = innerPadY * 2 + 18 + bodyLines.length * 22 + (imgHeights.length ? imgHeights.reduce((s, x) => s + x.h + 8, 4) : 0);
        const bx = width - padX - finalBubbleW;

        if (!dryRun) {
          drawRoundedRect(ctx, bx, y, finalBubbleW, bubbleH, 12);
          ctx.fillStyle = pal.bubbleBg;
          ctx.fill();
          ctx.strokeStyle = pal.bubbleBd;
          ctx.lineWidth = 1;
          ctx.stroke();

          let by = y + innerPadY;
          ctx.font = `500 12px ${SANS}`;
          ctx.fillStyle = pal.t3;
          ctx.textBaseline = 'top';
          ctx.fillText(metaStr, bx + innerPadX, by);
          by += 20;

          ctx.font = `400 14px ${SANS}`;
          ctx.fillStyle = pal.t1;
          for (const l of bodyLines) {
            ctx.fillText(l, bx + innerPadX, by);
            by += 22;
          }
          for (const ih of imgHeights) {
            by += 6;
            ctx.drawImage(ih.img, bx + innerPadX, by, ih.w, ih.h);
            by += ih.h + 2;
          }
        }
        y += bubbleH + 20;
        continue;
      }

      // Agent turn
      const who = turn.who || 'Covey';
      if (!dryRun) {
        drawRoundedRect(ctx, padX, y, 22, 22, 6);
        ctx.fillStyle = pal.brand;
        ctx.fill();
        ctx.font = `600 11px ${SANS}`;
        ctx.fillStyle = '#ffffff';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(who.slice(0, 1), padX + 11, y + 11);
        ctx.textAlign = 'left';
        ctx.textBaseline = 'top';
        ctx.font = `600 13px ${SANS}`;
        ctx.fillStyle = pal.t1;
        ctx.fillText(who, padX + 30, y + 3);
        const whoW = ctx.measureText(who).width;
        if (turn.time) {
          ctx.font = `400 12px ${SANS}`;
          ctx.fillStyle = pal.t3;
          ctx.fillText(turn.time, padX + 38 + whoW, y + 4);
        }
      }
      y += 30;

      const blocks = parseMarkdownBlocks(turn.body);
      for (const b of blocks) {
        if (y > MAX_CANVAS_HEIGHT - 160) {
          truncated = true;
          break;
        }
        if (b.kind === 'heading') {
          const fs = (b.level ?? 2) <= 2 ? 16 : 15;
          ctx.font = `600 ${fs}px ${SANS}`;
          const wrapped = wrapText(ctx, b.lines.join(' '), contentW);
          y += 4;
          for (const l of wrapped) {
            if (!dryRun) {
              ctx.fillStyle = pal.t1;
              ctx.textBaseline = 'top';
              ctx.fillText(l, padX, y);
            }
            y += fs + 8;
          }
          y += 4;
        } else if (b.kind === 'code') {
          ctx.font = `400 12px ${MONO}`;
          const wrapped = b.lines.flatMap((l) => wrapText(ctx, l, contentW - 24));
          const boxH = Math.max(36, wrapped.length * 18 + 20);
          if (!dryRun) {
            drawRoundedRect(ctx, padX, y, contentW, boxH, 8);
            ctx.fillStyle = pal.codeBg;
            ctx.fill();
            ctx.strokeStyle = pal.line;
            ctx.lineWidth = 1;
            ctx.stroke();
            ctx.fillStyle = pal.t1;
            ctx.textBaseline = 'top';
            let cy = y + 10;
            for (const l of wrapped) {
              ctx.fillText(l, padX + 12, cy);
              cy += 18;
            }
          }
          y += boxH + 10;
        } else if (b.kind === 'table' && b.rows?.length) {
          const cols = Math.max(1, ...b.rows.map((r) => r.length));
          const colW = contentW / cols;
          const cellPadX = 10;
          const cellPadY = 7;
          const rowLayouts = b.rows.map((row, ri) => {
            ctx.font = ri === 0 ? `500 13px ${SANS}` : `400 13px ${SANS}`;
            const cellLines = Array.from({ length: cols }, (_, ci) => wrapText(ctx, row[ci] ?? '', Math.max(40, colW - cellPadX * 2)));
            const maxLines = Math.max(1, ...cellLines.map((cl) => cl.length));
            return { cellLines, h: maxLines * 19 + cellPadY * 2 };
          });
          const tableH = rowLayouts.reduce((s, r) => s + r.h, 0);
          if (!dryRun) {
            ctx.save();
            drawRoundedRect(ctx, padX, y, contentW, tableH, 8);
            ctx.clip();
            let ry = y;
            rowLayouts.forEach((rl, ri) => {
              if (ri === 0) {
                ctx.fillStyle = pal.codeBg;
                ctx.fillRect(padX, ry, contentW, rl.h);
              }
              if (ri > 0) {
                ctx.fillStyle = pal.line;
                ctx.fillRect(padX, ry, contentW, 1);
              }
              ctx.font = ri === 0 ? `500 13px ${SANS}` : `400 13px ${SANS}`;
              ctx.fillStyle = ri === 0 ? pal.t2 : pal.t1;
              ctx.textBaseline = 'top';
              rl.cellLines.forEach((cl, ci) => {
                let ly = ry + cellPadY;
                for (const line of cl) {
                  ctx.fillText(line, padX + ci * colW + cellPadX, ly);
                  ly += 19;
                }
              });
              ry += rl.h;
            });
            ctx.restore();
            drawRoundedRect(ctx, padX, y, contentW, tableH, 8);
            ctx.strokeStyle = pal.line;
            ctx.lineWidth = 1;
            ctx.stroke();
          }
          y += tableH + 12;
        } else if (b.kind === 'quote') {
          ctx.font = `400 14px ${SANS}`;
          const wrapped = b.lines.flatMap((l) => wrapText(ctx, l, contentW - 18));
          const qH = wrapped.length * 22 + 4;
          if (!dryRun) {
            ctx.fillStyle = pal.brand;
            ctx.fillRect(padX, y + 2, 2, qH - 4);
            ctx.fillStyle = pal.t2;
            ctx.textBaseline = 'top';
            let qy = y;
            for (const l of wrapped) {
              ctx.fillText(l, padX + 12, qy);
              qy += 22;
            }
          }
          y += qH + 8;
        } else {
          ctx.font = `400 15px ${SANS}`;
          const wrapped = b.lines.flatMap((l) => wrapText(ctx, l, contentW));
          for (const l of wrapped) {
            if (!dryRun) {
              ctx.fillStyle = pal.t1;
              ctx.textBaseline = 'top';
              ctx.fillText(l, padX, y);
            }
            y += 24;
          }
          y += 8;
        }
      }

      for (const im of turn.images ?? []) {
        const el = imgMap.get(im.dataUrl);
        if (!el) continue;
        const scale = Math.min(1, contentW / Math.max(1, el.naturalWidth), 420 / Math.max(1, el.naturalHeight));
        const iw = Math.round(el.naturalWidth * scale);
        const ih = Math.round(el.naturalHeight * scale);
        if (!dryRun) {
          ctx.drawImage(el, padX, y, iw, ih);
        }
        y += ih + 10;
      }
      y += 14;
    }

    if (truncated) {
      ctx.font = `400 12px ${SANS}`;
      if (!dryRun) {
        ctx.fillStyle = pal.t3;
        ctx.textBaseline = 'top';
        ctx.fillText('… 内容较长已截断，完整内容请改用「飞书文档」或「网页分享」', padX, y);
      }
      y += 24;
    }

    // Footer
    if (!dryRun) {
      ctx.fillStyle = pal.line;
      ctx.fillRect(padX, y, contentW, 1);
    }
    y += 12;
    ctx.font = `400 12px ${SANS}`;
    if (!dryRun) {
      ctx.fillStyle = pal.t3;
      ctx.textBaseline = 'top';
      ctx.fillText('由 Covey 工作台生成', padX, y);
    }
    y += 30;
    return Math.min(MAX_CANVAS_HEIGHT, Math.max(200, Math.ceil(y)));
  };

  const totalH = drawPass(mctx, true, 0);
  const canvas = document.createElement('canvas');
  canvas.width = width * dpr;
  canvas.height = totalH * dpr;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('画布渲染失败');
  ctx.scale(dpr, dpr);
  drawPass(ctx, false, totalH);

  return new Promise<Blob>((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error('长图生成失败'))), 'image/png');
  });
}
