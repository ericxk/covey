// 网页问题卡原生样张与紧凑决策包回归单测（数据约定 v111）：
// 覆盖服务端 workbench.shapes.ts 严格白名单整形、前端 questionDecision.ts 门控与链接校验、
// 组件接线与安全外链/降级开关守卫，以及 question-decision.css @layer 与零裸十六进制色值守卫。
// 跑：npm run test:question-decision-samples
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import * as Shapes from '../server/modules/workbench/workbench.shapes.ts';
import * as QD from '../client/src/cv/questionDecision.ts';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = join(HERE, '..', '..');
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

  // 一档高危 deploy 与普通追问 other 没写代价时不带决策包，背景、依据和方案链接一律剥离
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
  assert.equal(pack.expanded_background, undefined);

  // 单源展开契约：前端不再自己剥链接猜背景，仅按后端 expanded_background 透传与去重
  const multiPack = QD.visibleDecisionPack({
    id: 'q-multi',
    kind: 'decision',
    question: '保留多行背景？',
    decision_pack: {
      background: '第一行现状\n第二行对比',
      expanded_background: '第一行现状\n第二行对比\n第三行风险',
    },
    options: [{ label: 'A' }],
  });
  assert.equal(multiPack?.background, '第一行现状\n第二行对比');
  assert.equal(multiPack?.expanded_background, '第一行现状\n第二行对比\n第三行风险');
  // expanded_background 与 background 相同时自动剥离，绝不出多余展开按钮
  const sameExpPack = QD.visibleDecisionPack({
    id: 'q-same',
    kind: 'decision',
    question: '同文不展开？',
    decision_pack: { background: '同样内容', expanded_background: '同样内容' },
    options: [{ label: 'A' }],
  });
  assert.equal(sameExpPack?.expanded_background, undefined);
  assert.equal('extraContextForPack' in QD, false, 'P1-b/c：前端不再自行剥链接比对 context');
  assert.equal('expandedBackgroundForPack' in QD, false, 'P1-b/c：前端不再自行拼接展开文本');
  assert.equal('shouldHideLegacyContext' in QD, false, '单次调用短助手应已内联到 Question.tsx');
  assert.equal('packHasMobileOverflow' in QD, false, '应去掉字数猜测，改由 DOM 实测溢出');

  // P2-5：服务端超长字段截断补省略号并保留背景与展开正文内部换行
  const clipped = Shapes.questionDecisionPackOf({
    background: `第一行\n${'甲'.repeat(300)}`,
    expanded_background: `第一行\n${'甲'.repeat(2100)}`,
    evidence: '乙'.repeat(400),
  }, 'decision');
  assert.ok(clipped?.background?.endsWith('…'));
  assert.ok(clipped?.background?.includes('\n'));
  assert.ok(clipped?.expanded_background?.endsWith('…'));
  assert.ok(clipped?.expanded_background?.includes('\n'));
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

test('不选推荐的代价：各类题都和飞书卡片显示同一句（Python 投影 → 服务端整形 → 前端），其他字段照旧只给决策题', () => {
  const pyScript = `
import json
from covey.cards import question_cards
from covey.core import ask_kinds
from covey.app.web import web_pairing

PHONE, REDO = "手机入口会跟着往后推", "不选的话要返工一次"
cases = [
    ("只写在 cost", {"cost": PHONE}, "改动小"),
    ("只写在决策包", {"decision_pack": {"cost": PHONE}}, "改动小"),
    ("决策包里太短，外层写全", {"cost": PHONE, "decision_pack": {"cost": "低"}}, "改动小"),
    ("cost 太短，说明写全", {"cost": "低"}, REDO),
    ("哪都没写", {}, "改动小"),
]
out = []
for name, fields, description in cases:
    for kind in ask_kinds.QUESTION_KINDS:
        q = {"id": "q1", "kind": kind, "question": "按哪种做？", "evidence": "实测 3 次", **fields,
             "options": [{"label": "甲（推荐）", "description": description}, {"label": "乙"}]}
        row = {"status": "pending", "topic_id": "t", "question_message_id": "om_q", "created_at": "2026-12-12T08:15:00Z", "questions": [q]}
        block, _ = question_cards._question_context_block(q)
        card = [line.rsplit(">", 1)[-1] for line in (block or {}).get("content", "").splitlines() if "不选代价" in line]
        out.append({"name": name, "kind": kind, "card": card[0] if card else "", "item": web_pairing.question(row, "t", 0)["questions"][0]})
print(json.dumps(out, ensure_ascii=False))
`;
  const cases = JSON.parse(execFileSync('python3', ['-B', '-c', pyScript], { cwd: REPO_ROOT, encoding: 'utf8' }));
  assert.equal(cases.length, 45);
  for (const { name, kind, card, item } of cases) {
    const where = `${name} / ${kind}`;
    const [shaped] = Shapes.questionItemsOf([item]);
    const pack = QD.visibleDecisionPack(shaped);
    assert.equal(pack?.cost ?? '', card, `网页和飞书的代价要一样：${where}`);
    const whole = kind === 'decision' || kind === 'owner_asked';
    assert.equal(pack?.evidence, whole ? '实测 3 次' : undefined, where);
    if (!whole) assert.deepEqual(pack, card ? { cost: card } : null, where);
    if (name.startsWith('只写在') || name.startsWith('决策包')) assert.equal(card, '手机入口会跟着往后推', where);
  }

  // 后端多给了也不放行：服务端和前端各自只留代价
  const extra = { background: '背景', evidence: '依据', cost: '手机入口会跟着往后推', plan_url: 'https://docs.example.com/docx/1' };
  for (const kind of ['deploy', 'other', undefined]) {
    assert.deepEqual(Shapes.questionDecisionPackOf(extra, kind), { cost: extra.cost });
    assert.deepEqual(QD.visibleDecisionPack({ id: 'q', kind, question: '？', options: [], decision_pack: extra }), { cost: extra.cost });
  }
});

