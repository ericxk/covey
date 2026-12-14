// 战报 v2.2 后 10 款实物海报（m20–m22/m25/m27–m32）、文案库过头说法清零与 7 处小清理专项单测
// 运行：npm run test:usage-report-v22-b
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';

import { buildEffectiveV2View } from '../client/src/cv/usageReportV2.ts';
import { registeredV2Motifs, renderV2Motif } from '../client/src/cv/usageReportV2Motifs.ts';

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const WEB_DIR = path.resolve(SCRIPT_DIR, '..');
const REPO_DIR = path.resolve(WEB_DIR, '..');
const CORE_V2_DIR = path.join(REPO_DIR, 'covey/assets/usage_report/v2');
const WEB_V2_DIR = path.join(WEB_DIR, 'client/src/cv/usage-report/v2');
const TARGET_10 = ['m20', 'm21', 'm22', 'm25', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32'];

// 与 covey/core/report_copy.py OVERCLAIM / RELEASED / STALE 保持逐项一致
const OVERCLAIM_RE = /省[出下了]|多赚|攒出|白捡|一个人干|顶了?\s*(?:\{workdays\}|[\d.]+)|完成率|干干净净|[没不零]返工|全收尾|一次过|准点|睡|没熬|熬夜|醒来|睁眼|无人值守|没人盯|整夜|通宵|没停过|收成[品果]|休假|请假|度假/gu;
const STALE_RE = /赋能|助力|见证|征程|旅程|陪伴|硬核|狂飙|燃爆|炸裂|封神|王者|之王|天花板|一骑绝尘|拉满|满满|妥妥|默默|兢兢业业|不辞辛劳|生产力怪兽|稀有度|百分位|大神|打败了|击败了|超过了?\s*[\d.]+\s*%\s*的(?:用户|人)/u;
const CJK_DIGIT_GLUE_RE = /[\u4e00-\u9fff][0-9]|[0-9][\u4e00-\u9fff]/u;

function makeBaseView(period = 'weekly_7d', overrides = {}) {
  const isDaily = period === 'daily';
  const hourly = Array.from({ length: 24 }, (_, h) => (h === 2 ? 14.1 : h >= 9 && h <= 18 ? 7.8 : h < 7 ? 6.2 : 4.5));
  const days = [
    { date: '2026-12-07', weekday: '周一', hours: 82.5, done: 476, night: 28.0, peak: 12, weekend: false },
    { date: '2026-12-08', weekday: '周二', hours: 128.0, done: 561, night: 36.2, peak: 15, weekend: false },
    { date: '2026-12-09', weekday: '周三', hours: 143.5, done: 709, night: 42.1, peak: 18, weekend: false },
    { date: '2026-12-10', weekday: '周四', hours: 117.3, done: 595, night: 35.0, peak: 20, weekend: false },
    { date: '2026-12-11', weekday: '周五', hours: 109.7, done: 536, night: 30.1, peak: 16, weekend: false },
    { date: '2026-12-12', weekday: '周六', hours: 185.4, done: 869, night: 59.0, peak: 19, weekend: true },
    { date: '2026-12-13', weekday: '周日', hours: 65.9, done: 417, night: 40.0, peak: 13, weekend: true },
  ];
  const matrix = days.map((d, di) => Array.from(
    { length: 24 },
    (_, h) => Number(((d.hours / 24) * (h === (di * 3) % 24 ? 2.1 : 0.85)).toFixed(2)),
  ));
  return {
    v: 2,
    period,
    mode: 'live',
    fallback: '',
    date_key: '2026-12-13',
    since: isDaily ? '2026-12-12' : '2026-12-07',
    until: isDaily ? '2026-12-12' : '2026-12-13',
    partial: !isDaily,
    cutoff: isDaily ? '24:00' : '14:09',
    label: isDaily ? '日报 · 2026.12.12' : '近 7 天周报 · 12.07–12.13*',
    footnote: isDaily ? '' : '* 12.13 截至 14:09',
    generated_at: 1797142173,
    owner: {
      name: '测试用户',
      seed: 'DEMO_SEED_2256',
      hidden: false,
      seal: { grid: ['10101', '01110', '11011', '01110', '10101'], shape: 'square' },
    },
    draw: { seed: 1, nonce: 0, motif: 'm20', name: '和风文库书腰', series: 'art', series_name: '经典平面艺术流派', variant: 0 },
    hidden: [],
    no_interrupt: false,
    metrics: {
      days: isDaily ? 1 : 7,
      active_days: isDaily ? 1 : 7,
      hours: isDaily ? 185.4 : 832.2,
      workdays: isDaily ? 23.2 : 104.0,
      done: isDaily ? 869 : 4163,
      settled: isDaily ? 871 : 4214,
      created: isDaily ? 874 : 4242,
      stopped: isDaily ? 2 : 51,
      pass_rate: isDaily ? 0.9977 : 0.9879,
      peak: isDaily ? 19 : 20,
      peak_at: isDaily ? '19:51' : '周四 00:02',
      night_hours: isDaily ? 59.0 : 270.4,
      night_days: isDaily ? 1 : 7,
      weekend_hours: isDaily ? 185.4 : 251.2,
      questions: isDaily ? 38 : 260,
      ask_every: isDaily ? 23.0 : 16.3,
      streak: isDaily ? 57 : 58,
      best_day: { date: '2026-12-12', weekday: '周六', hours: 185.4 },
      hot_hour: 2,
      tools: [
        { name: 'Antigravity', share: 0.6232 },
        { name: 'Claude Code', share: 0.3658 },
      ],
      top_tool: { name: 'Antigravity', share: 0.6232 },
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
        title: '一天折合 23.2 个工作日',
        sub: 'AI 合计跑了 185.4 小时，一次跑通率 99.8%。',
      },
      caption: { id: 's01', voice: '实话实说', text: '本周累计运行 832.2 小时。' },
      quip: null,
    },
    ...overrides.root,
  };
}

