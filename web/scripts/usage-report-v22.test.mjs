import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

import { buildEffectiveV2View } from '../client/src/cv/usageReportV2.ts';
import { renderV2Motif } from '../client/src/cv/usageReportV2Motifs.ts';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(SCRIPT_DIR, '..');
const CORE_V2_DIR = path.resolve(WEB_DIR, '../covey/assets/usage_report/v2');
const WEB_V2_DIR = path.resolve(WEB_DIR, 'client/src/cv/usage-report/v2');
const TOP10_OBJECTS = ['m02', 'm03', 'm15', 'm16', 'm17', 'm18', 'm19', 'm23', 'm24', 'm26'];

function makeBaseView(period = 'weekly_7d', overrides = {}) {
  const isDaily = period === 'daily';
  const hourly = Array.from({ length: 24 }, (_, h) => (h >= 9 && h <= 18 ? 2.4 : h < 7 ? 1.5 : 0.8));
  const days = [
    { date: '2026-12-07', weekday: '周一', hours: 82.5, done: 476, peak: 12, weekend: false },
    { date: '2026-12-08', weekday: '周二', hours: 128.0, done: 561, peak: 15, weekend: false },
    { date: '2026-12-09', weekday: '周三', hours: 143.5, done: 709, peak: 18, weekend: false },
    { date: '2026-12-10', weekday: '周四', hours: 117.3, done: 595, peak: 20, weekend: false },
    { date: '2026-12-11', weekday: '周五', hours: 109.7, done: 536, peak: 16, weekend: false },
    { date: '2026-12-12', weekday: '周六', hours: 185.4, done: 869, peak: 19, weekend: true },
    { date: '2026-12-13', weekday: '周日', hours: 59.0, done: 365, peak: 13, weekend: true },
  ];
  const matrix = days.map((d, di) => Array.from({ length: 24 }, (_, h) => Number(((d.hours / 24) * (h === (di * 3) % 24 ? 2 : 0.9)).toFixed(2))));
  return {
    schema: 'v2.1',
    period,
    date_key: '2026-12-13',
    label: isDaily ? '日报 · 2026.12.13*' : '近 7 天周报 · 12.07–12.13*',
    since: isDaily ? '2026-12-13' : '2026-12-07',
    until: '2026-12-13',
    partial: true,
    cutoff: '12:35',
    status: 'live',
    owner: {
      name: '测试用户',
      seed: 'DEMO_SEED_998877',
      initials: 'TU',
      hidden: false,
      seal: { grid: ['10101', '01110', '11011', '01110', '10101'], shape: 'square' },
    },
    draw: { motif: 'm01', variant: 0, series: 'print', style: 'editorial' },
    hidden: [],
    no_interrupt: false,
    metrics: {
      days: isDaily ? 1 : 7,
      active_days: isDaily ? 1 : 7,
      hours: isDaily ? 59.0 : 825.3,
      workdays: isDaily ? 7.4 : 103.2,
      done: isDaily ? 365 : 4111,
      settled: isDaily ? 367 : 4162,
      created: isDaily ? 370 : 4200,
      stopped: isDaily ? 2 : 51,
      pass_rate: isDaily ? 0.9946 : 0.9877,
      peak: isDaily ? 13 : 20,
      peak_at: isDaily ? '00:41' : '周四 00:02',
      night_hours: isDaily ? 29.5 : 270.4,
      night_days: isDaily ? 1 : 7,
      questions: isDaily ? 15 : 254,
      ask_every: isDaily ? 24 : 16,
      streak: 58,
      longest_hours: 1.8,
      best_day: { date: '2026-12-12', weekday: '周六', hours: 185.4 },
      tools: [
        { name: 'Antigravity', hours: 515.8, share: 0.625 },
        { name: 'Claude Code', hours: 300.4, share: 0.364 },
      ],
      ...overrides.metrics,
    },
    series: {
      hourly,
      days,
      matrix,
      ...overrides.series,
    },
    copy: {
      poster: {
        id: 'p01',
        title: '多线并行的一周',
        sub: '这 7 天总计 817.2 小时，早上起来直接收成果。',
      },
      caption: { id: 's01', voice: '平实', text: '本周累计运行 825.3 小时。' },
    },
    ...overrides.root,
  };
}

function makeV22View(period = 'weekly_7d', overrides = {}) {
  const isDaily = period === 'daily';
  return makeBaseView(period, {
    ...overrides,
    metrics: {
      busy_hours: isDaily ? 18.4 : 151.6,
      parallel_avg: isDaily ? 7.7 : 5.5,
      over10_hours: isDaily ? 3.2 : 19.2,
      topics_active: isDaily ? 86 : 770,
      nonstop: isDaily
        ? { hours: 14.5, from: '08:12', to: '22:42', ongoing: false }
        : { hours: 47.5, from: '12-11 10:50', to: '12-13 10:18', ongoing: false },
      nonstop_record: { hours: 111.9, from: '11-25 10:08', to: '11-30 02:03' },
      owner_inputs: isDaily ? 47 : 966,
      minutes_per_input: isDaily ? 79.6 : 51.5,
      rounds_per_input: isDaily ? 8.4 : 4.4,
      sleep: { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 36.1, done: 134, topics: 38 },
      sleeps: [
        { date: '2026-12-07', from: '01:20', to: '08:10', away_hours: 6.8, ai_hours: 21.4, done: 42, topics: 14 },
        { date: '2026-12-08', from: '01:50', to: '08:20', away_hours: 6.5, ai_hours: 28.6, done: 58, topics: 19 },
        { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 36.1, done: 134, topics: 38 },
      ],
      pass_streak: { current: 293, best_in_period: 663, record: 940, record_at: '12-08 17:25' },
      delegation: { lead_share: 0.7783, leads: 7, dispatches: 193, topics: 150 },
      deep_think_share: 0.9938,
      models_by_hours: [
        { name: 'Opus', share: 0.4897 },
        { name: 'Gemini 4 Neon', share: 0.4767 },
        { name: 'GPT-6.3 Astra', share: 0.0285 },
        { name: '其他模型', share: 0.0051 },
      ],
      tokens: { input: 6982783138, cache_ratio: 0.9722, output: 35080720, untracked: 1 },
      last_word_at: '02:14',
      weekday_avg: 102.1,
      weekend_avg: 91.0,
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'T1633 repo-alpha', code: '仓库 A', share: 0.6202 },
          { name: 'repo-beta_T2243', code: '仓库 B', share: 0.1361 },
          { name: 'T2244gamma', code: '仓库 C', share: 0.0458 },
        ],
        unassigned: 0.0493,
        count: 16,
        hardest: { days: 5, rounds: 116, hours: 14.2 },
      },
      reply: { count: 37, median_s: 149.8, p25_s: 102.5, p75_s: 518.2, within5_share: 0.7027, fastest_s: 11.3 },
      agree: { picked: 32, counted: 44 },
      answered_by: { owner: 37, butler: 0, lead: 0, auto: 0 },
      hands: { commands: 4820, failed: 312, edits: 1640, files: 418, subagents: 286, untracked: 0 },
      fiercest: { commands: 142, subagents: 14, tokens: 62000000 },
      ...overrides.metrics,
    },
  });
}

