// 大厅里管家、负责人的长回答先只给第一段（T1086，docs/ui.md U30）的纯函数。跑：npm run test:brief-answer
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { BRIEF_MIN, answerBrief, blocksOf, routeBreaks } from '../client/src/cv/answerBrief.ts';

const long = (n) => '依据'.repeat(n);

test('不长的回答不收', () => {
  assert.equal(answerBrief('放到 T1063「调整网页工作台对话区Logo大小」里做。'), null);
  assert.equal(answerBrief(''), null);
  assert.equal(answerBrief(null), null);
  assert.equal(answerBrief('x'.repeat(BRIEF_MIN)), null);
});

test('长回答只给第一段（结论），写全文字数', () => {
  const body = `**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**\n\n${long(200)}\n\n${long(200)}`;
  const b = answerBrief(body);
  assert.ok(b);
  assert.equal(b.head, '**服务目前可用性很稳（0 限流、63/63 健康），但端到端延迟依然偏高。**');
  assert.equal(b.total, body.length);
});

test('第一段是标题或以冒号结尾的空开场时，带上下一段', () => {
  const heading = `### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。\n\n${long(300)}`;
  assert.equal(answerBrief(heading).head, '### 一、当前进展（整体非常顺，无异常、无待答卡）\n\n刚在 00:11 达成新里程碑：21 / 21 台已全部升满。');
  const opener = `收到，两项均已按你的批复直接双线开工：\n\n1. **T1061** 隔离实测\n2. **T1062** 离线回放\n\n${long(300)}`;
  assert.ok(answerBrief(opener).head.startsWith('收到，两项均已按你的批复直接双线开工：\n\n1. **T1061**'));
});

test('开头几行派活去向整块留着', () => {
  const body = `→ T1068 开工：上线妙搭三层看板，出结果直接发到这里\n→ T1042 接着做：WLBY 降准入 56→44，出结果直接发到这里\n\n${long(300)}`;
  assert.equal(answerBrief(body).head.split('\n').length, 2);
});

test('代码块里的空行不切段；开头就是代码块的不收', () => {
  assert.deepEqual(blocksOf('a\n\n```\nx\n\ny\n```\n\nb'), ['a', '```\nx\n\ny\n```', 'b']);
  assert.equal(answerBrief('```\n' + long(300) + '\n```\n\n结尾'), null);
});

test('收了也省不了多少（开头占全文七成以上）就不收', () => {
  assert.equal(answerBrief(`${long(250)}\n\n短尾巴`), null);
});

test('连着的几行去向各占一行（补硬换行），别的单个换行不动', () => {
  assert.equal(routeBreaks('→ T7 接着做：甲\n→ T9 开工：乙'), '→ T7 接着做：甲  \n→ T9 开工：乙');
  assert.equal(routeBreaks('结论一句\n接着一句'), '结论一句\n接着一句');
  assert.equal(routeBreaks('结论\n\n→ T7 开工：甲'), '结论\n\n→ T7 开工：甲');
});
