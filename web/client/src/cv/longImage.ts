/**
 * 纯前端离屏高清 Canvas 对话长图渲染器（2x DPR，零第三方依赖，不受 CORS/iframe 样式污染）。
 * 支持暖石纸感浅/深色主题、标准/手机版宽、用户气泡、Agent Markdown 标题/段落/列表/代码块/表格/引用以及内嵌图片。
 * 支持本地敏感信息自动脱敏与手动点击区块涂红：敏感原文与涂红块绝不写入 Canvas 文本/图像像素，而是直接覆盖斜纹遮挡层。
 * 严格按 iOS Safari 单张画布像素面积上限截断，避免长对话导出空白图或 toBlob 返回 null。
 */
import { ownerShareText, type ShareDocumentInput } from '@shared/shareHtml';
import {
  REDACT_BLOCK_TOKEN,
  agentBlockId,
  applyShareRedaction,
  imageBlockId,
  ownerBlockId,
  parseShareMarkdownBlocks,
  splitSensitiveSegments,
  type LongImageBlockRect,
  type SensitiveSegment,
} from './shareRedact';

export interface LongImageRedactOptions {
  auto?: boolean;
  redactedBlocks?: ReadonlySet<string>;
  restoredHitIds?: ReadonlySet<string>;
}

export interface LongImageOptions {
  width?: number;
  theme?: 'light' | 'dark';
  redact?: LongImageRedactOptions;
}

export interface LongImageResult {
  blob: Blob;
  width: number;
  height: number;
  blocks: LongImageBlockRect[];
  /** 画满了，后面的记录没画上（图底也写了一行“内容较长已截断”） */
  truncated: boolean;
  /** 整条画完的记录数 */
  turnsDone: number;
  /** 动了笔的记录数：比 turnsDone 多 1 就是有一条只画了一半 */
  turnsStarted: number;
}

interface Palette {
  pageBg: string;
  cardBg: string;
  line: string;
  t1: string;
  t2: string;
  t3: string;
  /** 比 t3 再淡一档：回答头的时间、提问里的引用 */
  t4: string;
  brand: string;
  bubbleBg: string;
  bubbleBd: string;
  codeBg: string;
  redactBg: string;
  redactBd: string;
  redactHatch: string;
  redactFg: string;
}

const LIGHT: Palette = {
  pageBg: '#F3F1EB',
  cardBg: '#FAF9F6',
  line: '#E6E3DB',
  t1: '#1C1B18',
  t2: '#4A4740',
  t3: '#5B574E',
  t4: '#827C70',
  brand: '#1F54C7',
  bubbleBg: '#ECE8DF',
  bubbleBd: '#DDD8CC',
  codeBg: '#F2EFE8',
  redactBg: '#F3E8E6',
  redactBd: '#D9B8B4',
  redactHatch: '#B82626',
  redactFg: '#8E2323',
};

const DARK: Palette = {
  pageBg: '#141311',
  cardBg: '#1E1D1A',
  line: '#2E2D29',
  t1: '#EFECE6',
  t2: '#B8B3A8',
  t3: '#A6A094',
  t4: '#857F74',
  brand: '#68A2FF',
  bubbleBg: '#262420',
  bubbleBd: '#36332D',
  codeBg: '#181714',
  redactBg: '#2B1B1B',
  redactBd: '#5D3636',
  redactHatch: '#F47276',
  redactFg: '#F3B4B6',
};

const SANS = '-apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Segoe UI", "Microsoft YaHei", sans-serif';
const MONO = 'ui-monospace, "SF Mono", "JetBrains Mono", monospace';

export const MAX_CANVAS_HEIGHT = 14000;
/** 单边物理像素上限，兼容移动浏览器纹理尺寸限制 */
export const MAX_CANVAS_DIM = 16000;
/** iOS Safari 单张画布像素面积硬上限为 16,777,216（4096×4096），留余量控制在 16,000,000 以内 */
export const MAX_CANVAS_PIXELS = 16_000_000;
const FOOTER_RESERVE = 84;
const INLINE_MASK_W = 46;

export interface LongImageCanvasBudget {
  width: number;
  dpr: number;
  maxLogicalHeight: number;
  maxPhysicalWidth: number;
  maxPhysicalHeight: number;
}