// 2D 凸多边形与轴对齐矩形分离轴相交判断（用于 m15 机械表盘指针防压字硬校验）
function polyIntersectsRect(poly, rect) {
  const rectPts = [
    [rect.x0, rect.y0],
    [rect.x1, rect.y0],
    [rect.x1, rect.y1],
    [rect.x0, rect.y1],
  ];
  const axes = [[1, 0], [0, 1]];
  for (let i = 0; i < poly.length; i += 1) {
    const a = poly[i], b = poly[(i + 1) % poly.length];
    const dx = b[0] - a[0], dy = b[1] - a[1];
    if (dx !== 0 || dy !== 0) axes.push([-dy, dx]);
  }
  const project = (pts, ax) => {
    let min = Infinity, max = -Infinity;
    for (const p of pts) {
      const v = p[0] * ax[0] + p[1] * ax[1];
      if (v < min) min = v;
      if (v > max) max = v;
    }
    return [min, max];
  };
  for (const ax of axes) {
    const [a0, a1] = project(poly, ax);
    const [b0, b1] = project(rectPts, ax);
    if (a1 < b0 || b1 < a0) return false;
  }
  return true;
}

test('双目录 v2 资产逐字节一致', () => {
  const coreFiles = ['registry.js', 'motifs.json', ...fs.readdirSync(path.join(CORE_V2_DIR, 'motifs')).sort().map((f) => path.join('motifs', f))];
  const webFiles = ['registry.js', 'motifs.json', ...fs.readdirSync(path.join(WEB_V2_DIR, 'motifs')).sort().map((f) => path.join('motifs', f))];
  assert.deepEqual(webFiles, coreFiles);
  for (const rel of coreFiles) {
    const a = fs.readFileSync(path.join(CORE_V2_DIR, rel));
    const b = fs.readFileSync(path.join(WEB_V2_DIR, rel));
    assert.ok(a.equals(b), `${rel} 镜像与核心资产不一致`);
  }
});

test('共用工具：0-24 点全覆盖、numUnit 同基线 tspan、短语平衡防孤字与话题号清洗', () => {
  const k = globalThis.CoveyReport.kit;
  const hourly = Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0));
  const daily23 = makeBaseView('daily', {
    root: { partial: false, cutoff: '' },
    metrics: { hours: 4.8, workdays: 0.6, night_hours: 4.8 },
    series: { hourly },
  });

  const bkts = k.buckets(daily23, 8);
  assert.equal(bkts.length, 8);
  assert.equal(bkts[0].spanLabel, '00–03 点');
  assert.equal(bkts[7].spanLabel, '21–24 点');
  assert.equal(bkts[7].value, 4.8);
  const sum = bkts.reduce((acc, it) => acc + it.value, 0);
  assert.ok(Math.abs(sum - 4.8) < 1e-6);

  // 23 点单峰在 m04/m13/m17/m20/m26 中全部可见，且 m13 不截断第 8 行
  for (const id of ['m04', 'm13', 'm17', 'm20', 'm26']) {
    const svg = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: id } });
    assert.ok(svg.includes('21–24'), `${id} 未渲染 21–24 点时段`);
  }
  const m13Svg = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm13' } });
  assert.ok(m13Svg.includes('21–24 点') && m13Svg.includes('最忙时段'));

  // numUnit 输出单 text + 双 tspan + dx，且字距隔离在数字 tspan
  const nu = k.numUnit('825.3', '小时', 40, 200, { size: 96, unitSize: 28, track: -3, dx: 10 });
  assert.equal((nu.match(/<text /g) || []).length, 1);
  assert.equal((nu.match(/<tspan /g) || []).length, 2);
  assert.ok(nu.includes('dx="10"'));
  assert.ok(nu.includes('letter-spacing="-3"'));
  const m01Svg = renderV2Motif(makeBaseView('weekly_7d', { root: { draw: { motif: 'm01', variant: 0 } } }));
  const m22Svg = renderV2Motif(makeBaseView('weekly_7d', { root: { draw: { motif: 'm22', variant: 0 } } }));
  assert.ok(m01Svg.includes('<tspan') && m22Svg.includes('<tspan'));

  // 短语平衡换行：不再出现末尾孤字 "果。"，也不把 "/" 挤到行首
  const wrapped = k.wrap('这 7 天总计 817.2 小时，早上起来直接收成果。', 20, 410, 2);
  assert.equal(wrapped.length, 2);
  assert.ok(wrapped[1].replace(/[。，、！？.]/g, '').length >= 3, `末尾行过短孤字：${wrapped[1]}`);
  const slashWrap = k.wrap('Antigravity 62.5% / Claude Code 36.4% / Codex 1.1%', 14, 180, 2);
  assert.ok(!slashWrap.some((ln) => ln.trim().startsWith('/')), `行首出现孤立斜杠：${JSON.stringify(slashWrap)}`);
  const oneLine = k.wrap('这是一句很长很长用来验证单行省略号截断行为的句子', 16, 120, 1);
  assert.equal(oneLine.length, 1);
  assert.ok(oneLine[0].endsWith('…'));

  // stripTopicIds：不依赖词边界，滤净下划线/前后字母相连话题号并收尾连接符
  assert.equal(k.stripTopicIds('repo_T2243'), 'repo');
  assert.equal(k.stripTopicIds('T2243_repo'), 'repo');
  assert.equal(k.stripTopicIds('T2243abc'), 'abc');
  assert.equal(k.stripTopicIds('my-T2243-repo'), 'my-repo');
  assert.equal(k.stripTopicIds('T2243'), '');

  // 私章严查 owner.hidden，即使未清空 name 也不刻人名字符
  const hiddenSeal = k.seal({ name: '测试用户', hidden: true, seal: { grid: ['10101', '01110', '11011', '01110', '10101'], shape: 'square' } }, 10, 10, 36, '#111');
  assert.ok(!hiddenSeal.includes('测') && hiddenSeal.includes('<rect'), 'owner.hidden=true 时私章仍刻出人名');
});

