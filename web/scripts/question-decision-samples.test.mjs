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

test('前后端方案链接校验：与后端 daily_briefing.PLAN_URL 同口径，拦截非规范 IP、*.localhost 与非法字符', () => {
  for (const good of [
    'https://docs.example.com/docx/X6iEdu9nJofjmAx2EKkc8yzEnpb',
    'https://docs.example.com?tab=1',
    'https://docs.example.com#sec',
    'https://docs.example.com/path/a_b-c.d~1?k=v&x=%20#top',
  ]) {
    assert.equal(Shapes.safeHttpsPlanUrl(good), good, `server should allow ${good}`);
    assert.equal(QD.safePlanUrl(good), good, `client should allow ${good}`);
  }

  for (const bad of [
    '',
    'http://docs.example.com/docx/1',
    'javascript:alert(1)',
    'data:text/html,<b>x</b>',
    'file:///etc/passwd',
    'https://localhost/doc',
    'https://sub.localhost/doc',
    'https://localhost.localdomain/doc',
    'https://127.0.0.1/doc',
    'https://127.1/doc',
    'https://10.0.1/doc',
    'https://0x7f.1/doc',
    'https://0177.0.0.1/doc',
    'https://a.0x/x',
    'https://user:pass@example.com/doc',
    'https://docs.example.com:8443/doc',
    'https://docs.example.com/bad space',
    'https://docs.example.com/"quote"',
    'https://docs.example.com/a;b',
    'https://docs.example.com/a@b',
    'https://docs.example.com/a%ZZ',
    'https://docs.example.com/{brace}',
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
  assert.equal(QD.extraContextForPack(decisionItem, pack), '');

  // P1-6 & P1-1′ & P2-15：多行背景保留换行，Unicode 空白、前缀覆盖与含首行/句中方案链接的截断展开均不重复
  const multiItem = {
    id: 'q-multi',
    kind: 'decision',
    question: '保留多行背景？',
    context: '第一行现状\n第二行对比\n第三行风险',
    decision_pack: { background: '第一行现状\n第二行对比\n第三行风险' },
    options: [{ label: 'A' }],
  };
  const multiPack = QD.visibleDecisionPack(multiItem);
  assert.equal(multiPack?.background, '第一行现状\n第二行对比\n第三行风险');
  assert.equal(QD.extraContextForPack(multiItem, multiPack), '');
  assert.equal(
    QD.extraContextForPack(multiItem, { background: '第一行现状 第二行对比 第三行风险' }),
    '第一行现状\n第二行对比\n第三行风险',
  );
  // 全角空格与不换行空格与后端 Python str.split() 同口径，不出多余展开按钮
  assert.equal(
    QD.extraContextForPack(
      { ...multiItem, context: '第一行\u3000现状\u00a0补充\n第二行' },
      { background: '第一行 现状 补充\n第二行' },
    ),
    '',
  );
  // 显式背景已包含 context 前缀时不出展开按钮
  assert.equal(
    QD.extraContextForPack(
      { ...multiItem, context: '核心背景摘要' },
      { background: '核心背景摘要，含完整细节补充' },
    ),
    '',
  );
  // 显式 plan_url 且 context 含同一链接时不出多余展开按钮（P2-15）
  assert.equal(
    QD.extraContextForPack(
      { ...multiItem, context: '方案文档：https://docs.example.com/docx/Plan1\n现状说明' },
      { background: '方案文档\n现状说明', plan_url: 'https://docs.example.com/docx/Plan1' },
    ),
    '',
  );
  // P1-1′：首行与句中带 plan_url 的超长 context 截断后展开全文不重复拼接背景
  const longBody = '现状：登录页需要直接看图比选，消除回跳飞书。'.repeat(12);
  const firstLineUrlCtx = `方案文档：https://docs.example.com/docx/Plan1\n${longBody}`;
  const midUrlCtx = `现状：登录页（见 https://docs.example.com/docx/Plan1）${longBody}`;
  for (const fullCtx of [firstLineUrlCtx, midUrlCtx]) {
    const truncatedBg = `${fullCtx.replace('https://docs.example.com/docx/Plan1', '').replace(/[：:（()）]/gu, ' ').replace(/\s+/gu, ' ').trim().slice(0, 120)}…`;
    const expanded = QD.expandedBackgroundForPack(
      { background: fullCtx.startsWith('方案文档') ? `方案文档\n${longBody.slice(0, 220)}…` : `现状：登录页 ${longBody.slice(0, 220)}…`, plan_url: 'https://docs.example.com/docx/Plan1' },
      fullCtx,
    );
    assert.equal(expanded, fullCtx.trim(), `expanded should not duplicate background (${truncatedBg.slice(0, 20)})`);
  }
  assert.equal(
    QD.expandedBackgroundForPack({ background: '简短摘要' }, '详细上下文说明'),
    '简短摘要\n\n详细上下文说明',
  );
  assert.equal('shouldHideLegacyContext' in QD, false, '单次调用短助手应已内联到 Question.tsx');
  assert.equal('packHasMobileOverflow' in QD, false, '应去掉字数猜测，改由 DOM 实测溢出');

  // P2-5：服务端超长字段截断补省略号并保留背景内部换行
  const clipped = Shapes.questionDecisionPackOf({
    background: `第一行\n${'甲'.repeat(300)}`,
    evidence: '乙'.repeat(400),
  }, 'decision');
  assert.ok(clipped?.background?.endsWith('…'));
  assert.ok(clipped?.background?.includes('\n'));
  assert.ok(clipped?.evidence?.endsWith('…'));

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
  assert.match(packSrc, /useLayoutEffect/u, 'P1-2′：需在布局后实测溢出');
  assert.match(packSrc, /ResizeObserver/u, 'P1-2′：视口变化需重新测溢出');
  assert.match(packSrc, /scrollHeight\s*>\s*node\.clientHeight/u, 'P1-2′：按真实 scrollHeight 判溢出');

  const samplesSrc = readSrc('cv', 'QuestionSamples.tsx');
  assert.match(samplesSrc, /data-testid="question-samples-toggle"/u, '必须提供前端一键退回纯文字/链接的降级开关');
  assert.match(samplesSrc, /data-testid="question-samples-fallback"/u);
  assert.match(samplesSrc, /<Lightbox\b/u, '点图放大必须复用受鉴权 Lightbox 灯箱组件');
  assert.doesNotMatch(samplesSrc, /<img[^>]+src=\{?['"`]\/api\/images/u, '严禁直接用 <img src="/api/images/..."> 绕过 CSRF blob 池');
  // P2-12/16：图片与降级提示不得误导用户跳去飞书查看
  assert.doesNotMatch(samplesSrc, /请在飞书查看|可在飞书查看/u);
  // P2-18：选项按钮固定「选这版：…」前缀，状态交给 aria-pressed
  assert.match(samplesSrc, /aria-label=\{`选这版：\$\{entry\.cleanLabel\}`\}/u);
  // P2-19：纯文字开关记住会话偏好且不在 setState updater 内写存储
  assert.match(samplesSrc, /sessionStorage/u);
  assert.doesNotMatch(samplesSrc, /setInlineOff\(\([^)]*\)\s*=>\s*\{[\s\S]*writeTextOnlyPref/u);
  // P2-22：设备同步标记移入卡片底栏而非压图左上角
  assert.match(samplesSrc, /q-smp-src-chip/u);
  assert.doesNotMatch(samplesSrc, /className="q-smp-src"/u);
  // P2-24：!readyId && sample.note 必须位于 gone 判断之前，不被 useImage(undefined) 吞掉
  assert.ok(
    samplesSrc.indexOf('if (!readyId && sample.note)') < samplesSrc.indexOf("if (sample.gone || got === 'gone')"),
    '无 image_id 的 note 分支应优先于 gone 判断',
  );
});

test('question-decision.css 守卫：全部进 @layer ui/phone、零裸十六进制色值、手机触控热区、13px 正文与舞台对齐', () => {
  const cssText = readSrc('cv', 'question-decision.css');
  assert.doesNotMatch(cssText, /#[0-9a-fA-F]{3,8}\b/u, '禁止在样式中写裸十六进制色值，必须全部走设计令牌');
  assert.match(cssText, /\.q-dpack-v[\s\S]*?font-size:\s*13px/u, 'P2-21：桌面决策包正文保持 13px 可读字号');
  assert.match(cssText, /white-space:\s*pre-wrap/u, '决策包正文必须保留多行换行');
  assert.match(cssText, /\.q-smp-fb-row\[data-selected="1"\]/u, '仅看文字降级态必须高亮已选行');
  assert.match(cssText, /\.q-smp-zoom[\s\S]*?var\(--ui-pri-bg\)[\s\S]*?var\(--ui-pri-fg\)/u, '放大角标需使用高对比令牌');
  assert.match(cssText, /\.q-smp-meta[\s\S]*?flex-wrap:\s*nowrap/u, 'P2-16：标题与推荐标签同行不挤到孤立二行');
  assert.doesNotMatch(cssText, /is-mobile-only/u, 'P1-2′：展开按钮由实测溢出决定，不再靠静态移动端显隐类');
  assert.match(cssText, /\.q-dpack-more[\s\S]*?min-width:\s*var\(--hit\)/u, '手机端展开/收起按钮宽高不得小于 var(--hit)');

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
