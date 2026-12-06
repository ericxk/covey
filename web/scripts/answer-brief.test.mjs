// 大厅里管家、负责人的长回答先收起一部分（docs/ui.md U30：1200 字以内整段给，更长的留结论和第一节要点）的纯函数。跑：npm run test:brief-answer
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { BRIEF_MIN, aboutChars, answerBrief, blocksOf, routeBreaks } from '../client/src/cv/answerBrief.ts';

const long = (n) => '依据'.repeat(n);

test('不长的回答不收', () => {
  assert.equal(answerBrief('放到 T1063「调整网页工作台对话区Logo大小」里做。'), null);
  assert.equal(answerBrief(''), null);
  assert.equal(answerBrief(null), null);
  assert.equal(answerBrief('x'.repeat(BRIEF_MIN)), null);
});

test('1200 字以内整段给（专项里五六百字的回答不再收成一段）', () => {
  assert.equal(BRIEF_MIN, 1200);
  assert.equal(answerBrief(`**结论一句。**\n\n${long(250)}\n\n${long(250)}`), null);
});

test('长回答留结论和第一节的要点，写全文字数和收起的字数', () => {
  const body = `**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**\n\n${long(60)}\n\n${long(60)}\n\n${long(300)}\n\n${long(300)}`;
  const b = answerBrief(body);
  assert.ok(b);
  assert.equal(b.head, `**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**\n\n${long(60)}\n\n${long(60)}`);
  assert.equal(b.total, body.length);
  assert.equal(b.rest, body.length - b.head.length);
});

test('下一节的小标题来了就停，不以光秃秃的小标题收尾', () => {
  const body = `结论：两处都修好了，已经上线。\n\n### 一、改了什么\n\n${long(50)}\n\n### 二、怎么验的\n\n${long(700)}`;
  assert.equal(answerBrief(body).head, `结论：两处都修好了，已经上线。\n\n### 一、改了什么\n\n${long(50)}`);
  const bare = `结论一句，比十六个字长一点点，后面是细节。\n\n${long(170)}\n\n### 细节\n\n${long(700)}`;
  assert.ok(!answerBrief(bare).head.endsWith('### 细节'));
});

test('不在列表中间断开：放得下整个带上，放不下整个退回去', () => {
  const items = (n, w) => Array.from({ length: n }, (_, i) => `${i + 1}. ${long(w)}`).join('\n\n');
  const short = `结论一句，比十六个字长一点点。\n\n${items(4, 30)}\n\n${long(700)}`;
  assert.equal(answerBrief(short).head, `结论一句，比十六个字长一点点。\n\n${items(4, 30)}`);
  const big = `结论一句，比十六个字长一点点。\n\n${long(120)}\n\n${items(6, 40)}\n\n${long(700)}`;
  assert.equal(answerBrief(big).head, `结论一句，比十六个字长一点点。\n\n${long(120)}`);
});

test('按钮上的约数', () => {
  assert.equal(aboutChars(86), 86);
  assert.equal(aboutChars(864), 860);
  assert.equal(aboutChars(1864), 1900);
});

test('第一段是标题或以冒号结尾的空开场时，带上下一段', () => {
  const heading = `### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。\n\n${long(700)}`;
  assert.equal(answerBrief(heading).head, '### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。');
  const opener = `收到，两项均已按你的批复直接双线开工：\n\n1. **T1061** 隔离实测\n2. **T1062** 离线回放\n\n${long(700)}`;
  assert.ok(answerBrief(opener).head.startsWith('收到，两项均已按你的批复直接双线开工：\n\n1. **T1061**'));
});

test('开头几行派活去向整块留着', () => {
  const body = `→ T1068 开工：上线妙搭三层看板，出结果直接发到这里\n→ T1042 接着做：WLBY 降准入 56→44，出结果直接发到这里\n\n${long(700)}`;
  assert.equal(answerBrief(body).head.split('\n').length, 2);
});

test('代码块里的空行不切段；开头就是代码块的不收', () => {
  assert.deepEqual(blocksOf('a\n\n```\nx\n\ny\n```\n\nb'), ['a', '```\nx\n\ny\n```', 'b']);
  assert.equal(answerBrief('```\n' + long(700) + '\n```\n\n结尾'), null);
});

test('收了也省不了多少（开头占全文七成以上）就不收', () => {
  assert.equal(answerBrief(`${long(650)}\n\n短尾巴`), null);
});

test('连着的几行去向各占一行（补硬换行），别的单个换行不动', () => {
  assert.equal(routeBreaks('→ T7 接着做：甲\n→ T9 开工：乙'), '→ T7 接着做：甲  \n→ T9 开工：乙');
  assert.equal(routeBreaks('结论一句\n接着一句'), '结论一句\n接着一句');
  assert.equal(routeBreaks('结论\n\n→ T7 开工：甲'), '结论\n\n→ T7 开工：甲');
});