test('旧模板 5 处单点硬伤回归锁定（m12/m32/m14/m27/m02）', () => {
  // m12：有连跑天数时不丢截至时间
  const m12Svg = renderV2Motif(makeBaseView('daily', { root: { draw: { motif: 'm12', variant: 0 } } }));
  assert.ok(m12Svg.includes('截至 12:35'), 'm12 丢失截至时间');

  // m32：装订孔独立在最上方红带（cy=47），正文行在 y=86 不重合
  const m32Svg = renderV2Motif(makeBaseView('weekly_7d', { root: { draw: { motif: 'm32', variant: 0 } } }));
  assert.ok(m32Svg.includes('cy="47"'), 'm32 装订孔位置缺失');
  assert.ok(m32Svg.includes('y="86"'), 'm32 顶带安全文字行缺失');
  assert.ok(m32Svg.includes('本周最忙日'), 'm32 周报未切到最忙日');

  // m14：夜间占比条按真实比例绘制（50% 占比时长度严格为满槽一半）
  const m14View = makeBaseView('daily', {
    root: { draw: { motif: 'm14', variant: 0 } },
    metrics: { hours: 100.0, night_hours: 50.0 },
  });
  const m14Svg = renderV2Motif(m14View);
  assert.ok(m14Svg.includes('50%（50 / 100 小时）'));
  const ratios = [...m14Svg.matchAll(/<rect x="[0-9.]+" y="[0-9.]+" width="([0-9.]+)" height="10" fill="[^"]*"\/><rect x="[0-9.]+" y="[0-9.]+" width="([0-9.]+)" height="10"/g)]
    .map((m) => Number(m[2]) / Number(m[1]));
  assert.ok(ratios.some((r) => Math.abs(r - 0.5) < 0.02), `m14 50% 占比条宽失真：${JSON.stringify(ratios)}`);

  // m27：23 点单峰波形无假正弦波，前段贴基线、仅末段跃升
  const daily23 = makeBaseView('daily', {
    root: { partial: false, cutoff: '', draw: { motif: 'm27', variant: 0 } },
    metrics: { hours: 4.8, night_hours: 4.8 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0)) },
  });
  const m27Svg = renderV2Motif(daily23);
  const pathMatch = m27Svg.match(/<path d="([^"]+)" fill="none" stroke="[^"]+" stroke-width="2\.8"/);
  assert.ok(pathMatch, 'm27 缺少真实折线路径');
  const ys = [...pathMatch[1].matchAll(/[ML]\s*[0-9.]+\s+([0-9.]+)/g)].map((m) => Number(m[1]));
  assert.equal(ys.length, 24);
  assert.ok(ys.slice(0, 20).every((y) => Math.abs(y - ys[0]) < 1), `m27 零值时段仍存在假波动：${ys.slice(0, 10)}`);
  assert.ok(ys[ys.length - 1] < ys[0] - 80, 'm27 未在 23 点真实跃升');

  // m02：匿名模式下绝不泄漏 owner.seed 与姓名
  const anonM02 = buildEffectiveV2View(makeV22View('weekly_7d'), {
    draw: { motif: 'm02', variant: 0, series: 'print', style: 'receipt' },
    hideName: true,
  });
  const m02Svg = renderV2Motif(anonM02);
  assert.ok(!m02Svg.includes('DEMO_SEED'), 'm02 匿名模式泄漏了 owner.seed');
  assert.ok(!m02Svg.includes('测试用户'), 'm02 匿名模式残留了姓名');
});

test('m15 机械并发峰值表：多档峰值（3/5/10/12/19/20/100）指针与全部盘面文字零相交且留量程余量', () => {
  const k = globalThis.CoveyReport.kit;
  for (const peak of [3, 5, 10, 12, 19, 20, 100]) {
    const view = makeV22View('weekly_7d', {
      root: { draw: { motif: 'm15', variant: 0 } },
      metrics: { peak },
    });
    const svg = renderV2Motif(view);
    const needleMatch = svg.match(/<polygon data-needle="m15" points="([^"]+)"/);
    assert.ok(needleMatch, `峰值 ${peak} 缺少 m15 指针多边形`);
    const poly = needleMatch[1].trim().split(/\s+/).map((pt) => pt.split(',').map(Number));

    // 解析表盘区域内（y: 160..580）全部 <text> 元素外框并做分离轴相交校验
    const textRe = /<text x="([0-9.-]+)" y="([0-9.-]+)"[^>]*font-size="([0-9.]+)"[^>]*text-anchor="([^"]+)"[^>]*>([\s\S]*?)<\/text>/g;
    let maxTick = 0;
    for (const m of svg.matchAll(textRe)) {
      const tx = Number(m[1]), ty = Number(m[2]), fs = Number(m[3]), anchor = m[4];
      if (ty < 160 || ty > 580) continue;
      const plain = m[5].replace(/<[^>]+>/g, '');
      if (/^\d+$/.test(plain.trim())) maxTick = Math.max(maxTick, Number(plain.trim()));
      const tw = k.measure(plain, fs);
      const x0 = anchor === 'middle' ? tx - tw / 2 : (anchor === 'end' ? tx - tw : tx);
      const rect = { x0, x1: x0 + tw, y0: ty - fs * 0.85, y1: ty + fs * 0.18 };
      assert.ok(
        !polyIntersectsRect(poly, rect),
        `m15 峰值 ${peak} 时指针压到文字「${plain}」`,
      );
    }
    assert.ok(peak <= maxTick * 0.9 + 1e-6, `m15 峰值 ${peak} 未在量程 ${maxTick} 上留足 10% 余量`);
  }
});

test('m24 护照主战场：透传后端 count、优先用后端 code、匿名换代号且永不印话题号', () => {
  const v22 = makeV22View('weekly_7d');
  const normal = buildEffectiveV2View(v22, {
    draw: { motif: 'm24', variant: 0, series: 'objects', style: 'passport' },
    hideName: false,
  });
  const normalSvg = renderV2Motif(normal);
  assert.ok(normalSvg.includes('repo-alpha') && normalSvg.includes('repo-beta') && normalSvg.includes('gamma'), 'm24 未显示清洗后仓库短名');
  assert.ok(normalSvg.includes('共涉足 16 个仓库'), 'm24 未按后端 count 展示真实仓库总数');
  for (const tid of ['T1633', 'T2243', 'T2244']) {
    assert.ok(!normalSvg.includes(tid), `m24 默认模式泄漏了话题号 ${tid}`);
  }

  // 无 count 时不瞎编个数
  const noCount = makeV22View('weekly_7d', {
    root: { draw: { motif: 'm24', variant: 0 } },
    metrics: {
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'repo-alpha', code: '代号甲', share: 0.62 },
          { name: 'repo-beta', code: '代号乙', share: 0.28 },
        ],
      },
    },
  });
  const noCountSvg = renderV2Motif(noCount);
  assert.ok(!noCountSvg.includes('共涉足'), '缺 count 时不应按 rows.length 虚报仓库数');

  // 隐藏姓名：优先使用后端给的 code，绝不泄漏真实仓库名和姓名
  const hidden = buildEffectiveV2View(noCount, {
    draw: { motif: 'm24', variant: 0, series: 'objects', style: 'passport' },
    hideName: true,
  });
  const hiddenSvg = renderV2Motif(hidden);
  assert.ok(hiddenSvg.includes('代号甲') && hiddenSvg.includes('代号乙'), 'm24 未优先使用后端 code');
  for (const secret of ['repo-alpha', 'repo-beta', '测试用户']) {
    assert.ok(!hiddenSvg.includes(secret), `m24 隐藏姓名仍泄漏敏感词：${secret}`);
  }
});