function makeV22View(period = 'weekly_7d', overrides = {}) {
  const isDaily = period === 'daily';
  return makeBaseView(period, {
    ...overrides,
    metrics: {
      busy_hours: isDaily ? 24.0 : 152.5,
      parallel_avg: isDaily ? 7.7 : 5.5,
      over10_hours: isDaily ? 7.4 : 19.2,
      topics_active: isDaily ? 186 : 774,
      nonstop: isDaily
        ? { hours: 24.0, from: '12-12 00:00', to: '12-13 00:00', ongoing: false }
        : { hours: 47.5, from: '12-11 10:50', to: '12-13 10:18', ongoing: false },
      nonstop_record: { hours: 111.9, from: '11-25 10:08', to: '11-30 02:03' },
      owner_inputs: isDaily ? 174 : 972,
      minutes_per_input: isDaily ? 63.9 : 51.4,
      rounds_per_input: isDaily ? 5.0 : 4.4,
      sleep: { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 36.1, done: 134, topics: 38 },
      sleeps: [
        { date: '2026-12-07', from: '00:49', to: '07:10', away_hours: 6.3, ai_hours: 16.6, done: 84, topics: 25 },
        { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 36.1, done: 134, topics: 38 },
      ],
      last_word_at: '02:14',
      night_share: isDaily ? 0.3182 : 0.3249,
      weekday_avg: 102.1,
      weekend_avg: 91.0,
      pass_streak: { current: 320, best_in_period: 663, record: 940, record_at: '12-08 17:25' },
      delegation: isDaily
        ? { lead_share: 0.7783, leads: 7, dispatches: 193, topics: 150 }
        : { lead_share: 0.7334, leads: 9, dispatches: 865, topics: 675 },
      wow: isDaily
        ? null
        : {
            hours: { this: 832.2, last: 646.7, change: 0.2868 },
            created: { this: 4242, last: 3586, change: 0.1829 },
            inputs: { this: 972, last: 1282, change: -0.2418 },
          },
      deep_think_share: 0.995,
      models_by_hours: [
        { name: 'Gemini 4 Neon', share: 0.6246 },
        { name: 'Opus', share: 0.3651 },
      ],
      tokens: { input: 6982783138, cache_ratio: 0.9722, output: 35080720, untracked: 1 },
      reply: { count: 37, median_s: 149.8, p25_s: 102.5, p75_s: 518.2, within5_share: 0.7027, fastest_s: 11.3, slowest_s: 18448.2 },
      agree: { picked: 32, counted: 44 },
      answered_by: { owner: 37, butler: 0, lead: 0, auto: 0 },
      hands: { commands: 4820, failed: 312, edits: 1640, files: 418, subagents: 286, untracked: 0 },
      fiercest: { commands: 215, subagents: 14, tokens: 62000000 },
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'repo-alpha', code: '仓库 A', share: 0.6207 },
          { name: 'repo-beta', code: '仓库 B', share: 0.1356 },
        ],
        unassigned: 0.0493,
        count: 14,
        hardest: { days: 5, rounds: 116, hours: 14.2 },
      },
      records: isDaily
        ? [
            { key: 'hours', value: 185.4, previous: 153.2, previous_date: '2026-11-24' },
            { key: 'created', value: 874, previous: 730, previous_date: '2026-12-09' },
          ]
        : [{ key: 'created', value: 4242, previous: 3818, previous_date: '2026-12-06' }],
      near_records: isDaily
        ? [{ key: 'peak', value: 19, record: 20, record_date: '2026-12-10' }]
        : [],
      ...overrides.metrics,
    },
  });
}

test('copy_bank.json 5 周期文案库过头词/AI 味/禁用词清零，且打破满屏工时', () => {
  const coreBank = JSON.parse(fs.readFileSync(path.join(CORE_V2_DIR, 'copy_bank.json'), 'utf8'));
  const webBank = JSON.parse(fs.readFileSync(path.join(WEB_V2_DIR, 'copy_bank.json'), 'utf8'));
  assert.deepEqual(webBank, coreBank, 'web 镜像 copy_bank.json 与核心资产不一致');

  const banned = coreBank.assist_live_quip.post_validation.banned_words;
  const allEntries = [...coreBank.poster_templates, ...coreBank.share_captions];
  assert.equal(coreBank.poster_templates.length, 96);
  assert.equal(coreBank.share_captions.length, 60);
  // 5 个周期均具备图上短句与配文
  for (const p of ['daily', '7d', '30d', '90d', 'all']) {
    assert.ok(coreBank.poster_templates.filter((e) => e.period === p).length >= 10, `poster_templates 缺少 ${p} 周期足够条目`);
    assert.ok(coreBank.share_captions.filter((e) => e.period === p).length >= 6, `share_captions 缺少 ${p} 周期足够条目`);
  }
  // 打破满屏工时：含工时/工作日的图上短句占比严格低于 20%
  const hoursPosters = coreBank.poster_templates.filter(
    (e) => (e.prints || []).includes('hours') || /\{hours\}|\{workdays\}/u.test(`${e.title} ${e.sub}`),
  );
  assert.ok(hoursPosters.length / coreBank.poster_templates.length < 0.2, `工时类图上短句占比过高：${hoursPosters.length}/${coreBank.poster_templates.length}`);

  for (const entry of allEntries) {
    const pieces = [entry.title, entry.sub, entry.text].filter(Boolean);
    for (const piece of pieces) {
      OVERCLAIM_RE.lastIndex = 0;
      for (const hit of piece.matchAll(OVERCLAIM_RE)) {
        const released = entry.story === 'nonstop' && hit[0] === '没停过';
        assert.ok(released, `${entry.id} 命中过头说法「${hit[0]}」：${piece}`);
      }
      assert.doesNotMatch(piece, STALE_RE, `${entry.id} 命中 AI 味空词：${piece}`);
      assert.ok(!piece.includes('你'), `${entry.id} 不应使用第二人称“你”：${piece}`);
      for (const word of banned) {
        assert.ok(!piece.includes(word), `${entry.id} 含禁用词「${word}」：${piece}`);
      }
      assert.doesNotMatch(piece, CJK_DIGIT_GLUE_RE, `${entry.id} 存在中数字紧贴：${piece}`);
    }
  }
});

