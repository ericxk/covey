/* 大厅和专项页的负责人对话里，管家、负责人的长回答先收起一部分（docs/ui.md 13 节 U30）：
 * 1200 字以内整段给（专项里 500–1200 字的回答以前被收成一段，要多点一下才看得到依据）；更长的留“结论 + 第一节的要点”，
 * 大约 320–400 字，按整段留：不在列表、小标题中间断开，最后一块不是光秃秃的小标题。开头连着几行“→ T12 开工：…”是派活去向，整块留着。
 * 纯函数，不碰页面；单测 scripts/answer-brief.test.mjs（npm run test:brief-answer）。 */

/** 全文超过这么多字才收（中文按字数，和飞书私聊里看到的一样长） */
export const BRIEF_MIN = 1200;
/** 主角自醒主动汇报超过这么多字即先收成开头摘要 */
export const AUTO_BRIEF_MIN = 280;
/** 收起时大约留这么多字：够了就停在段落边界上 */
const HEAD_AIM = 320;
/** 为了把一个列表、一节留完整，最多放宽到这么多字；再长就停在它前面 */
const HEAD_CAP = 480;
/** 自醒汇报收起时保留的目标字数与上限 */
const AUTO_HEAD_AIM = 180;
const AUTO_HEAD_CAP = 260;
/** 第一段短于这么多字时再带下一段（“结论：”“先说结论”这类只起个头的） */
const HEAD_SHORT = 16;
/** 收起后留下的超过全文这个比例就不收：收了也省不了多少 */
const KEEP_MAX = 0.7;

/** 收起时显示的开头（Markdown 原文）、全文字数和收起的字数 */
interface AnswerBrief {
  head: string;
  total: number;
  rest: number;
}

/** 按空行切段，代码块里的空行不算 */
export function blocksOf(text: string): string[] {
  const out: string[] = [];
  let cur: string[] = [];
  let fence = false;
  for (const line of text.split('\n')) {
    if (line.trim().startsWith('```')) fence = !fence;
    if (!fence && !line.trim()) {
      if (cur.length) out.push(cur.join('\n'));
      cur = [];
      continue;
    }
    cur.push(line);
  }
  if (cur.length) out.push(cur.join('\n'));
  return out;
}

const isHeading = (block: string): boolean => /^#{1,6}\s/.test(block.trim()) && !block.trim().includes('\n');
const isOpener = (block: string): boolean => /[：:]\s*$/.test(block.trim());
const isRoute = (block: string): boolean => block.split('\n').every((line: string) => /^\s*(→|->)\s*\S/.test(line));
/** 列表的一块（“- ”“1. ”开头）：松散列表的几项之间有空行，切出来是几块，要一起留或一起不留 */
const isList = (block: string): boolean => /^\s*([-*+]|\d+[.)])\s/u.test(block);

function cutBrief(body: string | null | undefined, minChars: number, headAim: number, headCap: number): AnswerBrief | null {
  const text: string = (body ?? '').trim();
  if (text.length <= minChars) return null;
  const blocks: string[] = blocksOf(text);
  if (blocks.length < 2 || blocks[0].trim().startsWith('```')) return null;
  const head: string[] = [blocks[0]];
  let i = 0;
  if (!isRoute(blocks[0])) {
    // 标题、空开场、太短：带上下一段（最多再带两段，标题后面紧跟空开场也带过去）
    while (i < 2 && i + 1 < blocks.length && (isHeading(blocks[i]) || isOpener(blocks[i]) || blocks[i].trim().length < HEAD_SHORT)) {
      i += 1;
      head.push(blocks[i]);
    }
  }
  const size = (): number => head.join('\n\n').length;
  // 结论之后接着带第一节的要点，到大约 headAim 字停在段落边界；下一节的小标题来了就停
  while (i + 1 < blocks.length && size() < headAim) {
    const next: string = blocks[i + 1];
    if (isHeading(next) && head.some((b: string) => !isHeading(b) && !isRoute(b)) && head.length > 1) break;
    if (size() + next.length + 2 > headCap) break;
    i += 1;
    head.push(next);
  }
  // 停在一个松散列表中间：后面几项一起带上（放得下的话），放不下就把这个列表整个退回去
  if (isList(head[head.length - 1]) && i + 1 < blocks.length && isList(blocks[i + 1])) {
    let j: number = i;
    let extra = 0;
    while (j + 1 < blocks.length && isList(blocks[j + 1])) {
      extra += blocks[j + 1].length + 2;
      j += 1;
    }
    if (size() + extra <= headCap) {
      head.push(...blocks.slice(i + 1, j + 1));
    } else {
      while (head.length > 1 && isList(head[head.length - 1])) head.pop();
    }
  }
  // 不以光秃秃的小标题收尾
  while (head.length > 1 && isHeading(head[head.length - 1])) head.pop();
  const shown: string = head.join('\n\n');
  if (shown.length > text.length * KEEP_MAX || head.length >= blocks.length) return null;
  return { head: shown, total: text.length, rest: text.length - shown.length };
}

/** 回答 ``body`` 收起时给的开头；不用收（不长、只有一段、开头是代码、收了省不了多少）时为 null */
export function answerBrief(body: string | null | undefined): AnswerBrief | null {
  return cutBrief(body, BRIEF_MIN, HEAD_AIM, HEAD_CAP);
}

/** 主角自醒主动汇报的收起开头：超过 280 字即先留首结论 */
export function answerBriefAuto(body: string | null | undefined): AnswerBrief | null {
  return cutBrief(body, AUTO_BRIEF_MIN, AUTO_HEAD_AIM, AUTO_HEAD_CAP);
}

/** 按钮上的“约 N 字”：百字以内照写，千字以内取整十，再长取整百 */
export function aboutChars(n: number): number {
  if (n < 100) return n;
  return n < 1000 ? Math.round(n / 10) * 10 : Math.round(n / 100) * 100;
}

/** 连着的几行“→ T12 开工：…”各占一行：Markdown 把单个换行当空格，几行去向会挤成一行（T1086）；只在去向行前补硬换行，别的不动 */
export function routeBreaks(body: string): string {
  return body.replace(/\n(?=[ \t]*(→|->)[ \t]*\S)/g, (m: string, _a: string, at: number) => (at > 0 && body[at - 1] !== '\n' ? '  \n' : m));
}
