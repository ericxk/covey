/* 大厅和专项页的负责人对话里，管家、负责人的长回答先只给第一段（T1086，主人在样张里选了 B，docs/ui.md 13 节 U30）：
 * 第一段是结论；开头连着几行“→ T12 开工：…”是派活去向，整块留着；第一段只是标题、以冒号结尾的空开场或太短时，再带下一段。
 * 纯函数，不碰页面；单测 scripts/answer-brief.test.mjs（npm run test:brief-answer）。 */

/** 全文超过这么多字才收（中文按字数，和飞书私聊里看到的一样长） */
export const BRIEF_MIN = 400;
/** 第一段短于这么多字时再带下一段（“结论：”“先说结论”这类只起个头的） */
const HEAD_SHORT = 16;
/** 收起后留下的超过全文这个比例就不收：收了也省不了多少 */
const KEEP_MAX = 0.7;

/** 收起时显示的开头（Markdown 原文）和全文字数 */
export interface AnswerBrief {
  head: string;
  total: number;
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

/** 回答 ``body`` 收起时给的开头；不用收（不长、只有一段、开头是代码、收了省不了多少）时为 null */
export function answerBrief(body: string | null | undefined): AnswerBrief | null {
  const text: string = (body ?? '').trim();
  if (text.length <= BRIEF_MIN) return null;
  const blocks: string[] = blocksOf(text);
  if (blocks.length < 2 || blocks[0].trim().startsWith('```')) return null;
  const head: string[] = [blocks[0]];
  if (!isRoute(blocks[0])) {
    let i = 0;
    // 标题、空开场、太短：带上下一段（最多再带两段，标题后面紧跟空开场也带过去）
    while (i < 2 && i + 1 < blocks.length && (isHeading(blocks[i]) || isOpener(blocks[i]) || blocks[i].trim().length < HEAD_SHORT)) {
      i += 1;
      head.push(blocks[i]);
    }
  }
  const shown: string = head.join('\n\n');
  if (shown.length > text.length * KEEP_MAX || head.length >= blocks.length) return null;
  return { head: shown, total: text.length };
}

/** 连着的几行“→ T12 开工：…”各占一行：Markdown 把单个换行当空格，几行去向会挤成一行（T1086）；只在去向行前补硬换行，别的不动 */
export function routeBreaks(body: string): string {
  return body.replace(/\n(?=[ \t]*(→|->)[ \t]*\S)/g, (m: string, _a: string, at: number) => (at > 0 && body[at - 1] !== '\n' ? '  \n' : m));
}