test('后 10 款实物海报（m20–m22/m25/m27–m32）：v2.2 富数据与纯 v2.1 双态、全配色稳定渲染且遵守排版底线', () => {
  const cases = [
    ['weekly_v22', makeV22View('weekly_7d')],
    ['daily_v22', makeV22View('daily')],
    ['weekly_v21', makeBaseView('weekly_7d')],
    ['daily_v21', makeBaseView('daily')],
  ];
  for (const [label, base] of cases) {
    for (const id of TARGET_10) {
      const variants = id === 'm30' ? [0, 1, 2] : [0, 1];
      for (const variant of variants) {
        const svg = renderV2Motif({ ...base, draw: { ...base.draw, motif: id, variant } });
        assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'), `${label}/${id}/v${variant} SVG 不合法`);
        assert.ok(svg.includes(`data-motif="${id}"`), `${label}/${id} 缺少 data-motif`);
        assert.ok(!/\bNaN\b|\bundefined\b/.test(svg), `${label}/${id}/v${variant} 出现 NaN 或 undefined`);
        assert.doesNotMatch(svg, CJK_DIGIT_GLUE_RE, `${label}/${id}/v${variant} 存在中数字紧贴`);
        assert.ok(svg.includes('<tspan'), `${label}/${id} 未使用 numUnit 同基线 tspan 合排`);
      }
    }
  }

  // 23 点单峰日报：10 款全部可见 23 点或 21–24 点数据，且 m25 单峰不造假次峰
  const daily23 = makeBaseView('daily', {
    root: { partial: false, cutoff: '24:00', hidden: ['night_hours', 'peak', 'streak'] },
    metrics: { hours: 4.8, workdays: 0.6, done: 0, created: 3, stopped: 0, settled: 0, pass_rate: null, hot_hour: 23 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0)) },
  });
  for (const id of TARGET_10) {
    const svg = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: id, variant: 0 } });
    assert.ok(svg.includes('21–24') || svg.includes('23–24') || svg.includes('23:00–24:00') || svg.includes('23 点'), `${id} 23 点单峰丢失峰时读数`);
    assert.ok(!svg.includes('完成 0 轮') && !svg.includes('做完 0 轮'), `${id} 在 done=0 时误印 0 轮`);
  }
  const m25Single = renderV2Motif({ ...daily23, draw: { ...daily23.draw, motif: 'm25', variant: 0 } });
  assert.ok(m25Single.includes('主峰') && !m25Single.includes('次峰'), 'm25 单峰场景不应伪造次峰');

  // 稀疏 3 天周报 + 超长英文名：不出现“七日/全周”，无报错
  const sparse3d = makeBaseView('weekly_7d', {
    root: {
      since: '2026-12-11',
      until: '2026-12-13',
      partial: true,
      cutoff: '11:36',
      label: '近 3 天周报 · 12.11–12.13*',
      owner: {
        name: 'MAXIMILIAN WANG',
        seed: 'DEMO_SEED_LONG',
        hidden: false,
        seal: { grid: ['10101', '01110', '11011', '01110', '10101'], shape: 'square' },
      },
      hidden: ['night_hours', 'peak', 'streak'],
    },
    metrics: {
      days: 3,
      active_days: 2,
      hours: 6.4,
      workdays: 0.8,
      done: 0,
      created: 5,
      settled: 0,
      pass_rate: null,
      best_day: { date: '2026-12-11', weekday: '周五', hours: 4.2 },
    },
    series: {
      hourly: Array.from({ length: 24 }, (_, h) => (h === 15 ? 4.2 : 0)),
      days: [
        { date: '2026-12-11', weekday: '周五', hours: 4.2, done: 0, night: 0, peak: 1, weekend: false },
        { date: '2026-12-12', weekday: '周六', hours: 0, done: 0, night: 0, peak: 0, weekend: true },
        { date: '2026-12-13', weekday: '周日', hours: 2.2, done: 0, night: 0, peak: 1, weekend: true },
      ],
      matrix: [
        Array.from({ length: 24 }, (_, h) => (h === 15 ? 4.2 : 0)),
        Array.from({ length: 24 }, () => 0),
        Array.from({ length: 24 }, (_, h) => (h === 10 ? 2.2 : 0)),
      ],
    },
  });
  for (const id of TARGET_10) {
    const svg = renderV2Motif({ ...sparse3d, draw: { ...sparse3d.draw, motif: id, variant: 1 } });
    assert.ok(!svg.includes('七日') && !svg.includes('全周'), `${id} 在 3 天稀疏周报中误印七日或全周`);
    assert.ok(svg.includes('11:36'), `${id} 在未完结周报中丢失截至时间`);
  }
  const m31HiddenPeak = renderV2Motif({ ...sparse3d, draw: { ...sparse3d.draw, motif: 'm31', variant: 1 } });
  assert.ok(m31HiddenPeak.includes('折合工作日') && !m31HiddenPeak.includes('同时峰值'), 'm31 隐藏 peak 时中栏标题与数值口径错配');
  const m32HiddenPeak = renderV2Motif({ ...sparse3d, draw: { ...sparse3d.draw, motif: 'm32', variant: 1 } });
  assert.ok(m32HiddenPeak.includes('记 · 活跃出勤') && !m32HiddenPeak.includes('记 · 并行峰值'), 'm32 隐藏 peak 时左宜记标题口径错配');
});