test('v2.2 语义细节回归（m02/m23/m19/m16/m03/m17）', () => {
  // #6 m02：有亲口输入但凌晨工时隐藏时，明细绝不重复印两行轮次
  const m02View = makeV22View('daily', {
    root: { draw: { motif: 'm02', variant: 0 }, hidden: ['night_hours'] },
    metrics: { night_hours: 0 },
  });
  const m02Svg = renderV2Motif(m02View);
  assert.equal((m02Svg.match(/365 轮/g) || []).length, 1, 'm02 重复打印了完成轮次行');

  // #7 m23：tokens 被 hidden 时入口门控自动切离 m23 不再退回工时，models_by_hours 隐藏时改画工具结构
  const m23HideTok = renderV2Motif(makeV22View('weekly_7d', {
    root: { draw: { motif: 'm23', variant: 0 }, hidden: ['tokens'] },
  }));
  assert.ok(!m23HideTok.includes('data-motif="m23"') && !m23HideTok.includes('亿'), 'm23 缺 tokens 时未在入口切走或仍输出 token');
  const m23HideModels = renderV2Motif(makeV22View('weekly_7d', {
    root: { draw: { motif: 'm23', variant: 0 }, hidden: ['models_by_hours'] },
  }));
  assert.ok(m23HideModels.includes('工具结构') && !m23HideModels.includes('GPT-6.3 Astra'), 'm23 未遵守 models_by_hours hidden');

  // #8 m19：0 话题/0 轮次换句式、非字符串时刻安全退回、写“睡前最后一句”、sleeps 日期正常截出 MM-DD
  const m19Zero = renderV2Motif(makeV22View('daily', {
    root: { draw: { motif: 'm19', variant: 0 } },
    metrics: { sleep: { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 4.2, done: 0, topics: 0 } },
  }));
  assert.ok(!m19Zero.includes('0 个话题') && !m19Zero.includes('做完 0 轮') && m19Zero.includes('睡前最后一句'));
  const m19BadFrom = renderV2Motif(makeV22View('daily', {
    root: { draw: { motif: 'm19', variant: 0 } },
    metrics: { sleep: { from: null, to: 123, away_hours: 5.4, ai_hours: 4.2, done: 10, topics: 2 } },
  }));
  assert.ok(!m19BadFrom.includes('undefined') && m19BadFrom.includes('凌晨 0–7 点'));
  const m19Week = renderV2Motif(makeV22View('weekly_7d', { root: { draw: { motif: 'm19', variant: 0 } } }));
  assert.ok(m19Week.includes('12-07') && m19Week.includes('12-12'), 'm19 周报 sleeps YYYY-MM-DD 日期标签丢失');

  // #9 m16：检查 fiercest hidden，可见时带 Token 单位
  const m16Shown = renderV2Motif(makeV22View('weekly_7d', { root: { draw: { motif: 'm16', variant: 0 } } }));
  assert.ok(m16Shown.includes('最猛单轮施工') && m16Shown.includes('Token'), 'm16 最猛单轮未带 Token 单位');
  const m16Hidden = renderV2Motif(makeV22View('weekly_7d', { root: { draw: { motif: 'm16', variant: 0 }, hidden: ['fiercest'] } }));
  assert.ok(!m16Hidden.includes('最猛单轮施工'), 'm16 未遵守 fiercest hidden');

  // #10 m03：检查 busy_hours hidden
  const m03Hidden = renderV2Motif(makeV22View('daily', {
    root: { draw: { motif: 'm03', variant: 0 }, hidden: ['busy_hours'] },
    metrics: { busy_hours: 2.3 },
  }));
  assert.ok(!m03Hidden.includes('钟表在途'), 'm03 未遵守 busy_hours hidden');

  // #11 m17：纪录日期写“创于”，已收版日报用当日最长而非实时 current
  const m17Closed = renderV2Motif(makeV22View('daily', {
    root: { draw: { motif: 'm17', variant: 0 }, partial: false, cutoff: '' },
  }));
  assert.ok(m17Closed.includes('创于 12.08 17:25'), 'm17 纪录时间未写“创于”');
  assert.ok(m17Closed.includes('当日最长连续安全跑通'), 'm17 收版日报误用实时 current');
});

test('10 款标杆实物海报：v2.2 富数据与纯 v2.1 退回双态稳定，无 NaN/undefined', () => {
  const cases = [
    ['weekly_v22', makeV22View('weekly_7d')],
    ['daily_v22', makeV22View('daily')],
    ['weekly_v21', makeBaseView('weekly_7d')],
    ['daily_v21', makeBaseView('daily')],
  ];
  for (const [name, base] of cases) {
    for (const id of TOP10_OBJECTS) {
      const svg = renderV2Motif({ ...base, draw: { ...base.draw, motif: id, variant: 0 } });
      assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'), `${name}/${id} 未返回合法 SVG`);
      assert.ok(!/\bNaN\b|\bundefined\b/.test(svg), `${name}/${id} 出现 NaN 或 undefined`);
    }
  }
});

