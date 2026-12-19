// 网页问题卡原生样张与紧凑决策包回归单测（数据约定 v111）：
// 覆盖服务端 workbench.shapes.ts 严格白名单整形、前端 questionDecision.ts 门控与链接校验、
// 组件接线与安全外链/降级开关守卫，以及 question-decision.css @layer 与零裸十六进制色值守卫。
// 跑：npm run test:question-decision-samples
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import * as Shapes from '../server/modules/workbench/workbench.shapes.ts';
import * as QD from '../client/src/cv/questionDecision.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = join(HERE, '..', 'client', 'src');
const readSrc = (...parts) => readFileSync(join(SRC, ...parts), 'utf8');

test('前后端方案链接校验：仅放行合规 https:// 域名，拦截脚本协议、本地回环、IP 与畸形字符', () => {
  const good = 'https://docs.example.com/docx/X6iEdu9nJofjmAx2EKkc8yzEnpb';
  assert.equal(Shapes.safeHttpsPlanUrl(good), good);
  assert.equal(QD.safePlanUrl(good), good);

  for (const bad of [
    '',
    'http://docs.example.com/docx/1',
    'javascript:alert(1)',
    'data:text/html,<b>x</b>',
    'file:///etc/passwd',
    'https://localhost/doc',
    'https://127.0.0.1/doc',
    'https://user:pass@example.com/doc',
    'https://docs.example.com:8443/doc',
    'https://docs.example.com/bad space',
    'https://docs.example.com/"quote"',
  ]) {
    assert.equal(Shapes.safeHttpsPlanUrl(bad), undefined, `server should reject ${bad}`);
    assert.equal(QD.safePlanUrl(bad), '', `client should reject ${bad}`);
  }
});

test('服务端 questionItemsOf：严格门控决策包范围并清洗样张非法字段与本机路径', () => {
  const imgId = '0123456789abcdef0123456789abcdef';
  const shaped = Shapes.questionItemsOf([
    {
      id: 'q-dec',
      kind: 'decision',
      header: '视觉样张',
      question: '选哪一版网页样张排布？',
      context: '用于消除回跳飞书',
      must_owner: false,
      decision_pack: {
        background: '近 7 天决策题占 27.7%',
        evidence: '等待 P90 达 38 分钟',
        cost: '不选方案 A 对比需反复翻屏',
        plan_url: 'https://docs.example.com/docx/Plan1',
        plan_title: '网页样张方案',
      },
      options: [
        {
          label: '方案 A（推荐）',
          description: '并排网格',
          sample: {
            kind: 'image',
            image_id: imgId.toUpperCase(),
            w: 960,
            h: 600,
            name: 'variant-a.png',
            caption: '浅色 1440',
            source: 'local',
            path: '/should/never/pass/through.png',
            cache: 'secret/cache.png',
          },
        },
        {
          label: '方案 B',
          sample: {
            kind: 'image',
            image_id: '../../../etc/passwd',
            note: '同步失败',
          },
        },
        {
          label: '方案 C',
          sample: {
            kind: 'card',
            title: '卡片标题',
            lines: ['第一行预览', '第二行预览'],
            elements_count: 6,
          },
        },
      ],
    },
    {
      id: 'q-deploy',
      kind: 'deploy',
      question: '是否部署线上服务？',
      must_owner: true,
      decision_pack: {
        background: '不应在一档确认卡出现',
        evidence: '不应出现',
        plan_url: 'https://docs.example.com/docx/ShouldDrop',
      },
      options: [{ label: '确认部署' }, { label: '取消' }],
    },
    {
      id: 'q-other',
      kind: 'other',
      question: '要不要顺手改下文案？',
      decision_pack: { background: '简单追问不展示决策包' },
      options: [{ label: '好' }],
    },
  ]);

  assert.equal(shaped.length, 3);
  // decision 题完整保留决策包与清洗后的样张（无 path / cache 泄露，非法 image_id 被剔除）
  assert.equal(shaped[0].kind, 'decision');
  assert.equal(shaped[0].decision_pack?.plan_url, 'https://docs.example.com/docx/Plan1');
  assert.deepEqual(shaped[0].options[0].sample, {
    kind: 'image',
    image_id: imgId,
    w: 960,
    h: 600,
    name: 'variant-a.png',
    caption: '浅色 1440',
    source: 'local',
  });
  assert.equal(shaped[0].options[1].sample?.image_id, undefined);
  assert.equal(shaped[0].options[1].sample?.note, '同步失败');
  assert.equal(shaped[0].options[2].sample?.kind, 'card');
  assert.equal(shaped[0].options[2].sample?.title, '卡片标题');

  // 一档高危 deploy 与普通追问 other 一律剥离 decision_pack
  assert.equal(shaped[1].kind, 'deploy');
  assert.equal(shaped[1].decision_pack, undefined);
  assert.equal(shaped[2].kind, 'other');
  assert.equal(shaped[2].decision_pack, undefined);
});