test('后 10 款关键实物结构与 v2.2 接入检查（m20/m21/m22/m27/m28/m29/m30/m31/m32）', () => {
  const wkV22 = makeV22View('weekly_7d');
  const dayV22 = makeV22View('daily');

  // m20 书腰接入 records（写出具体项名），且去掉山脊改章节目录
  const m20Day = renderV2Motif({ ...dayV22, draw: { ...dayV22.draw, motif: 'm20', variant: 0 } });
  assert.ok(m20Day.includes('工时等 2 项破纪录') && m20Day.includes('目次'), 'm20 未接入具体 records 项名或缺少章节目录');

  // m21 建筑蓝图保留中线标值与黄色引线
  const m21Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm21', variant: 0 } });
  assert.ok(m21Wk.includes('中线') && m21Wk.includes('角签署名') && m21Wk.includes('破纪录'), 'm21 缺少中线标值、角签或破纪录接入');

  // m22 撕角手账含手画双圈与 v2.2 摘录
  const m22Day = renderV2Motif({ ...dayV22, draw: { ...dayV22.draw, motif: 'm22', variant: 0 } });
  assert.ok(m22Day.includes('<ellipse') && m22Day.includes('工时等 2 项破纪录'), 'm22 缺少手画圈注或 records 接入');

  // m27 示波器屏外刻单格小时档位与周对比
  const m27Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm27', variant: 0 } });
  assert.ok(m27Wk.includes('纵轴 1 格') && m27Wk.includes('较前 7 天工时') && m27Wk.includes('+28.7%'), 'm27 缺少单格档位或 wow 接入');

  // m28 掌机全进屏且带每格小时刻度、方向键与 SELECT/START
  const m28Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm28', variant: 0 } });
  assert.ok(m28Wk.includes('每格 =') && m28Wk.includes('SELECT') && m28Wk.includes('START'), 'm28 缺少格值刻度或掌机实体按键');

  // m29 老式打印终端列出同时峰值与最久单日两条记录
  const m29Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm29', variant: 0 } });
  assert.ok(m29Wk.includes('同时峰值') && m29Wk.includes('最久单日') && m29Wk.includes('20 个 AI'), 'm29 缺少双峰实测对照表');

  // m30 翻牌时刻表接入 delegation（注明占工时）与截至时刻
  const m30Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm30', variant: 0 } });
  assert.ok(m30Wk.includes('COVEY 翻牌时刻表') && m30Wk.includes('截至 14:09') && m30Wk.includes('负责人派活占工时'), 'm30 缺少翻牌结构或 delegation/截至标注');

  // m31 透底考勤打孔卡标清图例与未来斜线
  const m31Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm31', variant: 0 } });
  assert.ok(m31Wk.includes('空位 0') && m31Wk.includes('斜线=未到') && m31Wk.includes('活跃话题'), 'm31 缺少透底图例或 topics_active 接入');

  // m32 撕页台历守住 cy=47 / y=86 / 本周最忙日，日报红圈圈出峰时
  const m32Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm32', variant: 0 } });
  assert.ok(m32Wk.includes('cy="47"') && m32Wk.includes('y="86"') && m32Wk.includes('本周最忙日'), 'm32 顶带装订孔或最忙日契约缺失');
  const m32Day = renderV2Motif({ ...dayV22, draw: { ...dayV22.draw, motif: 'm32', variant: 0 } });
  assert.ok(m32Day.includes('<ellipse'), 'm32 日报未在刻度上圈出峰时');
});