test('10 款标杆实物与 12 款王牌新图在 motifs.json 中分周期权重分化且 m20/m22 已体面收起', () => {
  const cat = JSON.parse(fs.readFileSync(path.join(WEB_V2_DIR, 'motifs.json'), 'utf8'));
  const aceSet = new Set(['m33', 'm34', 'm35', 'm36', 'm37', 'm38', 'm39', 'm40', 'm41', 'm42', 'm43', 'm44']);
  const topSet = new Set(TOP10_OBJECTS);
  const avg = (arr) => arr.reduce((a, b) => a + b, 0) / arr.length;
  const active = cat.motifs.filter((m) => !m.retired);
  const topAvg = avg(active.filter((m) => topSet.has(m.id)).map((m) => (m.weights.daily + m.weights.weekly_7d) / 2));
  const restAvg = avg(active.filter((m) => !topSet.has(m.id) && !aceSet.has(m.id)).map((m) => (m.weights.daily + m.weights.weekly_7d) / 2));
  assert.ok(topAvg > restAvg * 1.25, `10 款标杆实物平均权重 (${topAvg.toFixed(2)}) 相对其余旧母题 (${restAvg.toFixed(2)}) 提升不足`);

  // 全部 44 套均配齐 5 周期权重（42 套在役 > 0，m20/m22 标记 retired 且全 0），新图在各自强项周期权重领先
  const byId = Object.fromEntries(cat.motifs.map((m) => [m.id, m]));
  assert.equal(cat.motifs.length, 44);
  assert.equal(active.length, 42);
  assert.deepEqual(cat.motifs.filter((m) => m.retired).map((m) => m.id), ['m20', 'm22']);
  for (const m of cat.motifs) {
    for (const p of ['daily', 'weekly_7d', 'rolling_30d', 'rolling_90d', 'all']) {
      assert.equal(typeof m.weights[p], 'number', `${m.id} 缺少 ${p} 权重`);
      if (m.retired) {
        assert.equal(m.weights[p], 0, `已收起的 ${m.id} 在 ${p} 权重应为 0`);
      } else {
        assert.ok(m.weights[p] > 0, `${m.id} 的 ${p} 权重应大于 0`);
      }
    }
  }
  assert.ok(byId.m33.weights.rolling_90d > byId.m33.weights.daily * 10, 'm33 应在长周期显著提权');
  assert.ok(byId.m34.weights.rolling_30d > byId.m34.weights.daily * 10, 'm34 应在多日周期显著提权');
  assert.ok(byId.m35.weights.daily >= 2.0 && byId.m35.weights.daily > byId.m35.weights.all, 'm35 应在日报/近窗占优');
  assert.ok(byId.m36.weights.daily >= 2.0 && byId.m36.weights.daily > byId.m36.weights.rolling_90d, 'm36 应在日报/7 天占优');
  assert.ok(byId.m37.weights.rolling_90d > byId.m37.weights.daily * 10, 'm37 换班线应在长周期显著提权');
  assert.ok(byId.m38.weights.all >= 2.5 && byId.m40.weights.all >= 3.0, 'm38/m40 应在全部周期占优');
  assert.ok(byId.m42.weights.rolling_90d > byId.m42.weights.daily * 10, 'm42 咖啡集点卡应在长周期显著提权');
});

const BATCH2_TWELVE = ['m01', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14'];

function makeBatch2V22View(period = 'weekly_7d', overrides = {}) {
  const isDaily = period === 'daily';
  return makeV22View(period, {
    ...overrides,
    metrics: {
      wow: isDaily
        ? null
        : {
            hours: { this: 825.3, last: 641.3, change: 0.287 },
            created: { this: 4200, last: 3600, change: 0.1667 },
            inputs: { this: 966, last: 1120, change: -0.1375 },
          },
      records: isDaily
        ? [{ key: 'hours', value: 185.4, previous: 153.2, previous_date: '2026-11-24' }]
        : [{ key: 'created', value: 4200, previous: 3818, previous_date: '2026-12-06' }],
      near_records: isDaily
        ? [{ key: 'peak', value: 19, record: 20, record_date: '2026-12-10' }]
        : [],
      ...overrides.metrics,
    },
  });
}

test('第二批前 12 款海报（m01/m04–m14）：v2.2 富数据、v2.1 退回、匿名脱敏与稀疏态全覆盖', () => {
  const richWeekly = makeBatch2V22View('weekly_7d');
  const richDaily = makeBatch2V22View('daily', { metrics: { hours: 185.4, workdays: 23.2, done: 869 } });
  const v21Weekly = makeBaseView('weekly_7d');
  const v21Daily = makeBaseView('daily');
  const anonWeekly = buildEffectiveV2View(richWeekly, {
    draw: { ...richWeekly.draw, motif: 'm01', variant: 1 },
    hideName: true,
  });
  anonWeekly.owner = { ...anonWeekly.owner, name: '模拟隐私名', seed: 'FAKE_PRIVATE_SEED_777', hidden: true };

  const sparseWeekly = makeBaseView('weekly_7d', {
    root: {
      label: '近 3 天周报 · 12.11–12.13*',
      since: '2026-12-11',
      until: '2026-12-13',
      partial: true,
      cutoff: '11:36',
      hidden: ['night_hours', 'peak', 'pass_rate', 'streak', 'ask_every', 'top_tool'],
      no_interrupt: true,
    },
    metrics: {
      days: 3,
      active_days: 2,
      hours: 12.6,
      workdays: 1.6,
      done: 0,
      created: 8,
      stopped: 0,
      settled: 0,
      pass_rate: null,
      night_hours: 0,
      peak: 1,
      streak: 1,
      top_tool: null,
      best_day: { date: '2026-12-11', weekday: '周五', hours: 9.2 },
    },
    series: {
      days: [
        { date: '2026-12-11', weekday: '周五', hours: 9.2, done: 0, peak: 1, weekend: false },
        { date: '2026-12-12', weekday: '周六', hours: 0, done: 0, peak: 0, weekend: true },
        { date: '2026-12-13', weekday: '周日', hours: 3.4, done: 0, peak: 1, weekend: true },
      ],
      matrix: [
        Array.from({ length: 24 }, (_, h) => (h === 14 ? 4.0 : h === 15 ? 5.2 : 0)),
        new Array(24).fill(0),
        Array.from({ length: 24 }, (_, h) => (h === 10 ? 3.4 : 0)),
      ],
    },
  });

  const daily23 = makeBaseView('daily', {
    root: { partial: false, cutoff: '24:00', hidden: ['night_hours', 'peak', 'streak', 'ask_every'], no_interrupt: true },
    metrics: { hours: 4.8, workdays: 0.6, night_hours: 0, done: 6, created: 6, settled: 6, pass_rate: 1.0, hot_hour: 23 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0)) },
  });

  for (const id of BATCH2_TWELVE) {
    for (const [tag, base] of [
      ['richWeekly', richWeekly],
      ['richDaily', richDaily],
      ['v21Weekly', v21Weekly],
      ['v21Daily', v21Daily],
      ['sparseWeekly', sparseWeekly],
      ['daily23', daily23],
    ]) {
      const svg = renderV2Motif({ ...base, draw: { ...base.draw, motif: id, variant: 0 } });
      assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'), `${tag}/${id} SVG 非法`);
      assert.ok(!/\bNaN\b|\bundefined\b/.test(svg), `${tag}/${id} 出现 NaN/undefined`);
      assert.ok(!/[\u4e00-\u9fff][0-9]|[0-9][\u4e00-\u9fff]/.test(svg), `${tag}/${id} 出现中数字紧贴`);
      assert.ok(!/T\d{2,}/.test(svg), `${tag}/${id} 泄漏话题号`);
    }

    // 稀疏 done=0 场景不出现“完成 0 轮 / 做完 0 轮”
    const sparseSvg = renderV2Motif({ ...sparseWeekly, draw: { ...sparseWeekly.draw, motif: id, variant: 0 } });
    assert.ok(!/(?:完成|做完)\s*0\s*轮/.test(sparseSvg), `${id} 在 done=0 时误印 0 轮`);

    // 匿名隐藏姓名时严禁泄漏姓名与种子
    const anonSvg = renderV2Motif({ ...anonWeekly, draw: { ...anonWeekly.draw, motif: id, variant: 1 } });
    assert.ok(!anonSvg.includes('模拟隐私名'), `${id} 匿名态泄漏姓名`);
    assert.ok(!anonSvg.includes('FAKE_PRIVATE_SEED'), `${id} 匿名态泄漏个人种子`);
  }
});