test('端到端 55+3 条真实边界用例（Python decision_pack → 服务端 questionItemsOf → 前端 visibleDecisionPack）：0 重复、0 多余展开', () => {
  const pyScript = `
import json
from covey.core import decision_pack
from covey.app.web import web_images
from covey.app.web.web_pairing import web_question_context

U = "https://x.feishu.cn/docx/abc"
para = "现状：登录页首屏 2.8 秒，主要耗在三个串行接口。方案 A 把三个接口合并成一个聚合接口，预计降到 1.1 秒；方案 B 只做前端并发请求，预计 1.6 秒，改动小但后端压力不变。"
cases = [
    ("url_in_parens_mid", {"context": f"先看方案（{U}）后定"}),
    ("url_in_parens_end_period", {"context": f"详见方案（{U}）。"}),
    ("url_tail_colon", {"context": f"方案文档：{U}"}),
    ("explicit_bg_diff_ctx", {"context": "上下文里有独立的一段重要信息 X", "decision_pack": {"background": "一句话背景"}}),
    ("explicit_url_ctx_has_url_mid", {"context": f"看 {U} 里的结论", "decision_pack": {"plan_url": U}}),
    ("long_ctx", {"context": "甲" * 300}),
    ("multiline_ctx", {"context": "第一段。\\n\\n第二段：要点一\\n- 要点二"}),
    ("two_urls", {"context": "A https://a.feishu.cn/docx/1 B https://b.feishu.cn/docx/2"}),
    ("multiline_crlf_indent", {"context": "现状：\\r\\n  - 慢 3 倍\\r\\n\\r\\n\\r\\n  - 内存涨 2G\\r\\n结论：先回滚"}),
    ("paren_url_then_newline", {"context": f"方案（{U}）\\n第二行说明"}),
    ("explicit_bg_diff_multiline_ctx", {"context": "上下文第一行\\n上下文第二行", "decision_pack": {"background": "显式背景一句"}}),
    ("ctx_is_prefix_of_bg", {"context": "现状：A 接口慢。", "decision_pack": {"background": "现状：A 接口慢。原因是 B 缓存失效，影响 C 页面。"}}),
    ("bg_is_prefix_of_ctx", {"context": "现状：A 接口慢。原因是 B 缓存失效。", "decision_pack": {"background": "现状：A 接口慢。"}}),
    ("toplevel_bg_diff_ctx", {"context": "上下文另一段", "background": "顶层背景字段"}),
    ("long_multiline_ctx", {"context": "第一行说明\\n" + "乙" * 300 + "\\n最后一行"}),
    ("long_ctx_url_at_start", {"context": f"方案 {U} 。" + "丙" * 300}),
    ("long_ctx_paren_url_mid", {"context": "丁" * 100 + f"（{U}）" + "戊" * 200}),
    ("fullwidth_space", {"context": "第一点\\u3000第二点\\u3000第三点"}),
    ("nbsp", {"context": "版本\\u00a0A\\u00a0更快"}),
    ("tab_multi_space", {"context": "列一\\t\\t列二    列三"}),
    ("explicit_bg_eq_ctx_minus_url", {"context": f"先看方案（{U}）后定", "decision_pack": {"background": "先看方案 后定"}}),
    ("long_explicit_bg_diff_ctx", {"context": "上下文补充说明", "decision_pack": {"background": "己" * 300}}),
    ("long_explicit_bg_ctx_contains", {"context": "庚" * 300 + "尾巴", "decision_pack": {"background": "庚" * 300}}),
    ("ctx_has_url_explicit_url_other", {"context": f"参考 {U} 的第 3 节", "decision_pack": {"plan_url": "https://y.feishu.cn/docx/zzz"}}),
    ("half_width_paren_url", {"context": f"see plan ({U}) then decide"}),
    ("url_line_alone", {"context": f"第一行\\n{U}\\n第三行"}),
    ("long_ctx_doc_link_first_line", {"context": f"方案文档：{U}\\n{para}\\n{para}\\n{para}"}),
    ("long_ctx_link_mid_sentence", {"context": f"{para}详见（{U}）。{para}{para}"}),
    ("crlf_indent_multiline", {"context": "现状：\\r\\n  - 慢 3 倍\\r\\n\\r\\n\\r\\n  - 内存涨 2G\\r\\n结论：先观察"}),
    ("long_ctx_paren_url_wrap", {"context": f"{para}（{U}）{para}{para}"}),
    ("long_ctx_fullwidth_nbsp", {"context": ("第一点\\u3000说明\\u00a0补充。" * 30)}),
    ("ctx_prefix_of_explicit_bg_long", {"context": para, "decision_pack": {"background": para + "另外补充：回滚预案已演练。"}}),
    ("explicit_url_ctx_same_url_long", {"context": f"方案文档：{U}\\n{para}{para}", "decision_pack": {"plan_url": U}}),
    ("explicit_url_ctx_same_url_short", {"context": f"方案文档：{U}\\n现状说明", "decision_pack": {"plan_url": U}}),
    ("explicit_url_ctx_same_url_mid", {"context": f"先看（{U}）再定", "decision_pack": {"plan_url": U}}),
    ("same_url_twice", {"context": f"方案：{U}\\n复盘见同一文档 {U} 第 2 节"}),
    ("same_url_twice_explicit", {"context": f"方案：{U}\\n复盘见同一文档 {U} 第 2 节", "decision_pack": {"plan_url": U}}),
    ("same_url_twice_long", {"context": f"方案：{U}\\n{para}{para}复盘见 {U}"}),
    ("url_comma_cn", {"context": f"方案见 {U}，请先看第 2 节"}),
    ("url_period_cn_end", {"context": f"方案见 {U}。"}),
    ("url_period_cn_mid", {"context": f"方案见 {U}。第二句"}),
    ("url_dunhao", {"context": f"方案见 {U}、评审记录另附"}),
    ("url_colon_cn", {"context": f"方案 {U}：重点看第 2 节"}),
    ("url_semicolon_ascii", {"context": f"方案见 {U}; 第二句"}),
    ("url_dot_ascii_end", {"context": f"方案见 {U}."}),
    ("url_quote_cn", {"context": f"“{U}”是方案文档"}),
    ("url_ellipsis", {"context": f"方案见 {U}……后续补充"}),
    ("url_dash_cn", {"context": f"方案 {U}——主文档"}),
    ("url_zwsp", {"context": f"方案见 {U}\\u200b第二句"}),
    ("url_comma_cn_long", {"context": f"方案见 {U}，{para}{para}"}),
    ("url_period_cn_long", {"context": f"{para}方案见 {U}。{para}"}),
    ("list_indent", {"context": "现状：\\n  1. 接口慢\\n    - 子项 A\\n    - 子项 B\\n  2. 内存涨"}),
    ("list_indent_tab", {"context": "对比：\\n\\t- A 快\\n\\t\\t- 但贵\\n\\t- B 慢"}),
    ("list_indent_with_url", {"context": f"现状：\\n  - 方案见 {U}\\n  - 内存涨 2G"}),
    ("list_indent_long", {"context": "现状：\\n" + "\\n".join(f"  - 第 {i} 项：" + "说明" * 10 for i in range(12))}),
    ("explicit_url_ctx_same_url_over_240", {"context": f"方案文档：{U}\\n{para}{para}{para}", "decision_pack": {"plan_url": U}}),
    ("long_explicit_bg_only", {"decision_pack": {"background": "辛" * 280}}),
    ("explicit_url_and_bg_eq_ctx", {"context": f"先看方案（{U}）后定", "decision_pack": {"plan_url": U, "background": "先看方案 后定"}}),
]
out = []
for name, extra in cases:
    q = {"kind": "decision", "question": "q", "options": [{"label": "A"}, {"label": "B"}], **extra}
    pack = decision_pack.extract(q, scrub=web_images.scrub)
    out.append({
        "name": name,
        "item": {"id": "q1", "kind": "decision", "question": "q", "context": web_question_context(q), "options": [],
                 **({"decision_pack": pack} if pack else {})},
    })
print(json.dumps(out, ensure_ascii=False))
`;
  const raw = execFileSync('python3', ['-B', '-c', pyScript], { cwd: REPO_ROOT, encoding: 'utf8' });
  const cases = JSON.parse(raw);
  assert.equal(cases.length, 58);

  const PUNCT = /(?:[\s（(）):：，。；;、“”「」…—·.,]|\u200b|\u200c|\u200d|\ufeff)/gu;
  const squash = (s) => (s ?? '').replace(PUNCT, '');
  const noUrl = (s, u) => (u ? (s ?? '').split(u).join('') : (s ?? ''));
  const count = (hay, needle) => {
    if (!needle) return 0;
    let n = 0;
    let i = hay.indexOf(needle);
    while (i >= 0) {
      n += 1;
      i = hay.indexOf(needle, i + 1);
    }
    return n;
  };

  let eligibleCount = 0;
  for (const { name, item: rawItem } of cases) {
    const [shaped] = Shapes.questionItemsOf([rawItem]);
    const pack = QD.visibleDecisionPack(shaped);
    if (!pack) {
      assert.equal(name, 'multiline_crlf_indent', `${name} unexpectedly dropped pack`);
      continue;
    }
    eligibleCount += 1;
    const collapsed = pack.background ?? '';
    const expanded = pack.expanded_background ?? '';
    const shown = expanded || collapsed;
    const url = pack.plan_url ?? '';
    const ctx = shaped.context ?? '';
    const ctxSq = squash(noUrl(ctx, url));
    const bgSq = squash(noUrl(collapsed, url)).replace(/…$/u, '');
    const shownSq = squash(noUrl(shown, url));

    if (expanded) {
      assert.notEqual(squash(expanded), squash(collapsed), `${name}: 多余展开按钮（展开前后相同）`);
      const probe = bgSq.slice(0, 12);
      if (new Set([...probe]).size >= 2 && probe.length >= 2) {
        assert.ok(
          count(shownSq, probe) <= Math.max(1, count(ctxSq, probe)),
          `${name}: 展开后背景重复`,
        );
      }
      if (ctxSq.includes(bgSq)) {
        assert.ok(shownSq.length <= ctxSq.length + 2, `${name}: 展开文本多出重复内容`);
      }
    }
    if (ctx) assert.ok(shownSq.includes(ctxSq), `${name}: context 正文未完整可见`);
    if (collapsed) assert.ok(shownSq.includes(bgSq) || squash(shown).includes(bgSq), `${name}: 显式背景在展开后丢失`);
    if (ctx.includes('\n')) assert.ok(shown.includes('\n'), `${name}: 换行丢失`);
  }
  assert.equal(eligibleCount, 57);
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
  assert.match(packSrc, /pack\.expanded_background/u, 'P1-b/c：直接消费后端 expanded_background 单一来源');
  assert.doesNotMatch(packSrc, /extraContextForPack|expandedBackgroundForPack/u, 'P1-b/c：不再在组件内猜背景重复');
  assert.match(packSrc, /is-expand-only/u, 'P2-8：无方案链接仅展开按钮时走紧凑底栏样式');
  assert.doesNotMatch(packSrc, /:\s*<span\s*\/>/u, 'P2-8：不再留空占位 span 撑开底栏');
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
  assert.match(cssText, /\.q-dpack-foot\.is-expand-only/u, 'P2-8：无方案链接仅展开按钮时收紧底栏间距');
  assert.match(
    cssText,
    /@layer\s+phone[\s\S]*?\.q-dpack-foot\.is-expand-only\s*\{[^}]*margin-top:\s*-4px;/u,
    'P2-3：手机端仅展开按钮底栏顶部外边距与 gap 精确相切（-4px），不压住最后一行正文',
  );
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