test('7 处审查与烟测小清理全量验证（registry/m16/m17/m18/m19/README+TS/CSS）', () => {
  // 1. registry.js：owner.hidden=true 时即使未清空 owner.name，32 套模板均在入口统一置空且不改原对象
  const leaky = makeV22View('weekly_7d', {
    root: {
      owner: {
        name: '鿍鿎探针',
        seed: 'SECRET_SEED_777',
        hidden: true,
        seal: { grid: ['10101', '01110', '11011', '01110', '10101'], shape: 'square' },
      },
    },
  });
  for (const id of registeredV2Motifs()) {
    const svg = renderV2Motif({ ...leaky, draw: { ...leaky.draw, motif: id, variant: 0 } });
    assert.ok(!svg.includes('鿍鿎探针') && !svg.includes('鿍'), `${id} 在 owner.hidden=true 时仍泄漏未清空姓名`);
    assert.ok(!svg.includes('SECRET_SEED_777'), `${id} 在 owner.hidden=true 时泄漏个人种子`);
  }
  assert.equal(leaky.owner.name, '鿍鿎探针', 'renderMotif 不应原地修改调用方的 view.owner');

  // 2. m16.js：改准文件计数说法并删除矛盾的 Codex 脚注
  const m16Svg = renderV2Motif({ ...makeV22View('daily'), draw: { ...makeV22View('daily').draw, motif: 'm16', variant: 0 } });
  assert.ok(!m16Svg.includes('不含 Codex'), 'm16 仍残留与后端矛盾的 Codex 脚注');
  assert.ok(m16Svg.includes('各轮改文件合计') && m16Svg.includes('按轮相加'), 'm16 文件计数口径未按轮累加改准');

  // 3. m17.js：record_at 统一格式化为 MM.DD HH:MM
  const m17Day = renderV2Motif(makeV22View('daily', {
    root: { partial: false, cutoff: '24:00', draw: { motif: 'm17', variant: 0 } },
    metrics: { pass_streak: { current: 320, best_in_period: 663, record: 940, record_at: '12-08 17:25' } },
  }));
  assert.ok(m17Day.includes('创于 12.08 17:25') && !m17Day.includes('12-08 17:25'), 'm17 record_at 未统一为 MM.DD HH:MM');
  const m17Iso = renderV2Motif(makeV22View('daily', {
    root: { partial: false, cutoff: '24:00', draw: { motif: 'm17', variant: 0 } },
    metrics: { pass_streak: { current: 320, best_in_period: 663, record: 940, record_at: '2026-12-08 17:25' } },
  }));
  assert.ok(m17Iso.includes('创于 12.08 17:25'), 'm17 兼容 YYYY-MM-DD HH:MM 失败');

  // 4. m18.js：读 answered_by.owner 前检查 hidden
  const m18HiddenAns = renderV2Motif(makeV22View('daily', {
    root: { hidden: ['answered_by', 'agree'], draw: { motif: 'm18', variant: 0 } },
    metrics: {
      questions: 38,
      reply: { count: 37, median_s: 149.8, fastest_s: 11.3 },
      answered_by: { owner: 999, butler: 0, lead: 0, auto: 0 },
    },
  }));
  assert.ok(!m18HiddenAns.includes('999 件') && m18HiddenAns.includes('37 件'), 'm18 在 answered_by 隐藏时仍读取了 answered_by.owner');

  // 5. m19.js：sleeps 为空数组或全被过滤掉时，柱图标题回退到 0–7 点口径
  const m19EmptySleeps = renderV2Motif(makeV22View('weekly_7d', {
    root: { draw: { motif: 'm19', variant: 0 } },
    metrics: { sleeps: [{ date: '2026-12-12', ai_hours: 0 }] },
  }));
  assert.ok(!m19EmptySleeps.includes('各晚睡后 AI 工时') && m19EmptySleeps.includes('近 7 晚 0–7 点工时'), 'm19 sleeps 过滤为空时柱图标题失配');

  // 6. README.md 与 usageReportV2.ts 同步了 v2.2 字段契约
  const readme = fs.readFileSync(path.join(CORE_V2_DIR, 'README.md'), 'utf8');
  const tsSrc = fs.readFileSync(path.join(WEB_DIR, 'client/src/cv/usageReportV2.ts'), 'utf8');
  for (const field of ['busy_hours', 'topics_active', 'nonstop', 'pass_streak', 'delegation', 'wow', 'battlefield', 'records', 'near_records']) {
    assert.ok(readme.includes(field), `README.md 缺少 v2.2 字段说明：${field}`);
    assert.ok(tsSrc.includes(`${field}?:`), `usageReportV2.ts 缺少 v2.2 可选类型声明：${field}`);
  }

  // 7. usageReport.css：手机端「隐藏姓名」整行点击高度 >= 44px（var(--hit)）
  const cssSrc = fs.readFileSync(path.join(WEB_DIR, 'client/src/cv/usageReport.css'), 'utf8');
  const root = postcss.parse(cssSrc, { from: 'cv/usageReport.css' });
  let phoneHitDeclared = false;
  let coarseHitDeclared = false;
  root.walkRules((rule) => {
    const hasToggle = rule.selectors.some((s) => s.trim() === '.cv .ur-hide-toggle');
    if (!hasToggle) return;
    let inPhoneLayer = false;
    let mediaParams = '';
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer' && p.params.trim() === 'phone') inPhoneLayer = true;
      if (p.type === 'atrule' && p.name === 'media') mediaParams = p.params.trim();
    }
    if (!inPhoneLayer) return;
    rule.each((decl) => {
      if (decl.type === 'decl' && decl.prop === 'min-height' && decl.value.trim() === 'var(--hit)') {
        if (mediaParams.includes('max-width: 767px')) phoneHitDeclared = true;
        if (mediaParams.includes('pointer: coarse')) coarseHitDeclared = true;
      }
    });
  });
  assert.ok(phoneHitDeclared, 'usageReport.css 手机端（max-width: 767px）未给 .cv .ur-hide-toggle 设 min-height: var(--hit)');
  assert.ok(coarseHitDeclared, 'usageReport.css 触屏端（pointer: coarse）未给 .cv .ur-hide-toggle 设 min-height: var(--hit)');
});

test('buildEffectiveV2View 隐藏姓名在后 10 款海报上零泄漏', () => {
  const rich = makeV22View('weekly_7d');
  for (const id of TARGET_10) {
    const anon = buildEffectiveV2View(rich, {
      draw: { ...rich.draw, motif: id, variant: 0 },
      hideName: true,
    });
    const svg = renderV2Motif(anon);
    assert.ok(!svg.includes('测试用户') && !svg.includes('DEMO_SEED_2256'), `${id} 匿名态泄漏姓名或种子`);
  }
});

