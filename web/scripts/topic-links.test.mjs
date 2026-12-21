// 全前端 T 号统一链接化、按号跳转路由、问题卡背景与多来源（v115）防回归单测
// 覆盖：topicRef 纯正则与路由解析、topicSlot /topics/num/:number 防误判、
// workbench.shapes v115 白名单整形、Md.tsx AST 行为、全组件零 <button>/<a> 嵌套 AST 守卫、
// 以及 topic-chip.css @layer 与零裸十六进制色值守卫。
// 跑：npm run test:topic-links
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import ts from 'typescript';

import * as TR from '../client/src/cv/topicRef.ts';
import { isTopicPath, topicKeyOf } from '../client/src/cv/topicSlot.ts';
import * as Shapes from '../server/modules/workbench/workbench.shapes.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = join(HERE, '..');
const CV = join(WEB, 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('1. topicRef 文本拆分与行内代码 T 号识别：精确命中独立 T 号，不误伤时间戳、标识符与超长号', () => {
  assert.deepEqual(TR.splitTopicText('见T2594/T2899结论'), [
    { kind: 'text', text: '见' },
    { kind: 'topic', number: 2594, text: 'T2594' },
    { kind: 'text', text: '/' },
    { kind: 'topic', number: 2899, text: 'T2899' },
    { kind: 'text', text: '结论' },
  ]);

  assert.deepEqual(TR.splitTopicText('主线 T1 与 T999999 都已验证'), [
    { kind: 'text', text: '主线 ' },
    { kind: 'topic', number: 1, text: 'T1' },
    { kind: 'text', text: ' 与 ' },
    { kind: 'topic', number: 999999, text: 'T999999' },
    { kind: 'text', text: ' 都已验证' },
  ]);

  // 绝不误伤 ISO 时间戳、前导零、超长位数、英文前后缀标识符、小写 t
  for (const plain of [
    '2026-12-20T16:00:00Z',
    'GPT4 与 MT2594 都不是话题号',
    'T0 和 T012 应保持纯文本',
    'T1234567 超过 6 位不识别',
    'T2594_foo 和 T2594a 不拆出来',
    '小写 t2594 不转换',
    '普通文本没有编号',
  ]) {
    const segs = TR.splitTopicText(plain);
    assert.deepEqual(segs, [{ kind: 'text', text: plain }], `不应误识别：${plain}`);
    assert.equal(TR.HAS_TOPIC_NUM_RE.test(plain), false, `HAS_TOPIC_NUM_RE 不应命中：${plain}`);
  }

  // 行内代码仅精确匹配 /^T[1-9]\d{0,5}$/u
  assert.equal(TR.matchInlineCodeTopic('T2594'), 2594);
  assert.equal(TR.matchInlineCodeTopic('T1'), 1);
  assert.equal(TR.matchInlineCodeTopic('T999999'), 999999);
  for (const nope of ['', ' T2594 ', 'T0', 'T01', 'T1234567', 'T2594_foo', 'T2594 结论', 'GPT4', 't2594', '2026-12-20T16:00']) {
    assert.equal(TR.matchInlineCodeTopic(nope), null, `行内代码不应命中：${nope}`);
  }
});

test('2. 路由与地址解析：/topics/num/:number 不被 topicSlot 误判为 key="num"', () => {
  assert.equal(TR.parseTopicNumberParam('1402'), 1402);
  assert.equal(TR.parseTopicNumberParam('T1402'), null);
  assert.equal(TR.parseTopicNumberParam('0'), null);
  assert.equal(TR.parseTopicNumberParam('1000000'), null);
  assert.equal(TR.parseTopicNumberParam('abc'), null);

  assert.equal(TR.topicChipHref(2594, 'key/a'), '/topics/key%2Fa');
  assert.equal(TR.topicChipHref(1402), '/topics/num/1402');

  assert.equal(TR.resolvedTopicPath({ key: 'tk1', kind: 'topic', project_key: 'p1' }), '/topics/tk1');
  assert.equal(TR.resolvedTopicPath({ key: 'bk1', kind: 'butler', project_key: null }), '/butler');
  assert.equal(TR.resolvedTopicPath({ key: 'lk1', kind: 'lead', project_key: 'p1' }), '/projects/p1/chat');

  assert.equal(TR.isCoveyTopicScheme('covey-topic:abc'), true);
  assert.equal(TR.isCoveyTopicScheme('covey-topic-num:1402'), true);
  assert.equal(TR.isCoveyTopicScheme('covey-topic-code:2594'), true);
  assert.equal(TR.isCoveyTopicScheme('https://example.com'), false);

  assert.equal(TR.decodeCoveyTopicNumHref('covey-topic-num:1402', TR.COVEY_TOPIC_NUM_SCHEME), 1402);
  assert.equal(TR.decodeCoveyTopicNumHref('covey-topic-code:2594', TR.COVEY_TOPIC_CODE_SCHEME), 2594);
  assert.equal(TR.decodeCoveyTopicNumHref('covey-topic:abc', TR.COVEY_TOPIC_NUM_SCHEME), null);

  assert.equal(topicKeyOf('/topics/num/1402'), '', '/topics/num/1402 绝不能把 num 当成 topicKey');
  assert.equal(isTopicPath('/topics/num/1402'), false);
  assert.equal(topicKeyOf('/topics/t_abc123'), 't_abc123');
  assert.equal(isTopicPath('/topics/t_abc123'), true);
});

test('3. 服务端 workbench.shapes（v115）：问题卡 summary 与 source_topics 严格白名单整形', () => {
  assert.equal(Shapes.questionSummaryOf(''), undefined);
  assert.equal(Shapes.questionSummaryOf('   '), undefined);
  assert.equal(Shapes.questionSummaryOf('  围绕 T2594 与 T2899 的两处改动确认  '), '围绕 T2594 与 T2899 的两处改动确认');
  const longSum = Shapes.questionSummaryOf('字'.repeat(400));
  assert.ok(longSum && Array.from(longSum).length <= 300, 'summary 不得超过 300 字上限');

  const cleaned = Shapes.questionSourcesOf([
    { topic_key: 'k2594', number: 2594, title: '前端链接化', custody: 'delegated', inferred: false, auto_linked: true, extra_leak: '/abs/path' },
    { topic_key: 'k2594', number: 2594, title: '重复项应去重' },
    { topic_key: 'k1402', number: 1402, title: '更早历史话题', inferred: true },
    { topic_key: '', number: 999 },
    { topic_key: 'k3001', number: 3001, title: '三号' },
    { topic_key: 'k3002', number: 3002, title: '四号' },
    { topic_key: 'k3003', number: 3003, title: '五号' },
    { topic_key: 'k3004', number: 3004, title: '六号' },
    { topic_key: 'k3005', number: 3005, title: '第七条超出上限应截断' },
  ]);
  assert.ok(cleaned);
  assert.equal(cleaned.length, 6, 'source_topics 最多保留 6 条');
  assert.deepEqual(cleaned[0], {
    topic_key: 'k2594',
    number: 2594,
    title: '前端链接化',
    custody: 'delegated',
    auto_linked: true,
  });
  assert.equal('extra_leak' in cleaned[0], false, '未知字段必须被白名单剥离');
  assert.deepEqual(cleaned[1], {
    topic_key: 'k1402',
    number: 1402,
    title: '更早历史话题',
    inferred: true,
  });
  assert.equal(Shapes.questionSourcesOf([]), undefined);
  assert.equal(Shapes.questionSourcesOf('invalid'), undefined);
});

test('4. Md.tsx：纯 T 号行内代码与老话题号均转芯片，代码块与带后缀标识符不误伤，链接内不二次嵌套', () => {
  const mdSrc = readCv('Md.tsx');
  assert.match(mdSrc, /matchInlineCodeTopic/u, 'Md.tsx 须接入 matchInlineCodeTopic 识别纯 T 号行内代码');
  assert.match(mdSrc, /COVEY_TOPIC_CODE_SCHEME/u, 'Md.tsx 须用 covey-topic-code 协议标记纯 T 号行内代码');
  assert.match(mdSrc, /COVEY_TOPIC_NUM_SCHEME/u, 'Md.tsx 须把未命中近期快照的老话题号转为 covey-topic-num');
  assert.match(mdSrc, /<TopicChip\b/u, 'Md.tsx 须使用统一 TopicChip 渲染话题芯片');
  // 校验即使近期索引为空（byNumber.size === 0）也会运行 linkify 处理老话题号
  assert.doesNotMatch(mdSrc, /byNumber\.size\s*>\s*0\s*&&\s*!disableTopicLinks/u, '不得在 byNumber 为空时跳过 linkify');
  assert.match(mdSrc, /const SKIP:\s*readonly string\[\]\s*=\s*\['code',\s*'link',\s*'linkReference',\s*'definition',\s*'html'\]/u, '须跳过围栏代码块、已有链接与定义节点，避免误伤或 <a> 嵌套 <a>');
});

test('5. 全组件 TypeScript AST 结构守卫：零 <button> 嵌套链接芯片、零 <a> 嵌套 <a>、零死文本缺陷', () => {
  const FILES = [
    'TopicChip.tsx',
    'TopicByNumberPage.tsx',
    'Md.tsx',
    'RichBody.tsx',
    'UiBlock.tsx',
    'TurnImages.tsx',
    'SandboxCanvas.tsx',
    'Question.tsx',
    'QuestionDecisionPack.tsx',
    'QuestionSamples.tsx',
    'ActRow.tsx',
    'BriefDeliverables.tsx',
    'BriefLines.tsx',
    'ProjectBriefOne.tsx',
    'ProjectReport.tsx',
    'ProjectsPage.tsx',
    'GlobalNoteRail.tsx',
    'AnswerFoot.tsx',
    'chatTurn.tsx',
    'turnBits.tsx',
    'CollabBits.tsx',
    'TopicOverview.tsx',
    'TopicAutoWakeBar.tsx',
    'Waterfall.tsx',
    'LaterBits.tsx',
    'Board.tsx',
    'Tidy.tsx',
    'OwnerSendCard.tsx',
    'ProjectMemory.tsx',
    'MemoryPanel.tsx',
    'EnvCard.tsx',
    'MemoryCenter.tsx',
    'MainMemory.tsx',
    'TopicPage.tsx',
    'ForwardLeadModal.tsx',
    'NewTopic.tsx',
  ];

  const INTERACTIVE_TAGS = new Set(['a', 'Link', 'TopicChip', 'TopicText']);
  const violations = [];

  for (const file of FILES) {
    const src = readCv(file);
    const sf = ts.createSourceFile(file, src, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
    const tagOf = (node) => {
      if (ts.isJsxElement(node)) return node.openingElement.tagName.getText(sf);
      if (ts.isJsxSelfClosingElement(node)) return node.tagName.getText(sf);
      return '';
    };
    const walk = (node, ancestors) => {
      const tag = tagOf(node);
      if (tag) {
        if (INTERACTIVE_TAGS.has(tag)) {
          if (ancestors.includes('button')) {
            const { line } = sf.getLineAndCharacterOfPosition(node.getStart(sf));
            violations.push(`${file}:${line + 1} <${tag}> 嵌套在 <button> 内`);
          }
          if (ancestors.includes('a') || ancestors.includes('Link')) {
            const { line } = sf.getLineAndCharacterOfPosition(node.getStart(sf));
            violations.push(`${file}:${line + 1} <${tag}> 嵌套在 <a>/<Link> 内`);
          }
        }
        const nextAnc = [...ancestors, tag];
        ts.forEachChild(node, (c) => walk(c, nextAnc));
        return;
      }
      ts.forEachChild(node, (c) => walk(c, ancestors));
    };
    walk(sf, []);
  }

  assert.deepEqual(violations, [], `发现非法交互元素嵌套：\n${violations.join('\n')}`);

  // 专项三处已有 topic_key 却画成死文本的缺陷须已修复
  const briefDeliv = readCv('BriefDeliverables.tsx');
  assert.match(briefDeliv, /<TopicChip\b[^>]*number=\{f\.topic_number\}/u);
  const briefLines = readCv('BriefLines.tsx');
  assert.match(briefLines, /<TopicChip\b/u);
  assert.doesNotMatch(briefLines, /role="button"\s+tabIndex=\{0\}/u, 'BriefLines 须移除整行 role="button" 改用独立折叠按钮');
  const report = readCv('ProjectReport.tsx');
  assert.doesNotMatch(report, /<a\s+className="rtl-nm"\s+role="button"/u, 'ProjectReport LaneRow 须用真实 <Link>');

  // Board.tsx RunRow / ResultRow 须已移除外层 role="link" 改用真实标题 <Link> + <TopicChip>
  const board = readCv('Board.tsx');
  assert.doesNotMatch(board, /className="nb-row[^"]*"[^>]*role="link"/u, 'Board.tsx 行容器不得再用 role="link" 包住内部芯片链接');
  assert.match(board, /<TopicChip\b/u);

  // Question.tsx 须呈现 v115 整卡背景 summary 与多来源 source_topics + source_topics_omitted
  const qSrc = readCv('Question.tsx');
  assert.match(qSrc, /question\.summary/u, 'Question.tsx 须渲染整卡总背景 summary');
  assert.match(qSrc, /question\.source_topics/u, 'Question.tsx 须渲染多来源芯片 source_topics');
  assert.match(qSrc, /source_topics_omitted/u, 'Question.tsx 须展示省略来源计数');
});

test('6. topic-chip.css：全部规则进 @layer ui/@layer phone，零未进层规则且零裸十六进制色值', () => {
  const css = readCv('topic-chip.css');
  const root = postcss.parse(css);
  const unlayered = [];
  root.nodes.forEach((node) => {
    if (node.type === 'comment') return;
    if (node.type === 'atrule' && node.name === 'layer') {
      assert.ok(['ui', 'phone'].includes(node.params.trim()), `仅允许 ui/phone 层，实际：${node.params}`);
      return;
    }
    unlayered.push(node.toString().slice(0, 80));
  });
  assert.deepEqual(unlayered, [], `发现未进层规则：${unlayered.join('; ')}`);
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'topic-chip.css 不得包含裸十六进制色值，须全部用 tokens.css 令牌');
  assert.doesNotMatch(css, /\.t-chip-dot\b/u, 'T 号芯片不再内嵌哈希色圆点，避免与相邻状态点冲突');
  assert.doesNotMatch(readCv('TopicChip.tsx'), /t-chip-dot/u, 'TopicChip.tsx 不得再渲染哈希色圆点');
});
