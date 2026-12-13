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
      name: '胥可',
      seed: 'SECRET99887766',
      initials: 'XK',
      hidden: false,
      seal: { grid: [1, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 1, 0, 1, 1, 0, 1, 1, 1, 0, 1, 0, 1, 0, 1], style: 'stamp' },
    },
    draw: { motif: 'm01', variant: 0, series: 'poster', style: 'editorial' },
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
      busy_hours: isDaily ? 18.4 : 141.6,
      parallel_avg: isDaily ? 10.1 : 5.8,
      over10_hours: isDaily ? 3.2 : 29.5,
      topics_active: isDaily ? 24 : 88,
      nonstop: isDaily
        ? { hours: 14.5, from: '08:12', to: '22:42', ongoing: false }
        : { hours: 47.5, from: '12-08 02:14', to: '12-10 01:44', ongoing: false },
      nonstop_record: { hours: 47.5, from: '12-08 02:14', to: '12-10 01:44' },
      owner_inputs: isDaily ? 14 : 58,
      minutes_per_input: isDaily ? 253 : 854,
      rounds_per_input: isDaily ? 26.1 : 70.9,
      sleep: { from: '00:30', to: '08:30', away_hours: 8.0, ai_hours: 21.6, done: 48, topics: 11 },
      sleeps: [
        { date: '12-07', ai_hours: 21.4, done: 42 },
        { date: '12-08', ai_hours: 28.6, done: 58 },
        { date: '12-09', ai_hours: 34.2, done: 66 },
      ],
      pass_streak: { current: 124, best_in_period: 186, record: 218, record_at: '12-11' },
      delegation: { lead_share: 0.72, leads: 4, dispatches: 128, topics: 54 },
      deep_think_share: 0.64,
      models_by_hours: [
        { name: 'Gemini 4 Neon', share: 0.45 },
        { name: 'Claude Opus 4.5', share: 0.36 },
        { name: 'GPT-5.3 Codex', share: 0.14 },
        { name: '其他模型', share: 0.05 },
      ],
      tokens: { input: 3820000000, cache_ratio: 0.912, output: 19400000 },
      last_word_at: '00:18',
      weekday_avg: 112.4,
      weekend_avg: 128.6,
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'T1633 covey', share: 0.56 },
          { name: 'EnvReplay', share: 0.24 },
          { name: 'covey-internal', share: 0.13 },
          { name: 'hexwire-gateway', share: 0.07 },
        ],
        hardest: { days: 6, rounds: 148, hours: 68.4 },
      },
      reply: { median_s: 38, p25_s: 16, p75_s: 92, within5_share: 0.91, fastest_s: 6 },
      agree: { picked: 42, counted: 49 },
      answered_by: { owner: 49, butler: 6, lead: 12, auto: 0 },
      hands: { commands: 4820, failed: 312, edits: 1640, files: 418, subagents: 286 },
      fiercest: { commands: 142, subagents: 14, tokens: 62000000 },
      ...overrides.metrics,
    },
  });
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

test('共用工具：0-24 点全覆盖、numUnit 同基线 tspan 与短语平衡防孤字', () => {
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

  // m14：夜间占比条按真实比例绘制（50% 占比时长度严格为满槽一半，而非放大至满格）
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

  // m02：匿名模式下绝不泄漏 owner.seed
  const anonM02 = buildEffectiveV2View(makeV22View('weekly_7d'), {
    draw: { motif: 'm02', variant: 0, series: 'print', style: 'receipt' },
    hideName: true,
  });
  const m02Svg = renderV2Motif(anonM02);
  assert.ok(!m02Svg.includes('SECRET99'), 'm02 匿名模式泄漏了 owner.seed');
  assert.ok(!m02Svg.includes('胥可'), 'm02 匿名模式残留了姓名');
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

test('m24 护照主战场隐私红线：默认显示仓库短名、隐藏姓名换代号、永不印话题号', () => {
  const v22 = makeV22View('weekly_7d');
  const normal = buildEffectiveV2View(v22, {
    draw: { motif: 'm24', variant: 0, series: 'object', style: 'passport' },
    hideName: false,
  });
  const normalSvg = renderV2Motif(normal);
  assert.ok(normalSvg.includes('covey') && normalSvg.includes('EnvReplay'), 'm24 默认模式未显示仓库短名');
  assert.ok(!normalSvg.includes('T1633'), 'm24 泄漏了话题号 T1633');

  const hidden = buildEffectiveV2View(v22, {
    draw: { motif: 'm24', variant: 0, series: 'object', style: 'passport' },
    hideName: true,
  });
  const hiddenSvg = renderV2Motif(hidden);
  assert.ok(hiddenSvg.includes('仓库 A') && hiddenSvg.includes('仓库 B'), 'm24 隐藏姓名未替换成代号');
  for (const secret of ['covey', 'EnvReplay', 'covey-internal', 'hexwire-gateway', 'T1633', '胥可']) {
    assert.ok(!hiddenSvg.includes(secret), `m24 隐藏姓名仍泄漏敏感词：${secret}`);
  }
});

test('10 款标杆实物在 motifs.json 中抽签权重适度提升', () => {
  const cat = JSON.parse(fs.readFileSync(path.join(WEB_V2_DIR, 'motifs.json'), 'utf8'));
  const topSet = new Set(TOP10_OBJECTS);
  const avg = (arr) => arr.reduce((a, b) => a + b, 0) / arr.length;
  const topAvg = avg(cat.motifs.filter((m) => topSet.has(m.id)).map((m) => (m.weights.daily + m.weights.weekly_7d) / 2));
  const restAvg = avg(cat.motifs.filter((m) => !topSet.has(m.id)).map((m) => (m.weights.daily + m.weights.weekly_7d) / 2));
  assert.ok(topAvg > restAvg * 1.25, `10 款标杆实物平均权重 (${topAvg.toFixed(2)}) 相对其余母题 (${restAvg.toFixed(2)}) 提升不足`);
});