test('独立审查 8 条必改项与高价值细节回归锁定', () => {
  const wkV22 = makeV22View('weekly_7d');
  const dayV22 = makeV22View('daily');

  // #2 纪录项名写具体项（不把“刷新 N 项纪录”贴总工时旁）；周报旧纪录写 7 天窗口而非单日
  for (const id of ['m30', 'm31']) {
    const wkSvg = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: id, variant: 0 } });
    assert.ok(wkSvg.includes('新开轮次破纪录') && !wkSvg.includes('刷新 1 项纪录'), `${id} 周报未写明具体纪录项名`);
    const daySvg = renderV2Motif({ ...dayV22, draw: { ...dayV22.draw, motif: id, variant: 0 } });
    assert.ok(daySvg.includes('工时等 2 项破纪录') && !daySvg.includes('刷新 2 项纪录'), `${id} 多项纪录未写首项+项数`);
  }
  const m27DayRec = renderV2Motif(makeV22View('daily', { root: { draw: { motif: 'm27', variant: 0 }, hidden: ['wow'] } }));
  assert.ok(m27DayRec.includes('刷新个人纪录') && m27DayRec.includes('工时等 2 项') && !m27DayRec.includes('纪录触发'), 'm27 多项纪录标题或项名不对');
  assert.ok(m27DayRec.includes('超 11.24 的 153.2 小时'), 'm27 日报旧纪录未带数值与单位');
  for (const id of ['m20', 'm21', 'm22', 'm29']) {
    const wkSvg = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: id, variant: 0 } });
    assert.ok(wkSvg.includes('11.30–12.06'), `${id} 周报旧纪录未写出 7 天窗口起止`);
    assert.ok(!wkSvg.includes('超过 12.06 的'), `${id} 周报旧纪录仍写成单日`);
  }
  const m22Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm22', variant: 0 } });
  assert.ok(m22Wk.includes('3,818 轮'), 'm22 周报旧纪录缺少单位');

  // #3 done=0 时 m27 标题改“新开轮次”、收版不写“进行中”；m27/m31/m32/m22 收版无完成统一“尚无完成轮次”，m31 仅 stopped>0 才印停住
  const closedDone0 = makeBaseView('daily', {
    root: { partial: false, cutoff: '24:00', hidden: ['wow', 'records', 'near_records', 'busy_hours', 'peak', 'night_hours', 'streak'] },
    metrics: { hours: 4.8, workdays: 0.6, done: 0, created: 5, stopped: 0, settled: 0, pass_rate: null, hot_hour: 23 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 23 ? 4.8 : 0)) },
  });
  const m27Closed0 = renderV2Motif({ ...closedDone0, draw: { ...closedDone0.draw, motif: 'm27', variant: 0 } });
  assert.ok(m27Closed0.includes('新开轮次') && m27Closed0.includes('尚无完成轮次') && !m27Closed0.includes('累计完工轮次') && !m27Closed0.includes('进行中'), 'm27 done=0 收版文案错误');
  const m31ZeroStop = renderV2Motif({ ...closedDone0, draw: { ...closedDone0.draw, motif: 'm31', variant: 0 } });
  assert.ok(m31ZeroStop.includes('尚无完成轮次') && !m31ZeroStop.includes('停住 0 轮') && m31ZeroStop.includes('1 个钟点'), 'm31 stopped=0 收版口径不对');
  const m31Live0 = renderV2Motif({ ...closedDone0, partial: true, cutoff: '15:06', draw: { ...closedDone0.draw, motif: 'm31', variant: 0 } });
  assert.ok(m31Live0.includes('任务推进中') && !m31Live0.includes('/ 24'), 'm31 今日实时未写任务推进中或写死分母 24');
  const m31HasStop = renderV2Motif({ ...closedDone0, metrics: { ...closedDone0.metrics, stopped: 3 }, draw: { ...closedDone0.draw, motif: 'm31', variant: 0 } });
  assert.ok(m31HasStop.includes('已停住 3 轮'), 'm31 stopped>0 时未显示停住轮数');
  for (const id of ['m22', 'm32']) {
    const svg = renderV2Motif({ ...closedDone0, draw: { ...closedDone0.draw, motif: id, variant: 0 } });
    assert.ok(svg.includes('尚无完成轮次') && !svg.includes('暂未收口'), `${id} 收版 done=0 未统一尚无完成轮次`);
  }

  // #4 m27 纵轴 1 格 × 4 与量程上限完全吻合；#5 稀疏周报铭牌不写死 7D
  for (const peakVal of [14.1, 4.8, 2.1]) {
    const dv = makeBaseView('daily', {
      series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 10 ? peakVal : 0)) },
    });
    const svg = renderV2Motif({ ...dv, draw: { ...dv.draw, motif: 'm27', variant: 0 } });
    const mDiv = /纵轴 1 格 = ([0-9.]+) 小时/.exec(svg);
    const mCap = /量程 0–([0-9.]+) 小时/.exec(svg);
    assert.ok(mDiv && mCap, `m27 缺少格值或量程（peak=${peakVal}）`);
    assert.ok(Math.abs(Number(mDiv[1]) * 4 - Number(mCap[1])) < 1e-6, `m27 格值 ${mDiv[1]}×4 != 上限 ${mCap[1]}`);
  }
  const m27Sparse3 = renderV2Motif(makeBaseView('weekly_7d', {
    root: { since: '2026-12-11', until: '2026-12-13', draw: { motif: 'm27', variant: 0 } },
    metrics: { days: 3, active_days: 2 },
    series: { days: makeBaseView('weekly_7d').series.days.slice(0, 3) },
  }));
  assert.ok(m27Sparse3.includes('台式示波器 · 3D') && !m27Sparse3.includes('台式示波器 · 7D'), 'm27 3 天周报误印 7D');

  // #6 m29 隐藏峰值时周报不写单日 date_key、不与主数右侧“完成 N 轮”或第 3 行重复，且周报纪录印旧值
  const m29HiddenPk = renderV2Motif(makeV22View('weekly_7d', {
    root: { hidden: ['peak'], draw: { motif: 'm29', variant: 0 } },
  }));
  assert.ok(!m29HiddenPk.includes('新开总量') && !m29HiddenPk.includes('完成轮次'), 'm29 隐藏峰值第 1 行仍与主数或第 3 行重复');
  assert.ok(m29HiddenPk.includes('原 11.30–12.06（3,818）'), 'm29 周报旧纪录缺少旧值');
  const m29Sparse0 = renderV2Motif(makeBaseView('weekly_7d', {
    root: { since: '2026-12-11', until: '2026-12-13', hidden: ['peak'], draw: { motif: 'm29', variant: 0 } },
    metrics: { days: 3, active_days: 2, done: 0, created: 5 },
    series: { days: makeBaseView('weekly_7d').series.days.slice(0, 3) },
  }));
  assert.ok(m29Sparse0.includes('活跃天数') && m29Sparse0.includes('12.11–12.13') && !m29Sparse0.includes('新开总量'), 'm29 done=0 隐藏峰值仍重复新开或误加合计');

  // #7 copy_bank 无 AI 味与过头词，且全部 4 款新图（m33–m36）在各周期与边界态稳定渲染、WCAG 达标、零隐私泄漏
  const srgb = (hex) => {
    const h = hex.replace('#', '');
    const lin = (v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 0.2126 * lin(parseInt(h.slice(0, 2), 16) / 255)
      + 0.7152 * lin(parseInt(h.slice(2, 4), 16) / 255)
      + 0.0722 * lin(parseInt(h.slice(4, 6), 16) / 255);
  };
  const ratioOf = (a, b) => {
    const la = srgb(a), lb = srgb(b);
    return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
  };
  for (const id of ['m33', 'm34', 'm35', 'm36']) {
    const info = globalThis.CoveyReport.info(id);
    assert.ok(info && info.palettes.length === 2, `${id} 应注册 2 组配色`);
    for (const p of info.palettes) {
      assert.ok(ratioOf(p.ink, p.paper) >= 4.5, `${id}/${p.name} ink/paper 对比度不足`);
      assert.ok(ratioOf(p.muted, p.paper) >= 4.5, `${id}/${p.name} muted/paper 对比度不足`);
      assert.ok(ratioOf(p.accent, p.paper) >= 4.5, `${id}/${p.name} accent/paper 对比度不足`);
      assert.ok(ratioOf(p.band_ink, p.band) >= 4.5, `${id}/${p.name} band_ink/band 对比度不足`);
    }
  }

  // m33 话题单行本：支持超大轮次，绝不印话题标题，隐藏姓名零泄漏
  const bookView = makeV22View('weekly_7d', {
    metrics: { book: { rounds: 116, days: 5, hours: 14.2, since: '2026-12-08', until: '2026-12-12' } },
  });
  for (const v of [0, 1]) {
    const svg = renderV2Motif({ ...bookView, draw: { ...bookView.draw, motif: 'm33', variant: v } });
    assert.ok(svg.includes('data-motif="m33"') && svg.includes('话题单行本') && svg.includes('116'));
    assert.ok(!/\bNaN\b|\bundefined\b|linearGradient|radialGradient|font-style="italic"/i.test(svg));
    assert.doesNotMatch(svg, CJK_DIGIT_GLUE_RE);
  }
  const bigBookSvg = renderV2Motif(makeV22View('rolling_90d', {
    metrics: { book: { rounds: 520, days: 19, hours: 210.5, since: '2026-11-01', until: '2026-12-02' } },
    root: { draw: { motif: 'm33', variant: 0 } },
  }));
  assert.ok(bigBookSvg.includes('520') && bigBookSvg.includes('连续 19 天'));

  // m34 最忙那天的红圈：7/30/59 天自适应、并列峰值如实标出、0 工时天空心环、跨月双色
  const m34Wk = renderV2Motif({ ...wkV22, draw: { ...wkV22.draw, motif: 'm34', variant: 0 } });
  assert.ok(m34Wk.includes('data-motif="m34"') && m34Wk.includes('偏偏是周六') && m34Wk.includes('185.4'));
  const tiedDays = wkV22.series.days.map((d, i) => (i === 2 ? { ...d, hours: 185.4 } : (i === 0 ? { ...d, hours: 0 } : d)));
  const m34Tied = renderV2Motif(makeV22View('weekly_7d', {
    root: { draw: { motif: 'm34', variant: 1 } },
    series: { days: tiedDays },
  }));
  assert.ok(m34Tied.includes('有 2 天并列最忙') && m34Tied.includes('无记录'));
  const crossMonth59 = Array.from({ length: 59 }, (_, i) => {
    const dt = new Date(Date.UTC(2026, 9, 17 + i));
    return {
      date: dt.toISOString().slice(0, 10),
      weekday: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dt.getUTCDay()],
      hours: i === 56 ? 185.4 : 40 + (i % 7) * 8,
      done: 100, night: 10, peak: 8, weekend: dt.getUTCDay() === 0 || dt.getUTCDay() === 6,
    };
  });
  const m34Long = renderV2Motif(makeV22View('rolling_90d', {
    root: { draw: { motif: 'm34', variant: 0 }, label: '近 90 天 · 有记录的 59 天 · 10.17–12.14*' },
    metrics: { days: 59, active_days: 59 },
    series: { days: crossMonth59 },
  }));
  assert.ok(m34Long.includes('11 月') && m34Long.includes('12 月') && !/\bNaN\b/.test(m34Long));

  // m35 杆秤：秤盘与秤砣比例清晰，aux 带 since 时显“自 MM.DD 起”
  const m35Svg = renderV2Motif({
    ...wkV22,
    coverage: { leverage: { share: 0.77, since: '2026-11-26', level: 'aux' } },
    draw: { ...wkV22.draw, motif: 'm35', variant: 0 },
  });
  assert.ok(m35Svg.includes('data-motif="m35"') && m35Svg.includes('972 句') && m35Svg.includes('分钟 / 句') && m35Svg.includes('自 11.26 起'));

  // m36 夜班交接本：日报逐时与周报多晚索引清晰，严格不含睡/醒来/没人盯等过头词，0 轮/0 话题跳过
  for (const base of [dayV22, wkV22]) {
    const svg = renderV2Motif({ ...base, draw: { ...base.draw, motif: 'm36', variant: 0 } });
    assert.ok(svg.includes('data-motif="m36"') && svg.includes('COVEY 夜班交接本') && svg.includes('02:14') && svg.includes('07:39'));
    assert.doesNotMatch(svg, /睡|醒来|没人盯|熬夜|通宵/u, 'm36 不得含作息猜测过头词');
    assert.doesNotMatch(svg, CJK_DIGIT_GLUE_RE);
  }
  const m36Zero = renderV2Motif(makeV22View('daily', {
    root: { draw: { motif: 'm36', variant: 1 } },
    metrics: { sleep: { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 4.2, done: 0, topics: 0 } },
  }));
  assert.ok(!m36Zero.includes('0 轮') && !m36Zero.includes('0 个话题') && m36Zero.includes('离席时段照常运转'));

  // #8 m22 今日实时未到时段画虚线空框并标“未到”，未完结柱标 *；周报纪录日期区间不断行、无多余空格
  const dailyLive = makeBaseView('daily', {
    root: { partial: true, cutoff: '15:06', hidden: ['peak', 'records', 'wow'], draw: { motif: 'm22', variant: 0 } },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 15 ? 0.7 : h < 15 ? 2.5 : 0)) },
  });
  const m22Live = renderV2Motif(dailyLive);
  assert.ok(m22Live.includes('未到') && m22Live.includes('0.7*') && m22Live.includes('15–18*'), 'm22 今日实时未标“未到”或未完结星号');
  const m25Live = renderV2Motif({ ...dailyLive, draw: { ...dailyLive.draw, motif: 'm25', variant: 0 } });
  assert.ok(!m25Live.includes('/ 24'), 'm25 今日实时有活钟点不应写死分母 24');
  const m22HoursRec = renderV2Motif(makeV22View('weekly_7d', {
    root: { draw: { motif: 'm22', variant: 0 } },
    metrics: { records: [{ key: 'hours', value: 836.3, previous: 800.1, previous_date: '2026-11-30' }] },
  }));
  assert.ok(m22HoursRec.includes('11.24–11.30') && !m22HoursRec.includes('11.24–</text>'), 'm22 周报纪录把日期区间拆成两行');
  const m22NearHrs = renderV2Motif(makeV22View('weekly_7d', {
    root: { hidden: ['records'], draw: { motif: 'm22', variant: 0 } },
    metrics: { near_records: [{ key: 'hours', value: 880, record: 900, record_date: '2026-11-30' }] },
  }));
  assert.ok(m22NearHrs.includes('900 小时差一点') && !m22NearHrs.includes('900 小时 差一点'), 'm22 中文之间多余空格');

  // 高价值项：m19 凌晨不到 2 小时不印无加班且稀疏 done=0 不印做完 0 轮；m21 多项纪录不重复；m28 日报写有活钟点；1 天周报写当日；m22/m30/m32 周一切换；周对比 0% 写持平
  const m19SmallNight = renderV2Motif(makeBaseView('daily', {
    root: { hidden: ['night_hours', 'last_word_at'], draw: { motif: 'm19', variant: 0 } },
    metrics: { night_hours: 1.8, last_word_at: '', done: 0, created: 5 },
    series: { hourly: Array.from({ length: 24 }, (_, h) => (h === 1 ? 1.8 : h === 10 ? 5.0 : 0)) },
  }));
  assert.ok(!m19SmallNight.includes('本期无凌晨加班') && m19SmallNight.includes('1.8 小时') && !m19SmallNight.includes('做完 0 轮'), 'm19 凌晨 1.8h 或 done=0 副行未修清');

  const m21DayMulti = renderV2Motif({ ...dayV22, draw: { ...dayV22.draw, motif: 'm21', variant: 0 } });
  assert.ok(m21DayMulti.includes('工时等 2 项破纪录') && !m21DayMulti.includes('共刷新') && m21DayMulti.includes('超 11.24 的 153.2 小时'), 'm21 多项纪录两行重复');
  const m28Daily1h = renderV2Motif({ ...closedDone0, draw: { ...closedDone0.draw, motif: 'm28', variant: 0 } });
  assert.ok(m28Daily1h.includes('有活 1 个钟点') && !m28Daily1h.includes('存档 1 个钟点'), 'm28 日报右上仍印存档 1 个钟点');

  const oneDayWk = makeBaseView('weekly_7d', {
    root: { since: '2026-12-13', until: '2026-12-13', partial: true, cutoff: '14:00' },
    metrics: { days: 1, active_days: 1, best_day: { date: '2026-12-13', weekday: '周日', hours: 5.2 } },
    series: { days: [{ date: '2026-12-13', weekday: '周日', hours: 5.2, done: 3, night: 0, peak: 2, weekend: true }] },
  });
  for (const id of ['m28', 'm32']) {
    const svg = renderV2Motif({ ...oneDayWk, draw: { ...oneDayWk.draw, motif: id, variant: 0 } });
    assert.ok(!svg.includes('12.13–12.13'), `${id} 1 天周报仍印重复日期区间`);
  }
  assert.ok(renderV2Motif({ ...oneDayWk, draw: { ...oneDayWk.draw, motif: 'm32', variant: 0 } }).includes('当日*') && !renderV2Motif({ ...oneDayWk, draw: { ...oneDayWk.draw, motif: 'm32', variant: 0 } }).includes('近 1 天最忙日'), 'm32 1 天周报未改写当日');
  assert.ok(renderV2Motif({ ...oneDayWk, draw: { ...oneDayWk.draw, motif: 'm22', variant: 0 } }).includes('当日工时*') && !renderV2Motif({ ...oneDayWk, draw: { ...oneDayWk.draw, motif: 'm22', variant: 0 } }).includes('近 1 天最忙一天'), 'm22 1 天周报未改写当日');

  const midWeekRolling = makeBaseView('weekly_7d', {
    root: { since: '2026-12-10', until: '2026-12-16' },
    metrics: { days: 7 },
  });
  assert.ok(renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm32', variant: 0 } }).includes('近 7 天最忙日') && !renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm32', variant: 0 } }).includes('本周最忙日'), 'm32 非周一滚动 7 天误写“本周最忙日”');
  assert.ok(renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm30', variant: 0 } }).includes('本期最忙') && !renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm30', variant: 0 } }).includes('本周最忙'), 'm30 非周一滚动 7 天误写“本周最忙”');
  assert.ok(renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm22', variant: 0 } }).includes('近 7 天最忙一天') && !renderV2Motif({ ...midWeekRolling, draw: { ...midWeekRolling.draw, motif: 'm22', variant: 0 } }).includes('本周最忙一天'), 'm22 非周一滚动 7 天误写“本周最忙一天”');

  const flatWow = makeV22View('weekly_7d', {
    root: { hidden: ['records', 'near_records'] },
    metrics: { wow: { hours: { this: 836.3, last: 836, change: -0.0001 } } },
  });
  const m22Flat = renderV2Motif({ ...flatWow, draw: { ...flatWow.draw, motif: 'm22', variant: 0 } });
  assert.ok(m22Flat.includes('前 7 天 836 小时') && !m22Flat.includes('同段均为'), 'm22 持平时仍误印“同段均为”');
  for (const id of ['m25', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32']) {
    const svg = renderV2Motif({ ...flatWow, draw: { ...flatWow.draw, motif: id, variant: 0 } });
    assert.ok(!svg.includes('+0%') && !svg.includes('-0%'), `${id} 周对比持平时误印 +0% 或 -0%`);
  }
  for (const id of ['m25', 'm27', 'm28', 'm29', 'm31', 'm32']) {
    const svg = renderV2Motif({ ...closedDone0, draw: { ...closedDone0.draw, motif: id, variant: 0 } });
    assert.ok(!svg.includes('1 / 1 天') && !svg.includes('共 1 天有活') && !svg.includes('存档 共 1 天'), `${id} 日报仍出现无意义的 1 天出勤凑数`);
  }
});