/** 按宽度和设备倍率计算不突破 iOS 画布面积与单边上限的最大逻辑高度 */
export function longImageCanvasBudget(width: number, dpr = 2): LongImageCanvasBudget {
  const w = Math.max(360, Math.min(960, Math.round(width)));
  const scale = Math.max(1, dpr);
  const byArea = Math.floor(MAX_CANVAS_PIXELS / (w * scale * scale));
  const byDim = Math.floor(MAX_CANVAS_DIM / scale);
  const maxLogicalHeight = Math.max(400, Math.min(MAX_CANVAS_HEIGHT, byArea, byDim));
  return {
    width: w,
    dpr: scale,
    maxLogicalHeight,
    maxPhysicalWidth: w * scale,
    maxPhysicalHeight: maxLogicalHeight * scale,
  };
}

interface SegLinePiece {
  kind: 'text' | 'masked';
  text: string;
  width: number;
}

interface WrappedSegLine {
  pieces: SegLinePiece[];
  width: number;
}

function wrapSegmentedText(
  ctx: CanvasRenderingContext2D,
  text: string,
  maxWidth: number,
  autoRedact: boolean,
): WrappedSegLine[] {
  const out: WrappedSegLine[] = [];
  for (const para of String(text || '').replace(/\r\n/g, '\n').split('\n')) {
    if (!para) {
      out.push({ pieces: [], width: 0 });
      continue;
    }
    const segs: SensitiveSegment[] = splitSensitiveSegments(para, autoRedact);
    let linePieces: SegLinePiece[] = [];
    let lineW = 0;

    const flushLine = (): void => {
      out.push({ pieces: linePieces, width: lineW });
      linePieces = [];
      lineW = 0;
    };

    for (const seg of segs) {
      if (seg.kind === 'masked') {
        const mw = Math.min(INLINE_MASK_W, Math.max(28, maxWidth));
        if (lineW > 0 && lineW + mw > maxWidth) flushLine();
        linePieces.push({ kind: 'masked', text: '', width: mw });
        lineW += mw;
        continue;
      }
      let cur = '';
      for (const ch of Array.from(seg.text)) {
        const next = cur + ch;
        const w = ctx.measureText(next).width;
        if (lineW + w > maxWidth && (cur || linePieces.length > 0)) {
          if (cur) {
            const cw = ctx.measureText(cur).width;
            linePieces.push({ kind: 'text', text: cur, width: cw });
            lineW += cw;
          }
          flushLine();
          cur = ch;
        } else {
          cur = next;
        }
      }
      if (cur) {
        const cw = ctx.measureText(cur).width;
        linePieces.push({ kind: 'text', text: cur, width: cw });
        lineW += cw;
      }
    }
    if (linePieces.length > 0) flushLine();
  }
  return out;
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

/** 像素级斜纹涂红块：直接覆盖整块区域，不渲染底层原文或原图 */
function drawRedactedBlockCanvas(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  pal: Palette,
): void {
  ctx.save();
  drawRoundedRect(ctx, x, y, w, h, 8);
  ctx.fillStyle = pal.redactBg;
  ctx.fill();
  ctx.clip();
  ctx.strokeStyle = pal.redactHatch;
  ctx.globalAlpha = 0.16;
  ctx.lineWidth = 1.5;
  for (let dx = -h; dx < w + h; dx += 10) {
    ctx.beginPath();
    ctx.moveTo(x + dx, y);
    ctx.lineTo(x + dx + h, y + h);
    ctx.stroke();
  }
  ctx.restore();

  ctx.save();
  drawRoundedRect(ctx, x, y, w, h, 8);
  ctx.strokeStyle = pal.redactBd;
  ctx.lineWidth = 1;
  ctx.stroke();
  if (w >= 64 && h >= 18) {
    ctx.fillStyle = pal.redactFg;
    ctx.font = `500 11px ${SANS}`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(w >= 160 ? '已隐私涂红 · 点击可复原' : '已涂红', x + w / 2, y + h / 2);
  }
  ctx.restore();
}

/** 像素级行内斜纹脱敏胶囊：敏感字段绝不进入 fillText */
function drawRedactedInlineCanvas(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  w: number,
  h: number,
  pal: Palette,
): void {
  const pillH = Math.max(14, Math.min(h - 2, 18));
  const pillY = y + Math.max(0, Math.round((h - pillH) / 2) - 1);
  ctx.save();
  drawRoundedRect(ctx, x + 1, pillY, Math.max(16, w - 2), pillH, 4);
  ctx.fillStyle = pal.redactBg;
  ctx.fill();
  ctx.clip();
  ctx.strokeStyle = pal.redactHatch;
  ctx.globalAlpha = 0.22;
  ctx.lineWidth = 1.2;
  for (let dx = -pillH; dx < w + pillH; dx += 6) {
    ctx.beginPath();
    ctx.moveTo(x + dx, pillY);
    ctx.lineTo(x + dx + pillH, pillY + pillH);
    ctx.stroke();
  }
  ctx.restore();

  ctx.save();
  drawRoundedRect(ctx, x + 1, pillY, Math.max(16, w - 2), pillH, 4);
  ctx.strokeStyle = pal.redactBd;
  ctx.lineWidth = 0.8;
  ctx.stroke();
  ctx.fillStyle = pal.redactFg;
  ctx.font = `500 10px ${SANS}`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText('已脱敏', x + w / 2, pillY + pillH / 2 + 0.5);
  ctx.restore();
}

function paintSegmentedLine(
  ctx: CanvasRenderingContext2D,
  line: WrappedSegLine,
  x: number,
  y: number,
  lineH: number,
  textColor: string,
  font: string,
  pal: Palette,
): void {
  let curX = x;
  for (const p of line.pieces) {
    if (p.kind === 'masked') {
      drawRedactedInlineCanvas(ctx, curX, y, p.width, lineH, pal);
      curX += p.width;
    } else {
      ctx.font = font;
      ctx.fillStyle = textColor;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      ctx.fillText(p.text, curX, y);
      curX += p.width;
    }
  }
}

function releaseCanvas(canvas: HTMLCanvasElement): void {
  canvas.width = 0;
  canvas.height = 0;
}

function canvasToPng(canvas: HTMLCanvasElement): Promise<Blob | null> {
  return new Promise<Blob | null>((resolve) => {
    try {
      canvas.toBlob((blob) => resolve(blob), 'image/png');
    } catch {
      resolve(null);
    }
  });
}

/** 渲染高清对话长图并返回全部可点击涂红区块的逻辑坐标表 */
export async function renderLongImageWithLayout(
  doc: ShareDocumentInput,
  opts: LongImageOptions = {},
): Promise<LongImageResult> {
  const pal = (opts.theme ?? doc.theme ?? 'light') === 'dark' ? DARK : LIGHT;
  const reqWidth = Math.max(360, Math.min(960, Math.round(opts.width ?? 740)));
  const autoRedact = Boolean(opts.redact?.auto);
  const redactedBlocks: ReadonlySet<string> = opts.redact?.redactedBlocks ?? new Set<string>();
  const restoredHitIds: ReadonlySet<string> | undefined = opts.redact?.restoredHitIds;

  // 与只读网页导出共用同一套去格式投影+跨行+单条还原脱敏结果，再交由 Canvas 绘制（手动涂红块保持原高度占位以便点选复原）
  const viewDoc: ShareDocumentInput = autoRedact
    ? applyShareRedaction(doc, {
        autoRedact: true,
        redactedBlockIds: new Set<string>(),
        restoredHitIds,
        keepRedactedImages: true,
      }).doc
    : doc;

  // 预加载内嵌图片（已手动涂红的图片跳过加载）和回答头的头像图
  const imgMap = new Map<string, HTMLImageElement>();
  for (let ti = 0; ti < viewDoc.turns.length; ti += 1) {
    const t = viewDoc.turns[ti];
    if (t.avatar && !imgMap.has(t.avatar)) {
      const face = await loadHtmlImage(t.avatar);
      if (face) imgMap.set(t.avatar, face);
    }
    const imgs = t.images ?? [];
    for (let ii = 0; ii < imgs.length; ii += 1) {
      if (redactedBlocks.has(imageBlockId(t, ii, ti))) continue;
      const im = imgs[ii];
      if (!imgMap.has(im.dataUrl)) {
        const loaded = await loadHtmlImage(im.dataUrl);
        if (loaded) imgMap.set(im.dataUrl, loaded);
      }
    }
  }

  const measureCanvas = document.createElement('canvas');
  measureCanvas.width = 16;
  measureCanvas.height = 16;
  const mctx = measureCanvas.getContext('2d');
  if (!mctx) {
    releaseCanvas(measureCanvas);
    imgMap.clear();
    throw new Error('画布初始化失败');
  }

  try {
    const paintAtDpr = async (dpr: number): Promise<LongImageResult | null> => {
      const budget = longImageCanvasBudget(reqWidth, dpr);
      const width = budget.width;
      const padX = width <= 480 ? 20 : 32;
      const contentW = width - padX * 2;
      const limitY = budget.maxLogicalHeight - FOOTER_RESERVE;

      const drawPass = (
        ctx: CanvasRenderingContext2D,
        dryRun: boolean,
        totalH: number,
        recordedBlocks?: LongImageBlockRect[],
      ): { height: number; truncated: boolean; done: number; started: number } => {
        let y = 0;
        let done = 0;
        let started = 0;
        if (!dryRun) {
          ctx.fillStyle = pal.cardBg;
          ctx.fillRect(0, 0, width, totalH);
        }

        // Header
        y += 24;
        const titleFont = `600 18px ${SANS}`;
        ctx.font = titleFont;
        const titleLines = wrapSegmentedText(ctx, viewDoc.title || 'Covey 对话分享', contentW, false);
        for (const line of titleLines) {
          if (!dryRun) paintSegmentedLine(ctx, line, padX, y, 22, pal.t1, titleFont, pal);
          y += 26;
        }
        const metaText = [viewDoc.subtitle, `共 ${viewDoc.turns.length} 条记录`, 'Covey 工作台'].filter(Boolean).join(' · ');
        y += 4;
        const metaFont = `400 12px ${SANS}`;
        ctx.font = metaFont;
        const metaLines = wrapSegmentedText(ctx, metaText, contentW, false);
        for (const ml of metaLines) {
          if (!dryRun) paintSegmentedLine(ctx, ml, padX, y, 16, pal.t3, metaFont, pal);
          y += 18;
        }
        y += 6;
        if (!dryRun) {
          ctx.fillStyle = pal.line;
          ctx.fillRect(padX, y, contentW, 1);
        }
        y += 20;

        // Turns
        let truncated = false;
        for (let ti = 0; ti < viewDoc.turns.length; ti += 1) {
          const turn = viewDoc.turns[ti];
          if (y > limitY - 40) {
            truncated = true;
            break;
          }
          // 字和图都没有（图没拉到）的记录不画；它照样占一个下标，涂红编号和网页、飞书文档对得上
          if (!turn.body.trim() && !(turn.images ?? []).length) {
            done = ti + 1;
            continue;
          }

          if (turn.role === 'owner') {
            // 提问是一块浅灰气泡：不写“我 · 时间”、不描边，字号跟回答一样；引用缩成一行淡字，正文不露 Markdown 记号
            const ownerBid = ownerBlockId(turn, ti);
            const ownerRedacted = redactedBlocks.has(ownerBid) || turn.body.trim() === REDACT_BLOCK_TOKEN;
            const said = ownerRedacted ? { quote: '', text: '' } : ownerShareText(turn.body);
            const bubbleMaxW = Math.round(contentW * 0.84);
            const innerPadX = 18;
            const innerPadY = 13;
            const innerW = bubbleMaxW - innerPadX * 2;
            const bodyFont = `400 15px ${SANS}`;
            const quoteFont = `400 13px ${SANS}`;
            ctx.font = quoteFont;
            const quoteLines = said.quote ? wrapSegmentedText(ctx, `引用「${said.quote}」`, innerW, false) : [];
            const quoteH = quoteLines.length ? quoteLines.length * 20 + 4 : 0;
            ctx.font = bodyFont;
            const allBodyLines = said.text ? wrapSegmentedText(ctx, said.text, innerW, false) : [];
            const maxBodyLines = Math.max(0, Math.floor((limitY - y - innerPadY * 2 - quoteH) / 24));
            let bodyLines = allBodyLines;
            if (allBodyLines.length > maxBodyLines) {
              if (maxBodyLines < 1) {
                truncated = true;
                break;
              }
              bodyLines = allBodyLines.slice(0, maxBodyLines);
              truncated = true;
            }
            started = ti + 1;

            let maxLineW = ownerRedacted ? Math.min(innerW, 180) : 24;
            for (const l of [...quoteLines, ...bodyLines]) maxLineW = Math.max(maxLineW, l.width);
            const bubbleW = Math.min(bubbleMaxW, Math.ceil(maxLineW + innerPadX * 2 + 2));
            const imgItems: { bid: string; img: HTMLImageElement | null; w: number; h: number; redacted: boolean }[] = [];
            const bodyH = ownerRedacted ? 36 : bodyLines.length * 24;
            const hasBody = ownerRedacted || bodyLines.length > 0 || quoteLines.length > 0;
            let usedH = innerPadY * 2 + quoteH + bodyH;
            if (!truncated) {
              const rawImgs = turn.images ?? [];
              for (let ii = 0; ii < rawImgs.length; ii += 1) {
                const im = rawImgs[ii];
                const bid = imageBlockId(turn, ii, ti);
                const imRedacted = redactedBlocks.has(bid);
                const el = imRedacted ? null : (imgMap.get(im.dataUrl) ?? null);
                if (!imRedacted && !el) continue;
                const iw = el
                  ? Math.round(el.naturalWidth * Math.min(1, innerW / Math.max(1, el.naturalWidth), 320 / Math.max(1, el.naturalHeight)))
                  : Math.min(innerW, 220);
                const ih = el
                  ? Math.round(el.naturalHeight * Math.min(1, innerW / Math.max(1, el.naturalWidth), 320 / Math.max(1, el.naturalHeight)))
                  : 88;
                const addH = (imgItems.length === 0 && !hasBody ? 0 : 8) + ih;
                if (y + usedH + addH > limitY) {
                  truncated = true;
                  break;
                }
                imgItems.push({ bid, img: el, w: iw, h: ih, redacted: imRedacted });
                usedH += addH;
              }
            }
            const finalBubbleW = imgItems.length ? Math.max(bubbleW, ...imgItems.map((x) => x.w + innerPadX * 2)) : bubbleW;
            const bubbleH = usedH;
            const bx = width - padX - finalBubbleW;

            if (!dryRun) {
              drawRoundedRect(ctx, bx, y, finalBubbleW, bubbleH, 16);
              ctx.fillStyle = pal.bubbleBg;
              ctx.fill();

              let by = y + innerPadY;
              for (const l of quoteLines) {
                paintSegmentedLine(ctx, l, bx + innerPadX, by, 20, pal.t4, quoteFont, pal);
                by += 20;
              }
              if (quoteLines.length) by += 4;
              if (ownerRedacted || bodyLines.length) {
                if (ownerRedacted) {
                  drawRedactedBlockCanvas(ctx, bx + innerPadX, by, finalBubbleW - innerPadX * 2, bodyH, pal);
                } else {
                  let ty = by;
                  for (const l of bodyLines) {
                    paintSegmentedLine(ctx, l, bx + innerPadX, ty, 24, pal.t1, bodyFont, pal);
                    ty += 24;
                  }
                }
              }
              if (hasBody) {
                // 涂红的是整句提问（连引用那行）：点气泡里字的那块就行
                recordedBlocks?.push({
                  id: ownerBid,
                  turnIndex: ti,
                  kind: 'owner',
                  label: '提问正文',
                  x: bx + innerPadX,
                  y: y + innerPadY,
                  w: finalBubbleW - innerPadX * 2,
                  h: Math.max(24, quoteH + bodyH),
                  redacted: ownerRedacted,
                });
              }
              by += bodyH;
              imgItems.forEach((ih, k) => {
                if (k > 0 || hasBody) by += 8;
                if (ih.redacted || !ih.img) {
                  drawRedactedBlockCanvas(ctx, bx + innerPadX, by, ih.w, ih.h, pal);
                } else {
                  ctx.drawImage(ih.img, bx + innerPadX, by, ih.w, ih.h);
                }
                recordedBlocks?.push({
                  id: ih.bid,
                  turnIndex: ti,
                  kind: 'image',
                  label: '附图',
                  x: bx + innerPadX,
                  y: by,
                  w: ih.w,
                  h: ih.h,
                  redacted: ih.redacted,
                });
                by += ih.h;
              });
            }
            y += bubbleH + 22;
            if (truncated) break;
            done = ti + 1;
            continue;
          }

          // 回答平铺：头上一行圆头像（头像图、话题的 T 号胶囊，或名字首字）、短名、淡一档的时间
          const who = turn.who || 'Covey';
          started = ti + 1;
          if (!dryRun) {
            const face = turn.avatar ? imgMap.get(turn.avatar) : undefined;
            let nameX = padX + 30;
            if (face) {
              ctx.save();
              drawRoundedRect(ctx, padX, y, 22, 22, 11);
              ctx.clip();
              ctx.drawImage(face, padX, y, 22, 22);
              ctx.restore();
            } else if (turn.badge) {
              ctx.font = `600 11px ${SANS}`;
              const tagW = Math.ceil(ctx.measureText(turn.badge).width) + 14;
              drawRoundedRect(ctx, padX, y + 1, tagW, 20, 10);
              ctx.fillStyle = turn.hue || pal.brand;
              ctx.fill();
              ctx.fillStyle = '#ffffff';
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(turn.badge, padX + tagW / 2, y + 11.5);
              nameX = padX + tagW + 8;
            } else {
              drawRoundedRect(ctx, padX, y, 22, 22, 11);
              ctx.fillStyle = pal.brand;
              ctx.fill();
              ctx.font = `600 11px ${SANS}`;
              ctx.fillStyle = '#ffffff';
              ctx.textAlign = 'center';
              ctx.textBaseline = 'middle';
              ctx.fillText(Array.from(who)[0] ?? 'C', padX + 11, y + 11);
            }
            ctx.textAlign = 'left';
            ctx.textBaseline = 'top';
            ctx.font = `600 13px ${SANS}`;
            ctx.fillStyle = pal.t1;
            const nameMax = Math.max(40, contentW - (nameX - padX) - 90);
            let name = who;
            if (ctx.measureText(name).width > nameMax) {
              while (name.length > 1 && ctx.measureText(`${name}…`).width > nameMax) name = name.slice(0, -1);
              name = `${name}…`;
            }
            ctx.fillText(name, nameX, y + 3);
            const whoW = ctx.measureText(name).width;
            if (turn.time) {
              ctx.font = `400 12px ${SANS}`;
              ctx.fillStyle = pal.t4;
              ctx.fillText(turn.time, nameX + 8 + whoW, y + 4);
            }
          }
          y += 30;

          const blocks = parseShareMarkdownBlocks(turn.body);
          for (let bi = 0; bi < blocks.length; bi += 1) {
            const b = blocks[bi];
            const bid = agentBlockId(turn, bi, ti);
            const isBlockRedacted = redactedBlocks.has(bid) || b.rawLines.join('\n').trim() === REDACT_BLOCK_TOKEN;
            if (y > limitY - 24) {
              truncated = true;
              break;
            }
            const startY = y;
            if (b.kind === 'heading') {
              const fs = (b.level ?? 2) <= 2 ? 16 : 15;
              const font = `600 ${fs}px ${SANS}`;
              ctx.font = font;
              const wrapped = wrapSegmentedText(ctx, b.lines.join(' '), contentW, false);
              y += 4;
              const blockTop = y;
              const shownLines: WrappedSegLine[] = [];
              for (const l of wrapped) {
                if (y + fs + 8 > limitY) {
                  truncated = true;
                  break;
                }
                shownLines.push(l);
                y += fs + 8;
              }
              const blockH = Math.max(fs + 8, y - blockTop);
              if (!dryRun && shownLines.length) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, blockTop, contentW, blockH, pal);
                } else {
                  let hy = blockTop;
                  for (const l of shownLines) {
                    paintSegmentedLine(ctx, l, padX, hy, fs + 6, pal.t1, font, pal);
                    hy += fs + 8;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'heading', label: '标题', x: padX, y: blockTop, w: contentW, h: blockH, redacted: isBlockRedacted });
              }
              if (truncated) break;
              y += 4;
            } else if (b.kind === 'code') {
              const font = `400 12px ${MONO}`;
              ctx.font = font;
              const wrapped = b.lines.flatMap((l) => wrapSegmentedText(ctx, l, contentW - 24, false));
              const maxCodeLines = Math.floor((limitY - y - 20) / 18);
              if (maxCodeLines < 1) {
                truncated = true;
                break;
              }
              const shown = wrapped.length > maxCodeLines ? wrapped.slice(0, maxCodeLines) : wrapped;
              if (shown.length < wrapped.length) truncated = true;
              const boxH = Math.max(36, shown.length * 18 + 20);
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, boxH, pal);
                } else {
                  drawRoundedRect(ctx, padX, y, contentW, boxH, 8);
                  ctx.fillStyle = pal.codeBg;
                  ctx.fill();
                  ctx.strokeStyle = pal.line;
                  ctx.lineWidth = 1;
                  ctx.stroke();
                  let cy = y + 10;
                  for (const l of shown) {
                    paintSegmentedLine(ctx, l, padX + 12, cy, 18, pal.t1, font, pal);
                    cy += 18;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'code', label: '代码块', x: padX, y, w: contentW, h: boxH, redacted: isBlockRedacted });
              }
              y += boxH + 10;
              if (truncated) break;
            } else if (b.kind === 'table' && b.rows?.length) {
              const cols = Math.max(1, ...b.rows.map((r) => r.length));
              const colW = contentW / cols;
              const cellPadX = 10;
              const cellPadY = 7;
              const rowLayouts = b.rows.map((row, ri) => {
                const font = ri === 0 ? `500 13px ${SANS}` : `400 13px ${SANS}`;
                ctx.font = font;
                const cellLines = Array.from({ length: cols }, (_, ci) => wrapSegmentedText(ctx, row[ci] ?? '', Math.max(40, colW - cellPadX * 2), false));
                const maxLines = Math.max(1, ...cellLines.map((cl) => cl.length));
                return { cellLines, font, h: maxLines * 19 + cellPadY * 2 };
              });
              const shownRows: typeof rowLayouts = [];
              let tableH = 0;
              for (const rl of rowLayouts) {
                if (y + tableH + rl.h > limitY) {
                  truncated = true;
                  break;
                }
                shownRows.push(rl);
                tableH += rl.h;
              }
              if (!shownRows.length) {
                truncated = true;
                break;
              }
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, tableH, pal);
                } else {
                  ctx.save();
                  drawRoundedRect(ctx, padX, y, contentW, tableH, 8);
                  ctx.clip();
                  let ry = y;
                  shownRows.forEach((rl, ri) => {
                    if (ri === 0) {
                      ctx.fillStyle = pal.codeBg;
                      ctx.fillRect(padX, ry, contentW, rl.h);
                    }
                    if (ri > 0) {
                      ctx.fillStyle = pal.line;
                      ctx.fillRect(padX, ry, contentW, 1);
                    }
                    const color = ri === 0 ? pal.t2 : pal.t1;
                    rl.cellLines.forEach((cl, ci) => {
                      let ly = ry + cellPadY;
                      for (const line of cl) {
                        paintSegmentedLine(ctx, line, padX + ci * colW + cellPadX, ly, 19, color, rl.font, pal);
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
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'table', label: '表格', x: padX, y, w: contentW, h: tableH, redacted: isBlockRedacted });
              }
              y += tableH + 12;
              if (truncated) break;
            } else if (b.kind === 'quote') {
              const font = `400 14px ${SANS}`;
              ctx.font = font;
              const wrapped = b.lines.flatMap((l) => wrapSegmentedText(ctx, l, contentW - 18, false));
              const maxQuoteLines = Math.floor((limitY - y - 4) / 22);
              if (maxQuoteLines < 1) {
                truncated = true;
                break;
              }
              const shown = wrapped.length > maxQuoteLines ? wrapped.slice(0, maxQuoteLines) : wrapped;
              if (shown.length < wrapped.length) truncated = true;
              const qH = Math.max(26, shown.length * 22 + 4);
              if (!dryRun) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, y, contentW, qH, pal);
                } else {
                  ctx.fillStyle = pal.brand;
                  ctx.fillRect(padX, y + 2, 2, qH - 4);
                  let qy = y;
                  for (const l of shown) {
                    paintSegmentedLine(ctx, l, padX + 12, qy, 22, pal.t2, font, pal);
                    qy += 22;
                  }
                }
                recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'quote', label: '引用', x: padX, y, w: contentW, h: qH, redacted: isBlockRedacted });
              }
              y += qH + 8;
              if (truncated) break;
            } else {
              const font = `400 15px ${SANS}`;
              ctx.font = font;
              const wrapped = b.lines.flatMap((l) => wrapSegmentedText(ctx, l, contentW, false));
              const shown: WrappedSegLine[] = [];
              for (const l of wrapped) {
                if (y + 24 > limitY) {
                  truncated = true;
                  break;
                }
                shown.push(l);
                y += 24;
              }
              const blockH = Math.max(26, y - startY);
              if (!dryRun && shown.length) {
                if (isBlockRedacted) {
                  drawRedactedBlockCanvas(ctx, padX, startY, contentW, blockH, pal);
                } else {
                  let py = startY;
                  for (const l of shown) {
                    paintSegmentedLine(ctx, l, padX, py, 24, pal.t1, font, pal);
                    py += 24;
                  }
                }
                recordedBlocks?.push({
                  id: bid,
                  turnIndex: ti,
                  kind: b.kind === 'list' ? 'list' : 'paragraph',
                  label: b.kind === 'list' ? '列表' : '段落',
                  x: padX,
                  y: startY,
                  w: contentW,
                  h: blockH,
                  redacted: isBlockRedacted,
                });
              }
              if (truncated) break;
              y += 8;
            }
          }
          if (truncated) break;

          const rawImgs = turn.images ?? [];
          for (let ii = 0; ii < rawImgs.length; ii += 1) {
            const im = rawImgs[ii];
            const bid = imageBlockId(turn, ii, ti);
            const imRedacted = redactedBlocks.has(bid);
            const el = imRedacted ? null : (imgMap.get(im.dataUrl) ?? null);
            if (!imRedacted && !el) continue;
            const scale = el ? Math.min(1, contentW / Math.max(1, el.naturalWidth), 420 / Math.max(1, el.naturalHeight)) : 1;
            const iw = el ? Math.round(el.naturalWidth * scale) : Math.min(contentW, 320);
            const ih = el ? Math.round(el.naturalHeight * scale) : 110;
            if (y + ih + 10 > limitY) {
              truncated = true;
              break;
            }
            if (!dryRun) {
              if (imRedacted || !el) {
                drawRedactedBlockCanvas(ctx, padX, y, iw, ih, pal);
              } else {
                ctx.drawImage(el, padX, y, iw, ih);
              }
              recordedBlocks?.push({ id: bid, turnIndex: ti, kind: 'image', label: '附图', x: padX, y, w: iw, h: ih, redacted: imRedacted });
            }
            y += ih + 10;
          }
          if (truncated) break;
          y += 14;
          done = ti + 1;
        }

        if (truncated) {
          ctx.font = `400 12px ${SANS}`;
          if (!dryRun) {
            ctx.fillStyle = pal.t3;
            ctx.textAlign = 'left';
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
          ctx.textAlign = 'left';
          ctx.textBaseline = 'top';
          ctx.fillText('由 Covey 工作台生成', padX, y);
        }
        y += 30;
        return { height: Math.min(budget.maxLogicalHeight, Math.max(200, Math.ceil(y))), truncated, done, started: Math.max(done, started) };
      };

      const totalH = drawPass(mctx, true, 0).height;
      const canvas = document.createElement('canvas');
      try {
        canvas.width = width * dpr;
        canvas.height = totalH * dpr;
        const ctx = canvas.getContext('2d');
        if (!ctx) return null;
        ctx.scale(dpr, dpr);
        const blocks: LongImageBlockRect[] = [];
        const drawn = drawPass(ctx, false, totalH, blocks);
        const blob = await canvasToPng(canvas);
        if (!blob) return null;
        return { blob, width, height: totalH, blocks, truncated: drawn.truncated, turnsDone: drawn.done, turnsStarted: drawn.started };
      } finally {
        releaseCanvas(canvas);
      }
    };

    // 先按 2x 高清渲染；移动端内存紧张导致导出失败时自动降级 1x 兜底
    const hi = await paintAtDpr(2);
    if (hi) return hi;
    const lo = await paintAtDpr(1);
    if (lo) return lo;
    throw new Error('长图生成失败，请减少勾选轮次或改用飞书文档/网页分享');
  } finally {
    releaseCanvas(measureCanvas);
    imgMap.clear();
  }
}

export async function renderLongImage(doc: ShareDocumentInput, opts: LongImageOptions = {}): Promise<Blob> {
  const res = await renderLongImageWithLayout(doc, opts);
  return res.blob;
}