test('第二批前 12 款专项结构与语义锁定（平面 4 款 + 实物 8 款）', () => {
  const richWeekly = makeBatch2V22View('weekly_7d');
  const richDaily = makeBatch2V22View('daily', { metrics: { hours: 185.4, workdays: 23.2, done: 869 } });
  const daily23 = makeBaseView('daily', {
    root: { partial: false, cutoff: '24:00', hidden: ['night_hours', 'peak', 'streak', 'ask_every'] },
    metrics: { hours: 4.8, workdays: 0.6, night_hours: 0, done: 6, created: 6, settled: 6, pass_rate: 1.0, hot_hour: 23 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0)) },
  });

  // m01：合排 tspan、撤出折算工作日小字、接入 records/wow 且遵守 hidden
  const m01W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm01', variant: 0 } });
  assert.ok(m01W.includes('<tspan') && !m01W.includes('工作日'), 'm01 应撤出折算工作日小字');
  assert.ok(m01W.includes('刷新个人纪录') && m01W.includes('空心为今日未完结'));
  const m01HideRec = renderV2Motif({ ...richWeekly, hidden: ['records', 'wow'], draw: { ...richWeekly.draw, motif: 'm01', variant: 0 } });
  assert.ok(!m01HideRec.includes('刷新个人纪录') && !m01HideRec.includes('较前 7 天'));

  // m04：半抽出封套与完整 8 段日报/7 天周报曲目表
  const m04D = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm04', variant: 0 } });
  assert.ok(m04D.includes('00–03 点') && m04D.includes('21–24 点') && m04D.includes('主打'));

  // m05：累计值当题眼、日报 8 段完整区间、接入周对比
  const m05W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm05', variant: 0 } });
  assert.ok(m05W.includes('较前 7 天变化') && m05W.includes('+28.7%'));
  const m05D = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm05', variant: 0 } });
  assert.ok(m05D.includes('00–03') && m05D.includes('21–24'));

  // m06：明确周版同钟点相加、标最忙钟点、日报未到时段虚线
  const m06W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm06', variant: 0 } });
  assert.ok(m06W.includes('同钟点相加') && m06W.includes('最忙钟点'));
  const m06LiveD = renderV2Motif({ ...richDaily, partial: true, cutoff: '12:35', draw: { ...richDaily.draw, motif: 'm06', variant: 0 } });
  assert.ok(m06LiveD.includes('stroke-dasharray="2 3"'), 'm06 实时日报未将未到钟点画为虚线');

  // m07：补 3 小时跨度、单条实测山脊、接入负责人派活
  const m07D = renderV2Motif({ ...richDaily, draw: { ...richDaily.draw, motif: 'm07', variant: 0 } });
  assert.ok(m07D.includes('点累计') && m07D.includes('负责人派活'));
  assert.equal((m07D.match(/<path d="M /g) || []).length, 2, 'm07 应仅绘单条山脊（1 填充 + 1 描边）');

  // m08：首日封角连票与邮资位写峰值
  const m08W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm08', variant: 0 } });
  assert.ok(m08W.includes('COVEY 首日封') && m08W.includes('峰值邮资'));

  // m09：老电影票根缩短错位副联与齿孔场次编号
  const m09D = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm09', variant: 0 } });
  assert.ok(m09D.includes('translate(3,0)') && m09D.includes('21–24') && m09D.includes('副联存根'));

  // m10：铁道窄横硬板双票、去准点话术、列全 8 站
  const m10D = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm10', variant: 0 } });
  assert.ok(!m10D.includes('准点') && m10D.includes('rotate(-0.8') && m10D.includes('rotate(0.7') && m10D.includes('21–24 点'));

  // m11：A/B 纸签直印昼夜与合计、内页标题位于磁带下方零遮挡
  const m11W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm11', variant: 0 } });
  assert.ok(m11W.includes('A + B 合计') && m11W.includes('SIDE A · 凌晨 0–7 点') && m11W.includes('SIDE B · 其余 7–24 点'));
  assert.ok(m11W.includes('y="456"'), 'm11 内页抬头应在磁带投影下方');

  // m12：真实逐时天际线、固定截止时间、彻底移除连跑
  const m12W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm12', variant: 0 } });
  assert.ok(m12W.includes('<polygon points=') && m12W.includes('截至 12:35') && !m12W.includes('连跑'), 'm12 不应残留连跑');

  // m13：合并时间列、8 行完整、末尾原始精度合计、删掉逐行“已登记”
  const m13D = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm13', variant: 0 } });
  assert.ok(m13D.includes('21–24 点') && m13D.includes('原始精度合计') && !m13D.includes('已登记') && !m13D.includes('累计验算'));

  // m14：压边纸袋与单向排气阀，拆掉假进度条仅留 1 条真实比例条
  const m14W = renderV2Motif({ ...richWeekly, draw: { ...richWeekly.draw, motif: 'm14', variant: 0 } });
  assert.ok(m14W.includes('cx="300" cy="114"') && m14W.includes('BATCH 2026-12-13'));
  const m14Bars = [...m14W.matchAll(/height="10" fill="[^"]*"\/><rect x="[0-9.]+" y="[0-9.]+" width="[0-9.]+" height="10"/g)];
  assert.equal(m14Bars.length, 1, `m14 应仅保留 1 条真实比例条，实得 ${m14Bars.length} 条`);
});

test('独立审查 7 条必改项与边界回归锁定（m01/m04–m14）', () => {
  // #1 m06：凌晨不到 2 小时且 night_hours 在 hidden 中，不能说“暂无凌晨工时 / 占本期 100%”
  const m06LowNightView = makeBaseView('daily', {
    root: { partial: false, cutoff: '', hidden: ['night_hours'] },
    metrics: { hours: 10.0, workdays: 1.3, night_hours: 1.8, night_days: 1 },
    series: {
      hourly: Array.from({ length: 24 }, (_, h) => (h === 1 || h === 5 ? 0.9 : h >= 10 && h < 18 ? 1.025 : 0)),
    },
  });
  const m06LowNightSvg = renderV2Motif({ ...m06LowNightView, draw: { ...m06LowNightView.draw, motif: 'm06', variant: 0 } });
  assert.ok(!m06LowNightSvg.includes('暂无凌晨工时') && !m06LowNightSvg.includes('全部落在日间时段') && !m06LowNightSvg.includes('100%'), 'm06 凌晨 1.8 小时误判为暂无凌晨工时');
  assert.ok(m06LowNightSvg.includes('1.8 小时') && m06LowNightSvg.includes('8.2 小时') && m06LowNightSvg.includes('占全天 18%') && m06LowNightSvg.includes('占全天 82%'), 'm06 未按真实逐时输出凌晨与日间工时');
  // 真正 0 凌晨工时才说暂无凌晨工时
  const m06ZeroNightSvg = renderV2Motif(makeBaseView('daily', {
    root: { partial: false, cutoff: '', hidden: ['night_hours'], draw: { motif: 'm06', variant: 0 } },
    metrics: { hours: 8.0, workdays: 1.0, night_hours: 0, night_days: 0 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 14 ? 8.0 : 0)) },
  }));
  assert.ok(m06ZeroNightSvg.includes('暂无凌晨工时') && m06ZeroNightSvg.includes('占全天 100%'));

  // #2 m13：各行四舍五入之和与总工时存在尾差时，不自称“验算”，明确注明“原始精度合计 / 各行取整之和略有尾差”
  const roundDiffDaily = makeBaseView('daily', {
    root: { partial: false, cutoff: '', draw: { motif: 'm13', variant: 0 } },
    metrics: { hours: 185.4, workdays: 23.2 },
    // 8 段分别为 37.0, 17.2, 16.0, 10.1, 16.5, 27.2, 31.9, 29.6（四舍五入之和 185.5 != 185.4）
    series: {
      hourly: [
        12.33, 12.33, 12.33,
        5.73, 5.73, 5.73,
        5.33, 5.33, 5.33,
        3.36, 3.36, 3.36,
        5.50, 5.50, 5.50,
        9.06, 9.06, 9.06,
        10.63, 10.63, 10.63,
        9.86, 9.86, 9.86,
      ],
    },
  });
  const m13DiffSvg = renderV2Motif(roundDiffDaily);
  assert.ok(!m13DiffSvg.includes('累计验算') && m13DiffSvg.includes('原始精度合计') && m13DiffSvg.includes('各行取整之和略有尾差'));

  // #3 m05/m08（含全部 12 款）：done=0 且 v2.2 topics_active / records / wow / pass_rate 均不隐藏时，绝不印“做完 0 轮 / 完成 0 轮”
  const zeroDoneV22 = makeBatch2V22View('daily', {
    root: { partial: true, cutoff: '09:15', hidden: [] },
    metrics: {
      done: 0,
      created: 12,
      settled: 4,
      stopped: 4,
      pass_rate: 0,
      topics_active: 5,
      delegation: { lead_share: 0.5, leads: 0, dispatches: 6, topics: 3 },
      records: [{ key: 'created', value: 12, previous: 10, previous_date: '2026-12-01' }],
      wow: { hours: { this: 10, last: 10, change: 0 } },
    },
  });
  for (const id of BATCH2_TWELVE) {
    const svg = renderV2Motif({ ...zeroDoneV22, draw: { ...zeroDoneV22.draw, motif: id, variant: 0 } });
    assert.ok(!/(?:完成|做完)\s*0\s*轮/.test(svg), `${id} 在 v2.2 done=0 时误印 0 轮`);
    assert.ok(!svg.includes('0 位负责人'), `${id} 误印“0 位负责人”`);
    assert.ok(!svg.includes('+0%'), `${id} 周对比持平时误印“+0%”`);
  }
  const m05TopicsZeroDone = renderV2Motif({
    ...zeroDoneV22,
    hidden: ['wow', 'delegation'],
    draw: { ...zeroDoneV22.draw, motif: 'm05', variant: 0 },
  });
  assert.ok(m05TopicsZeroDone.includes('活跃话题') && !m05TopicsZeroDone.includes('做完 0 轮') && m05TopicsZeroDone.includes('新开 12 轮'));

  // #4 m04/m08/m09/m12：只有“新开轮次”破纪录时，按 records[].key 精准说明，不张冠李戴到工时或峰时
  const onlyCreatedRecWeekly = makeBatch2V22View('weekly_7d', {
    metrics: {
      records: [{ key: 'created', value: 4200, previous: 3818, previous_date: '2026-12-06' }],
    },
  });
  const m04RecSvg = renderV2Motif({ ...onlyCreatedRecWeekly, draw: { ...onlyCreatedRecWeekly.draw, motif: 'm04', variant: 0 } });
  assert.ok(m04RecSvg.includes('破纪录限定') && m04RecSvg.includes('新开轮次 · 4,200 轮'), 'm04 破纪录贴签未明确指向新开轮次');
  const m08RecSvg = renderV2Motif({ ...onlyCreatedRecWeekly, draw: { ...onlyCreatedRecWeekly.draw, motif: 'm08', variant: 0 } });
  assert.ok(m08RecSvg.includes('活跃天数') && !m08RecSvg.includes('纪录纪念'), 'm08 副票标题被破纪录顶掉');
  assert.ok(m08RecSvg.includes('刷新新开轮次纪录（4,200 轮）'), 'm08 正文未说明破的是新开轮次');
  const m09RecSvg = renderV2Motif({ ...onlyCreatedRecWeekly, draw: { ...onlyCreatedRecWeekly.draw, motif: 'm09', variant: 0 } });
  assert.ok(!m09RecSvg.includes('特映场 · 刷新个人纪录') && !m09RecSvg.includes('累计工时刷新纪录'), 'm09 把非工时破纪录挂在了累计工时上方');
  assert.ok(m09RecSvg.includes('刷新新开轮次纪录：4,200 轮'), 'm09 未明写具体破纪录项');
  const m09HoursRecSvg = renderV2Motif(makeBatch2V22View('daily', {
    root: { draw: { motif: 'm09', variant: 0 } },
    metrics: { records: [{ key: 'hours', value: 185.4, previous: 153.2, previous_date: '2026-11-24' }] },
  }));
  assert.ok(m09HoursRecSvg.includes('特映场 · 累计工时刷新纪录'), 'm09 工时破纪录时应在工时上方标出');
  const m12RecSvg = renderV2Motif({ ...onlyCreatedRecWeekly, draw: { ...onlyCreatedRecWeekly.draw, motif: 'm12', variant: 0 } });
  assert.ok(m12RecSvg.includes('刷新新开轮次纪录：4,200 轮') && !m12RecSvg.includes('刷新个人纪录 · 最忙在'), 'm12 把破纪录与无关最忙钟点混拼');

  // #5 + 建议 #8 m06：刻度字外移至盘外右下角零撞柱，且 cap=2.5 时中圈精确显示 1.25 h
  const m06Cap25 = renderV2Motif(makeBaseView('daily', {
    root: { partial: false, cutoff: '', draw: { motif: 'm06', variant: 0 } },
    metrics: { hours: 4.4, workdays: 0.6, night_hours: 2.2 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 3 || h === 15 ? 2.2 : 0)) },
  }));
  assert.ok(m06Cap25.includes('外圈 2.5 h') && m06Cap25.includes('中圈 1.25 h') && !m06Cap25.includes('1.2 h'));

  // #6 + 建议 #1 m07 收版日报与 1 天周报（m04/m07/m09/m12）不印重复日期区间
  const m07ClosedDaily = renderV2Motif(makeBaseView('daily', {
    root: { since: '2026-12-12', until: '2026-12-12', date_key: '2026-12-12', partial: false, cutoff: '', draw: { motif: 'm07', variant: 0 } },
  }));
  assert.ok(!m07ClosedDaily.includes('12.12–12.12') && m07ClosedDaily.includes('2026.12.12 收版'), 'm07 收版日报仍印重复日期区间');
  const oneDayWeekly = makeBaseView('weekly_7d', {
    root: { since: '2026-12-13', until: '2026-12-13', date_key: '2026-12-13', partial: false, cutoff: '' },
    metrics: { days: 1, active_days: 1 },
    series: {
      days: [{ date: '2026-12-13', weekday: '周日', hours: 12.0, done: 20, peak: 4, weekend: true }],
      matrix: [Array.from({ length: 24 }, (_, h) => (h === 10 ? 12.0 : 0))],
    },
  });
  for (const id of ['m01', 'm04', 'm07', 'm09', 'm12']) {
    const svg = renderV2Motif({ ...oneDayWeekly, draw: { ...oneDayWeekly.draw, motif: id, variant: 0 } });
    assert.ok(!/12\.13\s*[–-]\s*12\.13/.test(svg), `${id} 在 1 天周报中仍印重复日期区间`);
  }

  // #7 m08：5/7 不印“全周打卡”，只有 7/7 才印“全周打卡”
  const m08FiveOfSeven = renderV2Motif(makeBaseView('weekly_7d', {
    root: { draw: { motif: 'm08', variant: 0 } },
    metrics: { days: 7, active_days: 5 },
  }));
  assert.ok(m08FiveOfSeven.includes('5/7') && m08FiveOfSeven.includes('天有产出') && !m08FiveOfSeven.includes('全周打卡'), 'm08 5/7 误印全周打卡');
  const m08FullWeek = renderV2Motif(makeBaseView('weekly_7d', {
    root: { draw: { motif: 'm08', variant: 0 } },
    metrics: { days: 7, active_days: 7 },
  }));
  assert.ok(m08FullWeek.includes('7/7') && m08FullWeek.includes('全周打卡'));

  // 顺手高价值小项：m01 芥末黄图例不写反、m11 日报口径统一且工作日不重复、m14 单日退路不画 1/1 天
  const m01Mustard = renderV2Motif(makeBaseView('weekly_7d', { root: { draw: { motif: 'm01', variant: 2 }, partial: true } }));
  assert.ok(!m01Mustard.includes('深柱为峰') && m01Mustard.includes('异色柱为峰'));
  const m11Daily = renderV2Motif(makeBaseView('daily', { root: { draw: { motif: 'm11', variant: 0 } } }));
  assert.ok(!m11Daily.includes('占全期') && m11Daily.includes('占全天'), 'm11 日报 A/B 占比口径不统一');
  const m11Sparse = renderV2Motif(makeBaseView('weekly_7d', {
    root: { draw: { motif: 'm11', variant: 0 }, hidden: ['night_hours', 'peak', 'pass_rate'] },
    metrics: { night_hours: 0, done: 0, created: 6 },
  }));
  assert.equal((m11Sparse.match(/工作日/g) || []).length, 1, 'm11 稀疏态重复打印了工作日');
  const m14FallbackDaily = renderV2Motif(makeBaseView('daily', {
    root: { draw: { motif: 'm14', variant: 0 }, hidden: ['night_hours', 'deep_think_share', 'pass_rate'] },
    metrics: { hours: 10.0, night_hours: 0, days: 1, active_days: 1 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 10 ? 4.0 : h === 14 ? 6.0 : 0)) },
  }));
  assert.ok(!m14FallbackDaily.includes('1 / 1 天') && m14FallbackDaily.includes('最忙时段工时占比'));

  // r2 复审 3 处必改 + 1 处间距回归锁定：
  // (a) m13 尾差判断必须与 k.one 银行家舍入严格一致（20.65 -> 20.6，绝不与 Math.round 20.7 打架）
  const bankerNoDiffHourly = [
    20.65, 0, 0, // k.one -> 20.6（Math.round 会错算成 20.7）
    10, 0, 0,
    10, 0, 0,
    10, 0, 0,
    10, 0, 0,
    10, 0, 0,
    10, 0, 0,
    10, 0, 0,
  ];
  const m13BankerMatch = renderV2Motif(makeBaseView('daily', {
    root: { partial: false, cutoff: '', draw: { motif: 'm13', variant: 0 } },
    metrics: { hours: 90.6, workdays: 11.3 },
    series: { hourly: bankerNoDiffHourly },
  }));
  assert.ok(m13BankerMatch.includes('20.6 小时') && !m13BankerMatch.includes('略有尾差') && m13BankerMatch.includes('8 段覆盖 0–24 点'), 'm13 银行家舍入 20.65 误报尾差');
  const m13BankerLeak = renderV2Motif(makeBaseView('daily', {
    root: { partial: false, cutoff: '', draw: { motif: 'm13', variant: 0 } },
    metrics: { hours: 90.7, workdays: 11.3 },
    series: { hourly: bankerNoDiffHourly },
  }));
  assert.ok(m13BankerLeak.includes('20.6 小时') && m13BankerLeak.includes('各行取整之和略有尾差'), 'm13 银行家舍入 20.65 漏报尾差');

  // (b) m12 右下角工具摘要不截断成省略号
  const m12TwoTools = renderV2Motif(makeBatch2V22View('weekly_7d', {
    root: { draw: { motif: 'm12', variant: 0 } },
    metrics: {
      top_tool: { name: 'Antigravity', share: 0.622 },
      tools: [
        { name: 'Antigravity', hours: 515.8, share: 0.622 },
        { name: 'Claude Code', hours: 300.4, share: 0.364 },
      ],
    },
  }));
  assert.ok(m12TwoTools.includes('主力 Antigravity 62.2%') && !m12TwoTools.includes('…'), 'm12 右下角发生省略号截断');

  // (c) m13 圆章上方标签“跑通率”不截断成“一次跑通…”
  const m13PassStamp = renderV2Motif(makeBaseView('daily', {
    root: { draw: { motif: 'm13', variant: 0 }, hidden: [] },
    metrics: { done: 20, settled: 20, pass_rate: 1.0 },
  }));
  assert.ok(m13PassStamp.includes('>跑通率<') && !m13PassStamp.includes('一次跑通…'), 'm13 圆章标签仍被截断');

  // (d) m01 周报图例色块左移避免贴边
  assert.ok(m01Mustard.includes('x="346" y="501" width="11" height="11"'), 'm01 周报图例色块未左移留白');
});