test('前端 questionDecision.ts：仅 decision / owner_asked 显示决策包，并生成无重灯箱画廊', () => {
  const decisionItem = {
    id: 'q1',
    kind: 'decision',
    question: '选哪版？',
    context: '背景 A https://docs.example.com/docx/Plan1',
    decision_pack: {
      background: '背景 A',
      evidence: '实测省 60% 时间',
      plan_url: 'https://docs.example.com/docx/Plan1',
    },
    options: [
      { label: '方案 A（推荐）', sample: { kind: 'image', image_id: 'a'.repeat(32), w: 960, h: 600, caption: '网格' } },
      { label: '方案 B', sample: { kind: 'image', pending: true } },
      { label: '方案 C', sample: { kind: 'image', image_id: 'b'.repeat(32), w: 960, h: 600, source: 'device' } },
    ],
  };

  const pack = QD.visibleDecisionPack(decisionItem);
  assert.ok(pack);
  assert.equal(pack.evidence, '实测省 60% 时间');
  assert.equal(QD.shouldHideLegacyContext(decisionItem, pack), true);
  assert.equal(QD.extraContextForPack(decisionItem, pack), '');

  // 一档确认卡与 owner_asked 对比
  assert.equal(QD.visibleDecisionPack({ ...decisionItem, kind: 'delete' }), null);
  assert.equal(QD.visibleDecisionPack({ ...decisionItem, kind: 'other' }), null);
  assert.ok(QD.visibleDecisionPack({ ...decisionItem, kind: 'owner_asked' }));

  const gallery = QD.collectSampleGallery(decisionItem);
  assert.equal(gallery.entries.length, 3);
  assert.equal(gallery.lightboxImages.length, 2);
  assert.equal(gallery.entries[0].galleryIndex, 0);
  assert.equal(gallery.entries[1].galleryIndex, -1);
  assert.equal(gallery.entries[2].galleryIndex, 1);
});

test('组件接线与安全外链/降级开关守卫', () => {
  const questionSrc = readSrc('cv', 'Question.tsx');
  assert.match(questionSrc, /<QuestionDecisionPack\b/u);
  assert.match(questionSrc, /<QuestionSamples\b/u);
  assert.match(questionSrc, /import '\.\/question-decision\.css';/u);

  const packSrc = readSrc('cv', 'QuestionDecisionPack.tsx');
  assert.match(packSrc, /target="_blank"\s+rel="noopener noreferrer"/u, '方案链接必须安全新标签页打开');
  assert.match(packSrc, /data-testid="question-decision-pack"/u);
  assert.match(packSrc, /data-testid="question-plan-link"/u);

  const samplesSrc = readSrc('cv', 'QuestionSamples.tsx');
  assert.match(samplesSrc, /data-testid="question-samples-toggle"/u, '必须提供前端一键退回纯文字/链接的降级开关');
  assert.match(samplesSrc, /data-testid="question-samples-fallback"/u);
  assert.match(samplesSrc, /<Lightbox\b/u, '点图放大必须复用受鉴权 Lightbox 灯箱组件');
  assert.doesNotMatch(samplesSrc, /<img[^>]+src=\{?['"`]\/api\/images/u, '严禁直接用 <img src="/api/images/..."> 绕过 CSRF blob 池');
});

test('question-decision.css 守卫：全部进 @layer ui/phone、零裸十六进制色值、手机触控热区 >= var(--hit)', () => {
  const cssText = readSrc('cv', 'question-decision.css');
  assert.doesNotMatch(cssText, /#[0-9a-fA-F]{3,8}\b/u, '禁止在样式中写裸十六进制色值，必须全部走设计令牌');

  const root = postcss.parse(cssText);
  const topNodes = root.nodes.filter((n) => n.type !== 'comment');
  assert.ok(topNodes.length >= 2, '应包含 @layer ui 与 @layer phone');
  for (const node of topNodes) {
    assert.equal(node.type, 'atrule', `顶层不得出现未进层规则：${node.toString().slice(0, 60)}`);
    assert.equal(node.name, 'layer');
    assert.ok(['ui', 'desktop', 'phone', 'state'].includes(node.params.trim()));
  }

  let hasMobileHit = false;
  root.walkAtRules('layer', (layer) => {
    if (layer.params.trim() !== 'phone') return;
    layer.walkDecls('min-height', (decl) => {
      if (decl.value.trim() === 'var(--hit)') hasMobileHit = true;
    });
  });
  assert.equal(hasMobileHit, true, '手机层按钮/链接必须使用 min-height: var(--hit) 保证 44px 触控热区');
});
