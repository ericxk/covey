// 用量战报单测（共享资产一致性、选稿与银行家舍入对拍、原型链防护、空态与默认周期、署名清洗、WebKit 同步复制与样式守卫）
// 运行：npm run test:usage-report
import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import postcss from 'postcss';
import {
  LAYOUT_OPTIONS,
  MAX_SIGNATURE_LEN,
  PERIOD_LABELS,
  PERIOD_ORDER,
  PICK_AS,
  allowed,
  amount,
  availablePeriodsHint,
  badgeFor,
  buildEdition,
  drawLuckyPick,
  eligibleByVoice,
  eligibleTemplates,
  fill,
  fixedHalfEven,
  fnv,
  groupPalettes,
  headline,
  nextEligibleCopy,
  pickInitialPeriod,
  pickStyle,
  reportFilename,
  resolveEdition,
  sanitizeSignature,
} from '../client/src/cv/usageReportStyle.ts';
import {
  copyCanvasToClipboard,
  emptyCopyFor,
  isCanvasReady,
} from '../client/src/cv/usageReportCanvas.ts';
import {
  CUSTOM_NAME_STORAGE_KEY,
  MAX_CUSTOM_NAME_LEN,
  RECENT_MOTIF_LIMIT,
  TITLES_STORY_KEY,
  activeStoryHeadlineOf,
  activeViewKey,
  availableV2Periods,
  buildEffectiveV2View,
  coverageAuxNote,
  effectiveHeroFamilies,
  eligibleMotifsForView,
  eligiblePosterLines,
  extractV2Views,
  factsWordsV2,
  fillCopyV2,
  flaggedCopyV2,
  fnv1a32,
  formatPeriodMetaLine,
  inferCopyFamilies,
  isMotifEligible,
  leadStoriesOf,
  loadCustomOwnerName,
  mulberry32,
  pickCardForStory,
  pickInitialV2Selection,
  posterTemplateFamilies,
  rerollCardLocally,
  resolveInitialV2Card,
  saveCustomOwnerName,
  sealGridForName,
  storyAuxNote,
  storyChipLabel,
  storyChipsOf,
  v2ReportFilename,
  v2Seed,
} from '../client/src/cv/usageReportV2.ts';
import {
  buildUsageReportDmRequest,
  canSendUsageReportToFeishu,
  formatUsageReportDmOutcome,
  uploadPngParts,
} from '../client/src/cv/usageReportDm.ts';
import { USAGE_REPORT_PNG_MAX_BYTES } from '../shared/api.interface.ts';
import { checkOutbox } from '../server/modules/workbench/workbench.outbox-check.ts';
import { opLine, opWords } from '../client/src/cv/opWords.ts';
import {
  V2_EXPORT_H,
  V2_EXPORT_W,
  copyV2PngToClipboard,
  hasRenderedPosterPixels,
  isV2CanvasReady,
  upscaleSvgForHiDpi,
} from '../client/src/cv/usageReportV2Canvas.ts';
import {
  registerV2CopyBank,
  registeredV2Motifs,
  renderV2Motif,
  resolveV2Motif,
} from '../client/src/cv/usageReportV2Motifs.ts';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(HERE, '..');
const REPO = path.resolve(WEB, '..');
const ASSET_SRC = path.join(REPO, 'covey', 'assets', 'usage_report');
const ASSET_WEB = path.join(WEB, 'client', 'src', 'cv', 'usage-report');
const CV = path.join(WEB, 'client', 'src', 'cv');

const PALETTES = JSON.parse(fs.readFileSync(path.join(ASSET_WEB, 'palettes.json'), 'utf8'));
const COPY_BANK = JSON.parse(fs.readFileSync(path.join(ASSET_WEB, 'copy.json'), 'utf8'));

function sampleSnap(overrides = {}) {
  const facts = {
    days: 1,
    single: 1,
    partial: 1,
    thisWeek: 0,
    hourNow: 21,
    hours: 158.01,
    workdays: 19.75125,
    busyHours: 21.1,
    parallelHours: 20.5,
    ratio: 7.4886,
    peak: 19,
    hotHour: 2,
    night: 58.956,
    nightRatio: 0.373,
    nights: 1,
    nightOwner: 0,
    done: 723,
    created: 742,
    stops: 10,
    settled: 733,
    success: 723 / 733,
    mod100: 23,
    bestDone: 723,
    bestHours: 158.01,
    active: 1,
    activeHours: 21,
    streak: 14,
    weekendHours: 158.01,
    questions: 35,
    autonomy: 742 / 35,
    steps: 28500,
    tokens: 6_130_000_000,
    output: 120_000_000,
    cacheRatio: 0.971,
    speed: 83,
    engine1Share: 0.602,
    engine2Share: 0.373,
    ...(overrides.facts || {}),
  };
  const words = {
    period: '今天',
    days: '1',
    active: '1',
    hours: '158.0',
    workdays: '19.8',
    busy: '21.1',
    parallel: '20.5',
    average: '7.5',
    ratio: '7.5',
    peak: '19',
    peakAt: '02:30',
    chairs: '11',
    slot: '02:00–03:00',
    hot: '14.1',
    hotShare: '8.9%',
    night: '59.0',
    nightShare: '37.3%',
    nightSlot: '02:00–03:00',
    nightHot: '14.1',
    nights: '1',
    nightOwner: '0',
    best: '12 月 12 日',
    bestHours: '158.0',
    bestDone: '723',
    bestShare: '100.0%',
    done: '723',
    created: '742',
    stops: '10',
    settled: '733',
    success: '98.6%',
    zheng: '144',
    cutoff: '21:11',
    lastWeekday: '周六',
    streak: '14',
    streakFrom: '11 月 29 日',
    endDay: '12 月 12 日',
    weekendHours: '158.0',
    questions: '35',
    autonomy: '21.2',
    steps: '2.9 万',
    stepsPer: '38.4',
    tokens: '61.3 亿',
    input: '60.1 亿',
    output: '1.2 亿',
    cache: '97.1%',
    speed: '83',
    engine1: 'Claude Code',
    engine2: 'Antigravity',
    engine1Share: '60.2%',
    engine2Share: '37.3%',
    ...(overrides.words || {}),
  };
  return {
    v: 1,
    period: 'today',
    since: '2026-12-12',
    until: '2026-12-12',
    partial: true,
    cutoff: '21:11',
    generated_at: 1797081114,
    tz: 'UTC+8',
    days: [{ date: '2026-12-12', hours: 158.01, tasks: 742, done: 723, peak: 19, night: 58.956, weekend: true }],
    hourly: Array.from({ length: 24 }, (_, h) => (h === 2 ? 14.1 : 6.0)),
    quarter: Array.from({ length: 96 }, (_, q) => (q === 10 ? 3.5 : 1.5)),
    hours: 158.01,
    busy_hours: 21.1,
    parallel_hours: 20.5,
    peak: 19,
    peak_at: '02:30',
    night_hours: 58.956,
    night_days: 1,
    night_owner_turns: 0,
    tasks: { created: 742, done: 723, stopped: 10, cancelled: 4, open: 5, settled: 733, success: 723 / 733 },
    tool_steps: 28500,
    questions: 35,
    autonomy: 742 / 35,
    tokens: { total: 6_130_000_000, input: 6_010_000_000, cache: 5_835_710_000, output: 120_000_000, cache_ratio: 0.971, speed: 83, untracked: 0 },
    engines: [{ name: 'Claude Code', share: 0.602 }, { name: 'Antigravity', share: 0.373 }, { name: 'Codex', share: 0.025 }],
    models: [{ name: 'Opus 5.5', share: 0.58 }, { name: 'Gemini 4 Neon', share: 0.37 }, { name: 'GPT-5 Codex', share: 0.05 }],
    active_days: 1,
    active_hours: 21,
    streak: 14,
    streak_from: '2026-11-29',
    ...overrides,
    facts,
    words,
  };
}

test('共享资产镜像与 covey/assets/usage_report/ 逐字节一致，含 52 套色盘（7 组）、72 句文案（5 口吻）和 39 枚徽章', () => {
  if (fs.existsSync(ASSET_SRC)) {
    for (const file of ['palettes.json', 'copy.json', 'poster.js']) {
      assert.ok(
        fs.readFileSync(path.join(ASSET_SRC, file)).equals(fs.readFileSync(path.join(ASSET_WEB, file))),
        `${file} 与核心资产不一致，请运行 node scripts/sync-usage-report.mjs`,
      );
    }
  }
  assert.equal(PALETTES.length, 52);
  const groups = groupPalettes(PALETTES);
  assert.equal(groups.length, 7);
  assert.equal(PALETTES.filter((p) => p.mode === 'light').length, 38);
  assert.equal(PALETTES.filter((p) => p.mode === 'dark').length, 14);
  assert.equal(COPY_BANK.voices.length, 5);
  assert.equal(COPY_BANK.templates.length, 72);
  assert.equal(COPY_BANK.badges.length, 39);
});

test('fnv、pickStyle、buildEdition 与银行家舍入（amount/headline）与 Python core/report_style.py 逐位对齐', () => {
  const snap = sampleSnap();
  // 恰好一半的银行家舍入：26.25 亿 -> 26.2 亿，1.25 万 -> 1.2 万，0.9725 -> 97.2%，0.625 -> 62%
  assert.equal(fixedHalfEven(82.5, 0), '82');
  assert.equal(fixedHalfEven(83.5, 0), '84');
  assert.equal(amount(2_625_000_000), '26.2 亿');
  assert.equal(amount(12_500), '1.2 万');
  assert.deepEqual(headline('tokens', { ...snap.facts, tokens: 2_625_000_000 }, snap.words), ['26.2', '亿 Token']);
  assert.deepEqual(headline('cache', { ...snap.facts, cacheRatio: 0.9725 }, snap.words), ['97.2', '% 命中']);
  assert.deepEqual(headline('success', { ...snap.facts, success: 0.0125 }, snap.words), ['1.2', '% 跑通']);
  assert.deepEqual(headline('engine', { ...snap.facts, engine1Share: 0.625 }, snap.words), ['62', '% 走 Claude Code']);

  if (fs.existsSync(path.join(REPO, 'covey', 'core', 'report_style.py'))) {
    const pyScript = [
      'import json, sys',
      `sys.path.insert(0, ${JSON.stringify(REPO)})`,
      'from covey.core import report_style',
      'snap = json.loads(sys.argv[1])',
      'out = {',
      '  "fnv1": report_style.fnv("2026-12-12", "today", "palette", ""),',
      '  "fnv2": report_style.fnv("2026-12-12", "30d", "copy", "seed_9"),',
      '  "fnv_cjk": report_style.fnv("中文", "测试"),',
      '  "pick_today": report_style.pick("2026-12-12", "today", snap["facts"]),',
      '  "pick_seed": report_style.pick("2026-12-12", "today", snap["facts"], seed="s42"),',
      '  "edition": report_style.edition(snap, "p35", "c17"),',
      '  "eligible": [t["id"] for t in report_style.eligible(snap["facts"])],',
      '  "amt_2625": report_style.amount(2625000000),',
      '  "amt_12500": report_style.amount(12500),',
      '  "hl_cache": list(report_style.headline("cache", {**snap["facts"], "cacheRatio": 0.9725}, snap["words"])),',
      '  "hl_engine": list(report_style.headline("engine", {**snap["facts"], "engine1Share": 0.625}, snap["words"])),',
      '}',
      'print(json.dumps(out, ensure_ascii=False))',
    ].join('\n');
    const py = JSON.parse(execFileSync('python3', ['-B', '-c', pyScript, JSON.stringify(snap)], { encoding: 'utf8' }));
    assert.equal(fnv('2026-12-12', 'today', 'palette', ''), py.fnv1);
    assert.equal(fnv('2026-12-12', '30d', 'copy', 'seed_9'), py.fnv2);
    assert.equal(fnv('中文', '测试'), py.fnv_cjk);
    assert.deepEqual(pickStyle('2026-12-12', 'today', snap.facts, PALETTES, COPY_BANK), py.pick_today);
    assert.deepEqual(pickStyle('2026-12-12', 'today', snap.facts, PALETTES, COPY_BANK, [], 's42'), py.pick_seed);
    assert.deepEqual(buildEdition(snap, 'p35', 'c17', PALETTES, COPY_BANK), py.edition);
    assert.deepEqual(eligibleTemplates(snap.facts, COPY_BANK).map((t) => t.id), py.eligible);
    assert.equal(amount(2_625_000_000), py.amt_2625);
    assert.equal(amount(12_500), py.amt_12500);
    assert.deepEqual(headline('cache', { ...snap.facts, cacheRatio: 0.9725 }, snap.words), py.hl_cache);
    assert.deepEqual(headline('engine', { ...snap.facts, engine1Share: 0.625 }, snap.words), py.hl_engine);
  }
});

test('when 条件与 fill 严格防护：不走原型链，Unicode 未知占位符抛错，缺字段判不成立', () => {
  const snap = sampleSnap();
  const badgesByName = Object.fromEntries(COPY_BANK.badges.map((b) => [b.name, b]));
  const tplById = Object.fromEntries(COPY_BANK.templates.map((t) => [t.id, t]));

  assert.equal(allowed(badgesByName['四桌加一'], { ...snap.facts, peak: 17 }), true);
  assert.equal(allowed(badgesByName['四桌加一'], { ...snap.facts, peak: 16 }), false);
  assert.equal(allowed(badgesByName['五桌缺一'], { ...snap.facts, peak: 19 }), true);
  assert.equal(allowed(badgesByName['熬夜的是机器'], { ...snap.facts, night: 4, nightOwner: 0 }), true);
  assert.equal(allowed(badgesByName['熬夜的是机器'], { ...snap.facts, night: 4, nightOwner: 1 }), false);
  assert.equal(allowed(tplById.c07, { ...snap.facts, days: 7, workdays: 10 }), true);
  assert.equal(allowed(tplById.c07, { ...snap.facts, days: 7, workdays: 5 }), false);
  assert.equal(allowed(tplById.c72, { ...snap.facts, engine2Share: null }), false);
  assert.equal(allowed(tplById.c71, { ...snap.facts, speed: null }), false);
  assert.equal(allowed({ when: [['constructor', '>=', 0]] }, snap.facts), false);

  for (const badKey of ['{constructor}', '{toString}', '{__proto__}', '{hasOwnProperty}', '{中文}']) {
    assert.throws(() => fill(badKey, snap.words), /没有对应的数/u, `${badKey} 不应穿透原型链`);
  }

  assert.throws(() => buildEdition(snap, 'p01', 'c01', PALETTES, COPY_BANK), /对不上/u);
  for (const tpl of COPY_BANK.templates) {
    for (const k of ['title', 'subtitle', 'comment']) {
      const filled = fill(tpl[k], snap.words);
      assert.doesNotMatch(filled, /\{\w+\}/u, `${tpl.id}.${k} 残留占位符`);
    }
  }
  for (const b of COPY_BANK.badges) {
    const filled = fill(b.why, snap.words);
    assert.doesNotMatch(filled, /\{\w+\}/u, `${b.id}.why 残留占位符`);
  }
});

test('headline、badgeFor 与 resolveEdition（含 yesterday/last_week 回落映射对齐后端 PICK_AS）', () => {
  const snap = sampleSnap();
  assert.equal(amount(6_130_000_000), '61.3 亿');
  assert.equal(amount(154_000), '15.4 万');
  assert.equal(amount(904), '904');
  assert.deepEqual(headline('tokens', snap.facts, snap.words), ['61.3', '亿 Token']);
  assert.deepEqual(headline('tokens', { ...snap.facts, tokens: 850 }, { ...snap.words, tokens: '850' }), ['850', 'Token']);
  assert.deepEqual(headline('steps', { ...snap.facts, steps: 154_000 }, snap.words), ['15.4', '万次调用']);
  assert.deepEqual(headline('steps', { ...snap.facts, steps: 320 }, snap.words), ['320', '次调用']);
  assert.deepEqual(headline('cache', snap.facts, snap.words), ['97.1', '% 命中']);
  assert.deepEqual(headline('success', snap.facts, snap.words), ['98.6', '% 跑通']);
  assert.deepEqual(headline('engine', snap.facts, snap.words), ['60', '% 走 Claude Code']);

  const nightTpl = COPY_BANK.templates.find((t) => t.voice === '夜班闲聊');
  const nightBadge = badgeFor(nightTpl, snap.facts, COPY_BANK);
  assert.ok(nightBadge && nightBadge.metric === 'night', '夜班闲聊优先匹配夜班徽章');

  assert.equal(PICK_AS.yesterday, 'today');
  assert.equal(PICK_AS.last_week, 'week');
  const ySnap = sampleSnap({ period: 'yesterday', since: '2026-12-11', until: '2026-12-11' });
  const expectedPick = pickStyle('2026-12-11', 'today', ySnap.facts, PALETTES, COPY_BANK);
  const yResolved = resolveEdition({ snap: ySnap, pick: null, edition: null }, {}, PALETTES, COPY_BANK);
  assert.equal(yResolved.copy, expectedPick.copy);
  assert.equal(yResolved.palette.id, expectedPick.palette);
});

test('默认周期选择与真实空态引导语：凌晨回落有工时周期，全零时不点名空周期', () => {
  const richSnap = sampleSnap();
  const richEd = buildEdition(richSnap, 'p35', 'c17', PALETTES, COPY_BANK);
  const zeroSnap = (period) => sampleSnap({
    period,
    hours: 0,
    facts: { hours: 0, peak: 0, done: 0, created: 0, night: 0, parallelHours: 0, busyHours: 0, days: 1 },
  });

  // 正常白天：今天有工时，默认落今天
  const normalReport = {
    v: 1,
    generated_at: 1,
    periods: {
      today: { snap: richSnap, pick: null, edition: richEd },
      yesterday: { snap: zeroSnap('yesterday'), pick: null, edition: null },
      week: { snap: zeroSnap('week'), pick: null, edition: null },
      last_week: { snap: zeroSnap('last_week'), pick: null, edition: null },
      '7d': { snap: zeroSnap('7d'), pick: null, edition: null },
      '30d': { snap: zeroSnap('30d'), pick: null, edition: null },
    },
  };
  assert.equal(pickInitialPeriod(normalReport, PALETTES, COPY_BANK), 'today');

  // 凌晨今天 0 小时，昨天有成稿 -> 默认落昨天
  const midnightReport = {
    v: 1,
    generated_at: 1,
    periods: {
      ...normalReport.periods,
      today: { snap: zeroSnap('today'), pick: null, edition: null },
      yesterday: { snap: sampleSnap({ period: 'yesterday' }), pick: null, edition: richEd },
      week: { snap: sampleSnap({ period: 'week' }), pick: null, edition: richEd },
    },
  };
  assert.equal(pickInitialPeriod(midnightReport, PALETTES, COPY_BANK), 'yesterday');
  assert.equal(availablePeriodsHint(midnightReport, 'today', PALETTES, COPY_BANK), '也可以先切到昨天或本周看看');

  // 全零：不点名任何空周期
  const allZeroReport = {
    v: 1,
    generated_at: 1,
    periods: Object.fromEntries(PERIOD_ORDER.map((k) => [k, { snap: zeroSnap(k), pick: null, edition: null }])),
  };
  assert.equal(pickInitialPeriod(allZeroReport, PALETTES, COPY_BANK), 'today');
  assert.equal(availablePeriodsHint(allZeroReport, 'week', PALETTES, COPY_BANK), '');
});

test('手气抽签、口吻筛选与零工时/数据不足空态处理', () => {
  const snap = sampleSnap();
  const cached = buildEdition(snap, 'p35', 'c17', PALETTES, COPY_BANK);
  const periodData = { snap, pick: null, edition: cached };

  assert.equal(resolveEdition(periodData, {}, PALETTES, COPY_BANK), cached);
  const recolored = resolveEdition(periodData, { paletteId: 'p01' }, PALETTES, COPY_BANK);
  assert.equal(recolored.palette.id, 'p01');
  assert.equal(recolored.copy, 'c17');
  const voiced = resolveEdition(periodData, { voice: '群里聊聊' }, PALETTES, COPY_BANK);
  assert.equal(voiced.voice, '群里聊聊');

  const dayOnlySnap = sampleSnap({ facts: { night: 0, nightRatio: 0, nights: 0, hotHour: 14 } });
  const nightGroup = eligibleByVoice(dayOnlySnap.facts, COPY_BANK).find((g) => g.voice.id === '夜班闲聊');
  assert.equal(nightGroup.templates.length, 0);
  const fallback = resolveEdition({ snap: dayOnlySnap, pick: null, edition: null }, { voice: '夜班闲聊' }, PALETTES, COPY_BANK);
  assert.ok(fallback && fallback.voice !== '夜班闲聊');

  const lucky = drawLuckyPick(snap, 'p35', 'c17', 0, PALETTES, COPY_BANK);
  assert.ok(lucky);
  assert.notEqual(lucky.paletteId, 'p35');
  assert.notEqual(lucky.copyId, 'c17');
  const next = nextEligibleCopy(snap, lucky.copyId, null, COPY_BANK);
  assert.ok(next && next.id !== lucky.copyId);
});

test('空态说明区分已结束周期与统计中周期，且单句不超过 40 字', () => {
  const closedZero = emptyCopyFor(sampleSnap({ period: 'yesterday', partial: false, hours: 0, tasks: { created: 0, done: 0, failed: 0, cancelled: 0, success: null } }), '');
  assert.equal(closedZero.title, '这一期没有工时记录');
  assert.equal(closedZero.sub, '');
  assert.doesNotMatch(`${closedZero.title} ${closedZero.detail} ${closedZero.sub}`, /自动汇总|自动更新|再多跑一会儿|自动出图/u);

  const closedTiny = emptyCopyFor(sampleSnap({ period: 'last_week', partial: false, hours: 0.3, words: { hours: '0.3' }, tasks: { created: 2, done: 2, failed: 0, cancelled: 0, success: 1 } }), '也可以先切到近 7 天看看');
  assert.match(closedTiny.detail, /0\.3 小时/u);
  assert.match(closedTiny.sub, /近 7 天/u);
  assert.doesNotMatch(`${closedTiny.title} ${closedTiny.detail} ${closedTiny.sub}`, /自动汇总|自动更新|再多跑一会儿|自动出图/u);

  const closedTinyNoHint = emptyCopyFor(sampleSnap({ period: 'yesterday', partial: false, hours: 0.2, words: { hours: '0.2' }, tasks: { created: 1, done: 1, failed: 0, cancelled: 0, success: 1 } }), '');
  assert.equal(closedTinyNoHint.sub, '这一期已经结束。');

  const ongoingZero = emptyCopyFor(sampleSnap({ period: 'today', partial: true, hours: 0, tasks: { created: 0, done: 0, failed: 0, cancelled: 0, success: null } }), '也可以先切到昨日、本周或近 30 天看看');
  assert.match(ongoingZero.detail, /自动汇总/u);
  assert.match(ongoingZero.sub, /15 分钟/u);

  const ongoingTiny = emptyCopyFor(sampleSnap({ period: 'today', partial: true, hours: 0.3, words: { hours: '0.3' }, tasks: { created: 2, done: 2, failed: 0, cancelled: 0, success: 1 } }), '');
  assert.match(ongoingTiny.detail, /再多跑一会儿/u);
  assert.match(ongoingTiny.sub, /15 分钟/u);

  for (const msg of [closedZero, closedTiny, closedTinyNoHint, ongoingZero, ongoingTiny]) {
    for (const part of [msg.title, msg.detail, msg.sub].filter(Boolean)) {
      for (const sentence of part.split('。').filter(Boolean)) {
        assert.ok([...sentence].length <= 40, `空态单句超 40 字：${sentence}`);
      }
    }
  }
});

test('署名清洗：清零宽/双向控制符/C1 控制符/孤立代理项、保留组合 emoji、限 20 码点且幂等', () => {
  assert.equal(MAX_SIGNATURE_LEN, 20);
  assert.equal(sanitizeSignature(''), '');
  assert.equal(sanitizeSignature('  张三\n  https://intranet.example/a /mnt/secret/repo  '), '张三');
  assert.equal(sanitizeSignature('a\u200bb\u200dc\u2060d\ufeffe'), 'a b c d e');
  assert.equal(sanitizeSignature('0\u200d1'), '0 1');
  assert.equal(sanitizeSignature('\u202eevil\u202c'), 'evil');
  assert.equal(sanitizeSignature('\u0085\u0091name\u009f'), 'name');
  assert.equal(sanitizeSignature('x\ud83d'), 'x');
  assert.equal(sanitizeSignature('~/code/covey C:\\Users\\alice\\repo ../secret'), '');
  assert.equal(sanitizeSignature('张三 👩‍💻 ❤️ 🏳️‍🌈'), '张三 👩‍💻 ❤️ 🏳️‍🌈');
  assert.equal(sanitizeSignature('👩🏽‍💻 值班'), '👩🏽‍💻 值班');
  assert.equal(sanitizeSignature('👩\u200d'), '👩');
  assert.equal([...sanitizeSignature('一二三四五六七八九十一二三四五六七八九十多余')].length, 20);
  // 截断时按字素边界停下，不拆散组合 emoji / 国旗 / 组合重音，且二次清洗结果一致
  for (const s of ['🇨🇳🇺🇸'.repeat(6), 'e\u0301'.repeat(15), '👨‍👩‍👧‍👦'.repeat(4), '👩‍💻'.repeat(10), `${'a'.repeat(19)} b`]) {
    const once = sanitizeSignature(s);
    assert.equal(sanitizeSignature(once), once);
    assert.ok([...once].length <= MAX_SIGNATURE_LEN);
    assert.doesNotMatch(once, /[\u200b\u200c\u200e\u200f\u202a-\u202e\u2060-\u2069\ufeff\u0080-\u009f]/u);
    assert.doesNotMatch(once, /\u200d$/u);
    assert.doesNotMatch(once, /\s$/u);
  }
  assert.equal(sanitizeSignature('👨‍👩‍👧‍👦'.repeat(4)), '👨‍👩‍👧‍👦👨‍👩‍👧‍👦');
  assert.equal(sanitizeSignature('e\u0301'.repeat(15)), 'e\u0301'.repeat(10));

  const snap = sampleSnap();
  assert.equal(reportFilename('today', snap, 'editorial'), 'covey-用量战报-今天-2026-12-12.png');
  assert.equal(reportFilename('30d', snap, 'journal'), 'covey-用量战报-近30天-田野手账-2026-12-12.png');
  assert.equal(reportFilename('week', snap, 'dispatch'), 'covey-用量战报-本周-值班指挥单-2026-12-12.png');
});

test('画布尺寸校验拒绝 300×150 默认空白图，剪贴板复制同步触发 write 保活 WebKit 手势并区分失败原因', async () => {
  assert.equal(isCanvasReady(null, 'editorial'), false);
  assert.equal(isCanvasReady({ width: 300, height: 150 }, 'editorial'), false);
  assert.equal(isCanvasReady({ width: 1800, height: 3360 }, 'editorial'), true);
  assert.equal(isCanvasReady({ width: 1800, height: 3520 }, 'journal'), true);
  assert.equal(isCanvasReady({ width: 1800, height: 3120 }, 'dispatch'), true);

  const origNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const origCI = Object.getOwnPropertyDescriptor(globalThis, 'ClipboardItem');
  const setEnv = (nav, CI) => {
    Object.defineProperty(globalThis, 'navigator', { value: nav, configurable: true, writable: true });
    Object.defineProperty(globalThis, 'ClipboardItem', { value: CI, configurable: true, writable: true });
  };
  try {
    // 1) 无 preparedBlob 时，write 必须在同步调用栈内立刻触发（不能先 await toBlob）
    let writeCalledSync = false;
    let receivedPayload = null;
    class FakeCI {
      constructor(map) { this.map = map; }
    }
    setEnv(
      {
        clipboard: {
          write: (items) => {
            writeCalledSync = true;
            receivedPayload = items[0].map['image/png'];
            return Promise.resolve(receivedPayload).then(() => undefined);
          },
        },
      },
      FakeCI,
    );
    const asyncCanvas = {
      toBlob: (cb) => setTimeout(() => cb(new Blob(['png'], { type: 'image/png' })), 10),
    };
    const p = copyCanvasToClipboard(asyncCanvas);
    assert.equal(writeCalledSync, true, 'clipboard.write 须在点击当下同步调用，不能先 await toBlob');
    assert.equal(await p, 'copied');

    // 2) NotAllowedError -> denied；NotSupportedError -> unsupported；普通 Error -> failed（不混进 unsupported）
    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotAllowedError' })) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'denied');

    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotSupportedError' })) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'unsupported');

    setEnv({ clipboard: { write: () => Promise.reject(new Error('transient io error')) } }, FakeCI);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'failed');

    setEnv({}, undefined);
    assert.equal(await copyCanvasToClipboard(asyncCanvas, new Blob(['x'])), 'unsupported');
  } finally {
    if (origNav) Object.defineProperty(globalThis, 'navigator', origNav);
    if (origCI) Object.defineProperty(globalThis, 'ClipboardItem', origCI);
    else delete globalThis.ClipboardItem;
  }
});

test('v2 共享母题镜像与 44 套渲染：与核心资产逐字节一致、FNV-1a32/mulberry32 逐位对齐、避重与配文轮换有效', () => {
  const v2Src = path.join(ASSET_SRC, 'v2');
  const v2Web = path.join(ASSET_WEB, 'v2');
  const expectedMotifs = Array.from({ length: 44 }, (_, i) => `m${String(i + 1).padStart(2, '0')}`);

  if (fs.existsSync(v2Src)) {
    for (const file of ['motifs.json', 'copy_bank.json', 'registry.js']) {
      assert.ok(
        fs.readFileSync(path.join(v2Src, file)).equals(fs.readFileSync(path.join(v2Web, file))),
        `v2/${file} 与核心资产不一致`,
      );
    }
    for (const id of expectedMotifs) {
      const rel = path.join('motifs', `${id}.js`);
      assert.ok(
        fs.readFileSync(path.join(v2Src, rel)).equals(fs.readFileSync(path.join(v2Web, rel))),
        `v2/${rel} 与核心资产不一致`,
      );
    }
  }

  const catalog = JSON.parse(fs.readFileSync(path.join(v2Web, 'motifs.json'), 'utf8'));
  const bank = JSON.parse(fs.readFileSync(path.join(v2Web, 'copy_bank.json'), 'utf8'));
  assert.equal(catalog.motifs.length, 44);
  assert.equal(catalog.motifs.filter((m) => !m.retired).length, 42);
  assert.deepEqual(catalog.motifs.filter((m) => m.retired).map((m) => m.id), ['m20', 'm22']);
  assert.equal(bank.poster_templates.length, 96);
  assert.equal(bank.share_captions.length, 60);
  assert.deepEqual(registeredV2Motifs(), expectedMotifs);

  // 与 Python core/report_motifs.py 对拍 FNV-1a32、v2Seed 与 mulberry32
  if (fs.existsSync(path.join(REPO, 'covey', 'core', 'report_motifs.py'))) {
    const pyScript = [
      'import json, sys',
      `sys.path.insert(0, ${JSON.stringify(REPO)})`,
      'from covey.core import report_motifs',
      's = report_motifs.seed("3dc2bb2aaf76", "daily", "2026-12-12", 3)',
      'g = report_motifs.stream(s)',
      'print(json.dumps({"fnv": report_motifs.fnv1a32("张三|日报"), "seed": s, "nums": [next(g) for _ in range(5)]}))',
    ].join('\n');
    const py = JSON.parse(execFileSync('python3', ['-B', '-c', pyScript], { encoding: 'utf8' }));
    assert.equal(fnv1a32('张三|日报'), py.fnv);
    const seed = v2Seed('3dc2bb2aaf76', 'daily', '2026-12-12', 3);
    assert.equal(seed, py.seed);
    const rnd = mulberry32(seed);
    assert.deepEqual([rnd(), rnd(), rnd(), rnd(), rnd()], py.nums);
  }

  const makeView = (period = 'daily', hours = 42.6, mode = 'complete') => ({
    v: 2,
    period,
    mode,
    fallback: '',
    date_key: '2026-12-12',
    since: period === 'weekly_7d' ? '2026-12-06' : '2026-12-12',
    until: '2026-12-12',
    partial: mode === 'live',
    cutoff: mode === 'live' ? '15:00' : '24:00',
    label: period === 'weekly_7d' ? '近 7 天周报 · 12.06–12.12' : '日报 · 2026.12.12',
    footnote: '',
    generated_at: 1797120000,
    owner: {
      name: '<b>张&三</b>',
      seed: '3dc2bb2aaf76',
      hidden: false,
      seal: { shape: 'round', grid: ['01110', '10101', '11011', '10101', '01110'] },
    },
    metrics: {
      hours,
      workdays: Number((hours / 8).toFixed(1)),
      peak: 6,
      peak_at: '15:10',
      night_hours: 12.4,
      night_days: period === 'weekly_7d' ? 5 : 1,
      created: 224,
      done: 218,
      stopped: 2,
      settled: 220,
      pass_rate: 0.991,
      questions: 12,
      ask_every: 18.2,
      tools: [{ name: 'Claude Code', share: 0.62 }, { name: 'Codex', share: 0.38 }],
      top_tool: { name: 'Claude Code', share: 0.62 },
      streak: 19,
      days: period === 'weekly_7d' ? 7 : 1,
      active_days: period === 'weekly_7d' ? 7 : 1,
      best_day: { date: '2026-12-10', weekday: '周四', hours: 61.4 },
      weekend_hours: 20.0,
      hot_hour: 15,
      owner_inputs: 48,
      minutes_per_input: 52,
      rounds_per_input: 4.5,
      nonstop: { hours: 18.4, from: '12-11 20:00', to: '12-12 14:24', ongoing: false },
      sleep: { date: '2026-12-12', from: '01:20', to: '08:15', away_hours: 6.9, ai_hours: 14.2, done: 86, topics: 11 },
      sleeps: [{ date: '2026-12-12', from: '01:20', to: '08:15', away_hours: 6.9, ai_hours: 14.2, done: 86, topics: 11 }],
      tokens: { input: 12_800_000_000, cache_ratio: 0.94, output: 18_500_000, untracked: 0 },
      hands: { commands: 840, failed: 24, edits: 210, files: 68, subagents: 32, untracked: 0 },
      book: { days: 4, rounds: 38, hours: 54.2, since: '2026-12-09', until: '2026-12-12' },
      agree: { picked: 34, counted: 42 },
      reply: { count: 36, median_s: 150, p25_s: 80, p75_s: 260, within5_share: 0.78, fastest_s: 20, slowest_s: 800 },
      pass_streak: { current: 64, best_in_period: 128, record: 256, record_at: '12-10 15:00' },
      deep_think_share: 0.91,
      models_by_hours: [{ name: 'Gemini 4 Neon', share: 0.56 }, { name: 'Opus', share: 0.44 }],
      model_shifts: {
        lead_days: { 'Gemini 4 Neon': 4, Opus: 3 },
        swaps: [{ date: '2026-12-09', from: 'Opus', to: 'Gemini 4 Neon' }],
        alternation: null,
        current: { name: 'Gemini 4 Neon', since: '2026-12-09', days: 4 },
        first_seen: [{ name: 'Opus', date: '2026-10-17' }, { name: 'Gemini 4 Neon', date: '2026-12-01' }],
        week_shift: { name: 'Gemini 4 Neon', from: { since: '2026-11-29', until: '2026-12-05', share: 0.3 }, to: { since: '2026-12-06', until: '2026-12-12', share: 0.56 } },
      },
      milestones: [{ key: 'created', value: 10000, date: '2026-12-10' }],
      next_milestones: [{ key: 'created', value: 20000, left: 4200 }],
      first_day: { date: '2026-10-17', created: 12, hours: 4.2, models: ['Opus'] },
      record_wall: [{ key: 'hours', value: 128.4, date: '2026-12-10' }, { key: 'created', value: 930, date: '2026-12-10' }],
      wow: period === 'weekly_7d' ? { hours: { this: 296.5, last: 220.0, change: 0.3477 }, created: { this: 1400, last: 1100, change: 0.2727 }, inputs: { this: 180, last: 210, change: -0.1429 } } : null,
    },
    hidden: [],
    no_interrupt: false,
    titles: [
      { key: 'one_breath', name: '一口气', family: 'continuous', ratio: 2.0, text: '最长连着转了 18.4 小时', anon: '最长连着转了 18.4 小时' },
      { key: 'few_words', name: '话少活多', family: 'leverage', ratio: 1.5, text: '一句话换来 52 分钟的活', anon: '一句话换来 52 分钟的活' },
    ],
    series: {
      hourly: Array.from({ length: 24 }, (_, h) => (h === 15 ? 6.2 : 1.5)),
      days: ['周一', '周二', '周三', '周四', '周五', '周六', '周日'].map((weekday, i) => ({
        date: `2026-12-${String(6 + i).padStart(2, '0')}`,
        weekday,
        hours: i === 3 ? 61.4 : 28.0,
        done: 120,
        created: 128,
        inputs: 24,
        night: 4.0,
        peak: 6,
        weekend: i >= 5,
      })),
      matrix: Array.from({ length: period === 'weekly_7d' ? 7 : 1 }, () => Array.from({ length: 24 }, () => 1.5)),
      models: {
        names: ['Gemini 4 Neon', 'Opus'],
        days: Array.from({ length: 7 }, (_, i) => ({
          date: `2026-12-${String(6 + i).padStart(2, '0')}`,
          rounds: { Opus: i < 3 ? 60 : 40, 'Gemini 4 Neon': i < 3 ? 35 : 80 },
          other: 2,
          lead: i < 3 ? 'Opus' : 'Gemini 4 Neon',
        })),
        weeks: [],
      },
    },
    draw: {
      seed: v2Seed('3dc2bb2aaf76', period, '2026-12-12', 0),
      nonce: 0,
      motif: 'm01',
      name: '瑞士国际大字报',
      series: 'print',
      series_name: '经典平面与印刷海报',
      variant: 0,
    },
    copy: {
      poster: { id: 'p01', title: '一天跑出 5.3 个工作日', sub: '白班稳稳跑完 218 轮，一次跑通率 99.1%。' },
      caption: { id: 's01', voice: '平实', text: '今天让 AI 干了 42.6 小时，做完 218 轮。' },
      quip: { text: '今天 AI 稳稳跑完 218 轮，全程很省心', at: 1797120000 },
    },
  });

  const daily = makeView('daily', 42.6, 'complete');
  const dailyZero = makeView('daily', 0, 'complete');
  const dailyLive = makeView('daily', 4.5, 'live');
  const weekly = makeView('weekly_7d', 296.5, 'complete');
  assert.ok(extractV2Views({ views: { daily, daily_live: dailyLive, weekly_7d: weekly } }));
  assert.equal(extractV2Views({ periods: {} }), null);
  assert.deepEqual(pickInitialV2Selection({ daily: dailyZero, daily_live: dailyLive, weekly_7d: weekly }), { tab: 'daily', live: true });
  assert.deepEqual(pickInitialV2Selection({ daily: dailyZero, daily_live: makeView('daily', 0, 'live'), weekly_7d: weekly }), { tab: 'weekly_7d', live: false });
  assert.equal(activeViewKey('daily', false), 'daily');
  assert.equal(activeViewKey('daily', true), 'daily_live');
  assert.equal(activeViewKey('weekly_7d', true), 'weekly_7d');

  // 全部 44 套母题在完整指标视图下均可渲染，且隐藏姓名与 XSS 转义生效（m34/m37/m42 需多日，单日视图自动切离）
  for (const id of expectedMotifs) {
    const base = (id === 'm34' || id === 'm37' || id === 'm42') ? weekly : daily;
    const view = buildEffectiveV2View(base, { draw: { ...base.draw, motif: id }, hideName: false });
    assert.equal(resolveV2Motif(view), id);
    const svg = renderV2Motif(view);
    assert.ok(svg.startsWith('<svg') && svg.endsWith('</svg>'), id);
    assert.ok(svg.includes(`data-motif="${id}"`), id);
    assert.ok(!svg.includes('<b>'), `${id} 未转义 HTML`);
    const hiddenSvg = renderV2Motif(buildEffectiveV2View(base, { draw: { ...base.draw, motif: id }, hideName: true }));
    assert.ok(!hiddenSvg.includes('张'), `${id} 隐藏姓名后仍残留人名`);
  }
  assert.equal(resolveV2Motif({ ...daily, draw: { ...daily.draw, motif: 'm99' } }), 'm01');

  // 连续 60 次「换一张」：严守近 10 次避重与同系列避重，且绝不抽到已收起的 m20/m22
  let curDraw = daily.draw;
  let curPoster = daily.copy.poster.id;
  let recent = [];
  const seen = new Set([curDraw.motif]);
  for (let i = 0; i < 60; i += 1) {
    const prevSeries = curDraw.series;
    const prevRecent = [...recent, curDraw.motif].slice(-RECENT_MOTIF_LIMIT);
    const next = rerollCardLocally(daily, curDraw, curPoster, recent, catalog, bank);
    assert.notEqual(next.draw.series, prevSeries, `第 ${i + 1} 次撞同系列`);
    assert.ok(!prevRecent.includes(next.draw.motif), `第 ${i + 1} 次撞近 10 次母题`);
    assert.ok(next.draw.motif !== 'm20' && next.draw.motif !== 'm22', `第 ${i + 1} 次误抽已收起母题 ${next.draw.motif}`);
    assert.notEqual(next.poster?.id, curPoster, `第 ${i + 1} 次图上短句未变化`);
    curDraw = next.draw;
    curPoster = next.poster?.id ?? null;
    recent = next.recent;
    seen.add(curDraw.motif);
  }
  assert.ok(seen.size >= 24, `60 次抽签覆盖面过窄：${seen.size}`);

  // 与 Python core/report_copy.py 对拍四舍六入五成双进位（0.25 / 2.25 / 12.5）
  const halfView = makeView('daily', 2.25, 'complete');
  halfView.metrics.workdays = 0.25;
  halfView.metrics.ask_every = 12.5;
  halfView.metrics.pass_rate = 0.1225;
  const hw = factsWordsV2(halfView).words;
  assert.equal(hw.hours, '2.2');
  assert.equal(hw.workdays, '0.2');
  assert.equal(hw.autonomy, '12');
  assert.equal(hw.pass_rate, '12.2%');

  // 图上短句筛选与导出文件名
  assert.ok(factsWordsV2(daily).facts.hours === 42.6);
  assert.ok(eligiblePosterLines(daily, bank).length > 5);
  assert.equal(v2ReportFilename(daily, 'm06'), 'covey-用量战报-日报-2026-12-12-m06.png');
  assert.equal(v2ReportFilename(weekly, 'm31'), 'covey-用量战报-近7天周报-2026-12-12-m31.png');

  // 自定义名字：留空沿用默认名与私章；填写后实时替换署名与私章并限长清洗；开启隐藏姓名统一隐去署名与仓库名，关闭后恢复
  assert.equal(MAX_CUSTOM_NAME_LEN, MAX_SIGNATURE_LEN);
  const unchanged = buildEffectiveV2View(daily, { customName: '   ', hideName: false });
  assert.equal(unchanged.owner.name, daily.owner.name);
  assert.equal(unchanged.owner.seal, daily.owner.seal);

  const customGrid = sealGridForName('林远');
  assert.equal(customGrid.length, 5);
  for (const row of customGrid) {
    assert.match(row, /^[01]{5}$/u);
    assert.equal(row[0], row[4]);
    assert.equal(row[1], row[3]);
  }
  const withCustom = buildEffectiveV2View(daily, { customName: '  林远 https://evil.test/x  ', hideName: false });
  assert.equal(withCustom.owner.name, '林远');
  assert.equal(withCustom.owner.hidden, false);
  assert.deepEqual(withCustom.owner.seal.grid, customGrid);
  const customM01 = renderV2Motif(withCustom);
  assert.ok(customM01.includes('林远') && customM01.includes('>林<') && customM01.includes('>远<'), '自定义名须实时更新海报署名与文字私章');
  const gridSealDaily = { ...daily, owner: { ...daily.owner, seal: { ...daily.owner.seal, shape: 'grid' } } };
  const defaultGridSvg = renderV2Motif(buildEffectiveV2View(gridSealDaily, { customName: '', hideName: false }));
  const customGridSvg = renderV2Motif(buildEffectiveV2View(gridSealDaily, { customName: '林远', hideName: false }));
  assert.notEqual(customGridSvg, defaultGridSvg, 'grid 形状私章在填写自定义名后也须随名字实时更新');

  // 超长名字按 20 码点清洗截断，不溢出
  const overlong = buildEffectiveV2View(daily, { customName: '一二三四五六七八九十一二三四五六七八九十多余', hideName: false });
  assert.equal([...overlong.owner.name].length, MAX_CUSTOM_NAME_LEN);

  // 开启隐藏姓名时同时隐去自定义署名、恢复默认私章格子并脱敏主战场仓库名；关闭后恢复自定义名
  const dailyWithRepo = {
    ...daily,
    metrics: {
      ...daily.metrics,
      battlefield: {
        by: 'repo',
        rows: [{ name: 'secret-core-repo', code: '仓库 A', share: 0.72 }],
        unassigned: 0.28,
        count: 1,
        hardest: null,
      },
    },
  };
  for (const id of expectedMotifs) {
    const hiddenCustom = buildEffectiveV2View(dailyWithRepo, {
      draw: { ...daily.draw, motif: id },
      customName: '林远',
      hideName: true,
    });
    assert.equal(hiddenCustom.owner.name, '');
    assert.equal(hiddenCustom.owner.hidden, true);
    assert.equal(hiddenCustom.owner.seal, dailyWithRepo.owner.seal);
    const svg = renderV2Motif(hiddenCustom);
    assert.ok(!svg.includes('林远'), `${id} 开启隐藏姓名后仍残留自定义名`);
    assert.ok(!svg.includes('secret-core-repo'), `${id} 开启隐藏姓名后仍泄漏真实仓库名`);
  }
  const restored = buildEffectiveV2View(dailyWithRepo, { customName: '林远', hideName: false });
  assert.equal(restored.owner.name, '林远');
  assert.equal(restored.owner.hidden, false);

  // 自定义名字本地偏好存取（清洗持久化、清空删除键、隐私模式抛错不崩）
  const origWin = Object.getOwnPropertyDescriptor(globalThis, 'window');
  try {
    const bag = new Map();
    Object.defineProperty(globalThis, 'window', {
      value: {
        localStorage: {
          getItem: (k) => (bag.has(k) ? bag.get(k) : null),
          setItem: (k, v) => bag.set(k, String(v)),
          removeItem: (k) => bag.delete(k),
        },
      },
      configurable: true,
      writable: true,
    });
    assert.equal(loadCustomOwnerName(), '');
    saveCustomOwnerName('  林远 /secret/path  ');
    assert.equal(bag.get(CUSTOM_NAME_STORAGE_KEY), '林远');
    assert.equal(loadCustomOwnerName(), '林远');
    saveCustomOwnerName('   ');
    assert.equal(bag.has(CUSTOM_NAME_STORAGE_KEY), false);
    assert.equal(loadCustomOwnerName(), '');
  } finally {
    if (origWin) Object.defineProperty(globalThis, 'window', origWin);
    else delete globalThis.window;
  }
});

test('v104 发到飞书：ops 与 feishu_enabled 双条件门控、PNG 校验与分段上传、发件契约与回执提示', async () => {
  // 1. 双条件门控
  assert.equal(canSendUsageReportToFeishu(undefined), false);
  assert.equal(canSendUsageReportToFeishu(null), false);
  assert.equal(canSendUsageReportToFeishu({ ops: ['usage_report_dm'], feishu_enabled: false }), false);
  assert.equal(canSendUsageReportToFeishu({ ops: ['usage_report_dm'] }), false);
  assert.equal(canSendUsageReportToFeishu({ ops: ['settings'], feishu_enabled: true }), false);
  assert.equal(canSendUsageReportToFeishu({ ops: ['settings', 'usage_report_dm'], feishu_enabled: true }), true);

  // 2. 上传前校验：空文件、超过 10 MB、非 PNG 全部在客户端提前拦截
  const neverApi = {
    start: async () => { throw new Error('不应发起上传'); },
    part: async () => { throw new Error('不应发起上传'); },
    done: async () => { throw new Error('不应发起上传'); },
  };
  await assert.rejects(uploadPngParts(new Blob([], { type: 'image/png' }), 'a.png', neverApi), /为空/u);
  await assert.rejects(uploadPngParts(new Blob(['jpg'], { type: 'image/jpeg' }), 'a.png', neverApi), /不是 PNG/u);
  await assert.rejects(
    uploadPngParts({ size: USAGE_REPORT_PNG_MAX_BYTES + 1, type: 'image/png', slice: () => new Blob() }, 'a.png', neverApi),
    /超过 10 MB/u,
  );

  // 3. 分段上传 + 瞬时 502 自动重试 + 产出合法 usage_report_dm 发件请求（通过服务端 checkOutbox 契约校验）
  const rawBytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]);
  const pngBlob = new Blob([rawBytes], { type: 'image/png' });
  const uploadId = 'a'.repeat(32);
  const calls = { start: [], parts: [], done: [] };
  let flaky = true;
  const fakeApi = {
    start: async (body) => {
      calls.start.push(body);
      return { id: uploadId, parts: 2, part_bytes: 10 };
    },
    part: async (id, body) => {
      if (body.n === 1 && flaky) {
        flaky = false;
        const err = new Error('502');
        err.response = { status: 502, headers: { 'retry-after': '0' } };
        throw err;
      }
      calls.parts.push({ id, ...body });
    },
    done: async (id) => {
      calls.done.push(id);
      return { id, name: 'covey-用量战报-日报-2026-12-13-m01.png', mime: 'image/png', size: rawBytes.length, extra: 'drop' };
    },
  };
  const uploaded = await uploadPngParts(pngBlob, 'covey-用量战报-日报-2026-12-13-m01.png', fakeApi);
  assert.deepEqual(calls.start, [{ name: 'covey-用量战报-日报-2026-12-13-m01.png', mime: 'image/png', size: rawBytes.length }]);
  assert.equal(calls.parts.length, 2);
  assert.deepEqual(calls.done, [uploadId]);
  const rebuilt = Buffer.concat(calls.parts.map((p) => Buffer.from(p.data, 'base64')));
  assert.deepEqual(new Uint8Array(rebuilt), rawBytes, '分段 base64 还原字节须与原 PNG 逐字节一致');
  assert.deepEqual(uploaded, {
    id: uploadId,
    name: 'covey-用量战报-日报-2026-12-13-m01.png',
    mime: 'image/png',
    size: rawBytes.length,
  });

  const req = buildUsageReportDmRequest('dm-op-1', uploaded);
  assert.equal('topic_key' in req, false);
  assert.equal('project_key' in req, false);
  assert.deepEqual(Object.keys(req.payload), ['files']);
  checkOutbox('usage_report_dm', structuredClone(req.payload), req);

  // 4. 400 客户端错误不重试
  let startTries = 0;
  await assert.rejects(
    uploadPngParts(pngBlob, 'a.png', {
      start: async () => {
        startTries += 1;
        const err = new Error('bad request');
        err.response = { status: 400 };
        throw err;
      },
      part: async () => undefined,
      done: async () => uploaded,
    }),
    /bad request/u,
  );
  assert.equal(startTries, 1);

  // 5. 回执格式化与 opWords 命名：成功提示已发私聊，failed 原样显示后端 message
  assert.deepEqual(
    formatUsageReportDmOutcome({ phase: 'done', message: '已发到你和机器人的飞书私聊' }),
    { tone: 'ok', text: '已发到你和机器人的飞书私聊' },
  );
  assert.deepEqual(
    formatUsageReportDmOutcome({ phase: 'done', message: '' }),
    { tone: 'ok', text: '已发到你和机器人的飞书私聊' },
  );
  const exactErr = '还不知道你和机器人的飞书私聊，先在飞书里给机器人发一句话';
  assert.deepEqual(
    formatUsageReportDmOutcome({ phase: 'failed', message: exactErr }),
    { tone: 'err', text: exactErr },
  );
  assert.deepEqual(
    formatUsageReportDmOutcome({ phase: 'unsent', message: 'Network Error' }),
    { tone: 'err', text: opWords('unsent', 'Network Error') },
  );
  assert.deepEqual(
    formatUsageReportDmOutcome({ phase: 'timeout', message: '' }),
    { tone: 'warn', text: opWords('timeout') },
  );
  assert.equal(opLine({ kind: 'usage_report_dm', payload: {}, state: 'new', message: '' }), '发战报到飞书：已发出，等 Covey 处理…');
  assert.equal(opLine({ kind: 'usage_report_dm', payload: {}, state: 'done', message: '已发到你和机器人的飞书私聊' }), '已发到你和机器人的飞书私聊');
  assert.equal(opLine({ kind: 'usage_report_dm', payload: {}, state: 'failed', message: '这个 Covey 没接飞书，发不了' }), '发战报到飞书：没办成：这个 Covey 没接飞书，发不了');
});

test('v2.1 高清导出校验与 WebKit 同步复制：全画布像素占比防误判、无 2D 上下文返回 false、点击同步触发 clipboard.write', async () => {
  assert.equal(isV2CanvasReady(null), false);
  assert.equal(isV2CanvasReady({ width: 300, height: 150 }), false);
  // 非真画布、缺少 DOM 或拿不到 2D 上下文时一律返回 false（不留任何测试替身分支）
  assert.equal(isV2CanvasReady({ width: V2_EXPORT_W, height: V2_EXPORT_H }), false);
  assert.equal(isV2CanvasReady({ width: V2_EXPORT_W, height: V2_EXPORT_H, getContext: () => null }), false);
  assert.equal(isV2CanvasReady({ width: V2_EXPORT_W, height: V2_EXPORT_H, getContext: () => ({}) }), false);

  const makePixels = (total, fillPixel) => {
    const data = new Uint8ClampedArray(total * 4);
    for (let i = 0; i < total; i += 1) {
      const [r, g, b, a] = fillPixel(i);
      data[i * 4] = r;
      data[i * 4 + 1] = g;
      data[i * 4 + 2] = b;
      data[i * 4 + 3] = a;
    }
    return data;
  };
  const N = 1000;
  // 全透明拦截
  assert.equal(hasRenderedPosterPixels(makePixels(N, () => [0, 0, 0, 0]), N), false);
  // 透明占比过高（89% 不透明）拦截
  assert.equal(hasRenderedPosterPixels(makePixels(N, (i) => (i < 890 ? [245, 240, 230, 255] : [0, 0, 0, 0])), N), false);
  // 纯单色空白拦截
  assert.equal(hasRenderedPosterPixels(makePixels(N, () => [255, 255, 255, 255]), N), false);
  // 非主色占比 0.3%（低于 0.5%）拦截
  assert.equal(hasRenderedPosterPixels(makePixels(N, (i) => (i < 3 ? [20, 30, 40, 255] : [250, 248, 242, 255])), N), false);
  // 留白很多但非主色占 1%（如 m13/m24/m26 正常海报）放行
  assert.equal(hasRenderedPosterPixels(makePixels(N, (i) => (i < 10 ? [180, 48, 36, 255] : [250, 248, 242, 255])), N), true);

  const origNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const origCI = Object.getOwnPropertyDescriptor(globalThis, 'ClipboardItem');
  const setEnv = (nav, CI) => {
    Object.defineProperty(globalThis, 'navigator', { value: nav, configurable: true, writable: true });
    Object.defineProperty(globalThis, 'ClipboardItem', { value: CI, configurable: true, writable: true });
  };
  try {
    let writeSync = false;
    class FakeCI { constructor(map) { this.map = map; } }
    setEnv(
      { clipboard: { write: (items) => { writeSync = true; return Promise.resolve(items[0].map['image/png']).then(() => undefined); } } },
      FakeCI,
    );
    const pending = copyV2PngToClipboard(() => new Promise((r) => setTimeout(() => r(new Blob(['png'], { type: 'image/png' })), 10)));
    assert.equal(writeSync, true, 'v2 复制图片须在点击当下同步调用 clipboard.write');
    assert.equal(await pending, 'copied');

    // Safari 下若编码失败被包装成 NotAllowedError，仍须归类为 failed 而非误报 denied
    setEnv(
      {
        clipboard: {
          write: (items) => Promise.resolve(items[0].map['image/png']).catch(() => Promise.reject(Object.assign(new Error('not allowed'), { name: 'NotAllowedError' }))),
        },
      },
      FakeCI,
    );
    assert.equal(await copyV2PngToClipboard(async () => null), 'failed');

    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotAllowedError' })) } }, FakeCI);
    assert.equal(await copyV2PngToClipboard(async () => null, new Blob(['x'])), 'denied');

    setEnv({ clipboard: { write: () => Promise.reject(Object.assign(new Error('no'), { name: 'NotSupportedError' })) } }, FakeCI);
    assert.equal(await copyV2PngToClipboard(async () => null, new Blob(['x'])), 'unsupported');

    setEnv({ clipboard: { write: () => Promise.reject(new Error('io')) } }, FakeCI);
    assert.equal(await copyV2PngToClipboard(async () => null, new Blob(['x'])), 'failed');

    setEnv({}, undefined);
    assert.equal(await copyV2PngToClipboard(async () => null, new Blob(['x'])), 'unsupported');
  } finally {
    if (origNav) Object.defineProperty(globalThis, 'navigator', origNav);
    if (origCI) Object.defineProperty(globalThis, 'ClipboardItem', origCI);
    else delete globalThis.ClipboardItem;
  }
});

test('v2.1 源码与样式守卫：移除发群配文、接入自定义名字与发到飞书、去旧表单与黑话、无 dangerouslySetInnerHTML、样式全进 @layer 且零裸 hex', () => {
  const studio = fs.readFileSync(path.join(CV, 'UsageReportStudio.tsx'), 'utf8');
  const page = fs.readFileSync(path.join(CV, 'UsagePage.tsx'), 'utf8');
  const css = fs.readFileSync(path.join(CV, 'usageReport.css'), 'utf8');

  assert.match(page, /<UsageReportStudio\s*\/>/u, 'UsagePage 须直接接入 UsageReportStudio');
  assert.match(studio, /昨日收版/u, '日报须支持昨日收版');
  assert.match(studio, /今日实时/u, '日报须支持今日实时轻切');
  for (const label of ["'日报'", "'7 天'", "'30 天'", "'90 天'", "'全部'"]) {
    assert.ok(studio.includes(label), `5 档周期胶囊缺少 ${label}`);
  }
  assert.match(studio, /formatPeriodMetaLine\(/u, '顶栏须通过 formatPeriodMetaLine 展示 90 天有记录天数');
  assert.match(studio, /data-testid="ur-prev-card"/u, '操作区须提供上一张回退按钮');
  assert.match(studio, /上一张/u, '操作区须保留上一张文案');
  assert.match(studio, /data-testid="ur-reroll-card"/u, '换一张按钮须有稳定 testid');
  assert.doesNotMatch(studio, /发群配文|换一句|复制配文|ur-caption-box|captionPickId|eligibleShareCaptions|nextShareCaption/u, '右侧发群配文块与相关逻辑须彻底移除');
  assert.doesNotMatch(css, /\.ur-caption-|\.ur-quip-chip/u, 'usageReport.css 不得残留发群配文样式');
  assert.match(studio, /换一张/u, '须保留换一张即时重抽');
  assert.match(studio, /复制图片/u, '须保留复制图片按钮');
  assert.match(studio, /保存高清图/u, '须保留保存高清图按钮');
  assert.match(studio, /发到飞书/u, '须提供发到飞书按钮');
  assert.match(studio, /canSendUsageReportToFeishu\(/u, '发到飞书按钮须走 ops 与 feishu_enabled 双条件判断');
  assert.match(studio, /uploadPngParts\(/u, '发到飞书须经 /api/uploads 上传当前海报 PNG');
  assert.match(studio, /buildUsageReportDmRequest\(/u, '发到飞书须构造合法 usage_report_dm 发件请求');
  assert.match(studio, /sendOp\(/u, '发到飞书须经 sendOp 提交 /api/outbox 并跟进回执');
  assert.match(studio, /formatUsageReportDmOutcome\(/u, '发到飞书回执须按统一口径展示成功与后端失败原话');
  assert.match(studio, /actionLockRef\.current/u, '发送中与导出中须有同步防连点锁');
  assert.match(studio, /自定义名字/u, '操作区须提供自定义名字输入框');
  assert.match(studio, /data-testid="ur-custom-name"/u, '自定义名字输入框须有稳定 testid');
  assert.match(studio, /loadCustomOwnerName\(\)/u, '自定义名字须从本地偏好恢复');
  assert.match(studio, /saveCustomOwnerName\(/u, '自定义名字须写入本地偏好');
  assert.match(studio, /const \[hideName, setHideName\] = useState<boolean>\(false\)/u, '隐藏姓名开关须默认关闭（默认显示真名）');
  assert.match(studio, /console\.error\(/u, '渲染出错须记日志，不得静默吞错');
  assert.match(studio, /这张战报没画出来/u, '渲染出错须有独立提示，不得与零工时混用');
  const canvasSrc = fs.readFileSync(path.join(CV, 'usageReportV2Canvas.ts'), 'utf8');
  assert.doesNotMatch(canvasSrc, /instanceof\s+HTMLCanvasElement/u, '导出校验不得按 instanceof 识别测试替身');
  assert.match(studio, /readyBlobRef\.current\?\.svg ===/u, '缓存 PNG 须与生成它的 SVG 比对防隐藏姓名竞态');
  assert.match(studio, /reportQ\.isError && !views/u, '后台刷新失败不得卸掉已有战报画布');
  assert.match(studio, /reportQ\.isRefetchError/u, '后台刷新失败须原地展示灰字提示');
  assert.match(studio, /<ZoomStage\b/u, '查看大图须复用 ZoomStage');
  assert.doesNotMatch(studio, /dangerouslySetInnerHTML/u, '不得使用 dangerouslySetInnerHTML');
  assert.doesNotMatch(studio, /纸墨色盘|文案口吻|田野手账|值班指挥单|导出附署名|并行倍率|墙钟|并发脉冲|发 \/report|花名/u, '不得残留旧选模板表单与旧黑话');
  assert.match(studio, /当前浏览器不支持直接复制图片/u, '不支持剪贴板写图时须有清晰中文提示');

  const root = postcss.parse(css, { from: 'cv/usageReport.css' });
  const topLayers = [];
  root.each((node) => {
    if (node.type === 'comment') return;
    assert.equal(node.type, 'atrule', 'usageReport.css 顶层只允许 @layer');
    assert.equal(node.name, 'layer');
    topLayers.push(node.params.trim());
  });
  assert.deepEqual(topLayers, ['ui', 'phone']);
  root.walkDecls((d) => {
    assert.doesNotMatch(d.value, /#[0-9a-f]{3,8}\b/iu, `usageReport.css 不得出现裸 hex：${d.prop}: ${d.value}`);
  });
});

test('战报大图灯箱守卫：显式接入 lightbox.css、统一使用 lbx 类名体系、样式规则完整且手机热区达标', () => {
  const studio = fs.readFileSync(path.join(CV, 'UsageReportStudio.tsx'), 'utf8');
  const lbxCss = fs.readFileSync(path.join(CV, 'lightbox.css'), 'utf8');
  const urCss = fs.readFileSync(path.join(CV, 'usageReport.css'), 'utf8');

  // 1. 显式引入 lightbox.css，并接入 Dialog 焦点管理、路由关闭与高层弹层 Esc 避让
  assert.match(studio, /import\s+['"]\.\/lightbox\.css['"];/u, 'UsageReportStudio 须显式引入 lightbox.css');
  assert.match(studio, /<RouteCloseGuard\s+open=\{zoomOpen\}\s+onClose=\{closeZoom\}\s*\/>/u, '灯箱须接入切路由自动关闭');
  assert.match(
    studio,
    /details\.reason === 'escape-key' && isDialogCoveredByHigherModal\(zoomDlgRef\.current\)/u,
    '灯箱按 Esc 须避让更高层模态框（如命令面板）',
  );

  // 2. 提取 <DialogFullscreenContent> 整段，防止误用未定义的 lb / lb-* 类名退化成 static 掉到页底
  const dlgMatch = /<DialogFullscreenContent\b([\s\S]*?)<\/DialogFullscreenContent>/u.exec(studio);
  assert.ok(dlgMatch, 'UsageReportStudio 缺少 <DialogFullscreenContent>');
  const dlgBlock = dlgMatch[0];

  assert.match(dlgBlock, /zLayer="viewer"/u, '战报灯箱须声明 zLayer="viewer"');
  assert.match(dlgBlock, /initialFocus=\{zoomDlgRef\}/u, '战报灯箱打开后须将焦点移入弹层容器');
  assert.match(dlgBlock, /data-testid="usage-report-lightbox"/u, '战报灯箱须保留稳定的 data-testid');
  assert.match(dlgBlock, /className="[^"]*\blbx\b[^"]*"/u, 'DialogFullscreenContent 须使用 .lbx 类名承接全屏 fixed 定位');
  assert.match(dlgBlock, /onClick=\{\(\) => \{\s*if \(!zoomed\) closeZoom\(\);\s*\}\}/u, '放大态点击安全区留白不得误关灯箱');
  assert.doesNotMatch(
    dlgBlock,
    /className="[^"]*\b(?:lb|lb-bar|lb-t|lb-z|lb-z-fit|lb-b|lb-x)\b[^"]*"/u,
    '不得使用样式表中不存在的 lb / lb-* 类名',
  );

  // 3. 顶部工具条 6 项按钮与类名完整
  for (const marker of [
    'className="lbx-top"',
    'className="lbx-note"',
    'data-testid="ur-lbx-zoom-out"',
    'data-testid="ur-lbx-zoom-in"',
    'data-testid="ur-lbx-reset"',
    'data-testid="ur-lbx-save"',
    'data-testid="ur-lbx-copy"',
    'data-testid="ur-lbx-close"',
    'aria-label="缩小"',
    'aria-label="放大"',
    'aria-label="复原"',
    'aria-label="保存高清图"',
    'aria-label="复制图片"',
    'aria-label="关闭"',
  ]) {
    assert.ok(dlgBlock.includes(marker), `战报灯箱缺少：${marker}`);
  }

  // 4. 逐个核对灯箱内使用的静态类名均在 lightbox.css 或 usageReport.css 中有真实规则定义
  const definedClasses = new Set();
  const lbxRules = { ui: new Map(), phone: new Map() };
  for (const [from, raw] of [['cv/lightbox.css', lbxCss], ['cv/usageReport.css', urCss]]) {
    const root = postcss.parse(raw, { from });
    root.walkRules((rule) => {
      let layer = '';
      for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
        if (p.type === 'atrule' && p.name === 'layer') layer = p.params.trim();
      }
      for (const sel of rule.selectors) {
        for (const m of sel.matchAll(/\.([A-Za-z_][\w-]*)/gu)) definedClasses.add(m[1]);
        if (layer === 'ui' || layer === 'phone') {
          const map = lbxRules[layer].get(sel.trim()) || {};
          rule.each((d) => {
            if (d.type === 'decl') map[d.prop.toLowerCase()] = d.value.trim();
          });
          lbxRules[layer].set(sel.trim(), map);
        }
      }
    });
  }

  const usedClasses = new Set();
  for (const m of dlgBlock.matchAll(/className="([^"]+)"/gu)) {
    for (const cls of m[1].trim().split(/\s+/u)) {
      if (cls) usedClasses.add(cls);
    }
  }
  const undefinedClasses = [...usedClasses].filter((c) => !definedClasses.has(c));
  assert.deepEqual(undefinedClasses, [], `战报灯箱使用了样式表未定义的类名：${undefinedClasses.join(', ')}`);

  // 5. 核心定位与手机 44px 热区声明存在
  const lbxDecl = lbxRules.ui.get('.lbx') || {};
  assert.equal(lbxDecl.position, 'fixed', '.lbx 必须声明 position: fixed');
  assert.equal(lbxDecl['z-index'], 'var(--z-viewer)', '.lbx 必须声明 z-index: var(--z-viewer)');
  const phoneBtn = lbxRules.phone.get('.lbx-btn') || {};
  assert.equal(phoneBtn.width, 'var(--hit)', '手机端灯箱图标按钮须达 44px 热区');
  assert.equal(phoneBtn.height, 'var(--hit)', '手机端灯箱图标按钮须达 44px 热区');
  const phoneUrAct = lbxRules.phone.get('.lbx.lbx-ur .lbx-ur-act') || {};
  assert.equal(phoneUrAct['min-height'], 'var(--hit)', '手机端灯箱文字按钮须达 44px 热区');
  const phoneUrTop = lbxRules.phone.get('.lbx.lbx-ur .lbx-top') || {};
  assert.equal(phoneUrTop['flex-wrap'], 'wrap', '手机端灯箱顶栏须折行排布避免窄屏裁切关闭按钮');
});

test('战报预览区放大、高分屏 SVG 2 倍升格与右侧分层布局守卫', () => {
  const studio = fs.readFileSync(path.join(CV, 'UsageReportStudio.tsx'), 'utf8');
  const urCss = fs.readFileSync(path.join(CV, 'usageReport.css'), 'utf8');

  // 1. 全部 32 套母题经 upscaleSvgForHiDpi 后根标签升格为 1200×1640、保持 viewBox="0 0 600 820"，内部元素零误改
  const sampleView = {
    v: 2,
    period: 'weekly_7d',
    mode: 'complete',
    fallback: '',
    date_key: '2026-12-13',
    since: '2026-12-07',
    until: '2026-12-13',
    partial: false,
    cutoff: '24:00',
    label: '近 7 天周报 · 12.07–12.13',
    footnote: '',
    generated_at: 1797132000,
    owner: { name: '陈默', seed: '3dc2bb2aaf76', hidden: false, seal: { shape: 'square', grid: ['11011', '10101', '01110', '10101', '11011'] } },
    metrics: {
      hours: 817.2, workdays: 102.2, peak: 19, peak_at: '02:30', night_hours: 270.4, night_days: 7,
      created: 4102, done: 4053, stopped: 49, settled: 4102, pass_rate: 0.988, questions: 182, ask_every: 22.3,
      tools: [{ name: 'Antigravity', share: 0.627 }, { name: 'Claude Code', share: 0.362 }],
      top_tool: { name: 'Antigravity', share: 0.627 },
      streak: 58, days: 7, active_days: 7, best_day: { date: '2026-12-12', weekday: '周六', hours: 185.4 },
      weekend_hours: 265.8, hot_hour: 15,
    },
    hidden: [],
    no_interrupt: false,
    series: {
      hourly: Array.from({ length: 24 }, () => 8),
      days: Array.from({ length: 7 }, (_, i) => ({ date: `2026-12-${String(7 + i).padStart(2, '0')}`, weekday: '周一', hours: 100, done: 500, night: 30, peak: 12, weekend: i >= 5 })),
      matrix: Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => 8)),
    },
    draw: { seed: 1, nonce: 0, motif: 'm22', name: '撕角工作手账', series: 'art', series_name: '潮流视觉与手工拼贴', variant: 0 },
    copy: {
      poster: { id: 'p01', title: '凌晨安静跑完 270.4 小时', sub: '这 7 天总计 817.2 小时。' },
      caption: { id: 's01', voice: '平实', text: '全周 817.2 小时。' },
      quip: null,
    },
  };
  for (const id of registeredV2Motifs()) {
    const raw = renderV2Motif({ ...sampleView, draw: { ...sampleView.draw, motif: id } });
    const hi = upscaleSvgForHiDpi(raw);
    const rawOpen = /^<svg\b[^>]*>/u.exec(raw)?.[0] ?? '';
    const hiOpen = /^<svg\b[^>]*>/u.exec(hi)?.[0] ?? '';
    assert.ok(hiOpen.includes(`width="${V2_EXPORT_W}"`), `${id} 根标签须升格 width="${V2_EXPORT_W}"`);
    assert.ok(hiOpen.includes(`height="${V2_EXPORT_H}"`), `${id} 根标签须升格 height="${V2_EXPORT_H}"`);
    assert.ok(hiOpen.includes('viewBox="0 0 600 820"'), `${id} 根标签须保持 viewBox="0 0 600 820"`);
    assert.equal(hi.slice(hiOpen.length), raw.slice(rawOpen.length), `${id} 内部 SVG 节点不得被误改`);
  }

  // 2. 预览图接入 2 倍高清尺寸与 upscaleSvgForHiDpi
  assert.match(studio, /upscaleSvgForHiDpi\(svg\)/u, '预览 SVG Blob 须经 upscaleSvgForHiDpi 升格保高分屏清晰度');
  assert.match(studio, /width=\{V2_EXPORT_W\}/u, '预览 img 须声明 2 倍逻辑宽属性');
  assert.match(studio, /height=\{V2_EXPORT_H\}/u, '预览 img 须声明 2 倍逻辑高属性');

  // 3. 桌面大预览双栏、右侧按钮两行分层、去底部空洞与手机满宽守卫
  const root = postcss.parse(urCss, { from: 'cv/usageReport.css' });
  const rulesByLayer = { ui: new Map(), phone: new Map() };
  root.walkRules((rule) => {
    let layer = '';
    let inContainer = false;
    for (let p = rule.parent; p && p.type !== 'root'; p = p.parent) {
      if (p.type === 'atrule' && p.name === 'layer') layer = p.params.trim();
      if (p.type === 'atrule' && p.name === 'container') inContainer = true;
    }
    if (inContainer || (layer !== 'ui' && layer !== 'phone')) return;
    for (const sel of rule.selectors) {
      const map = rulesByLayer[layer].get(sel.trim()) || {};
      rule.each((d) => {
        if (d.type === 'decl') map[d.prop.toLowerCase()] = d.value.trim();
      });
      rulesByLayer[layer].set(sel.trim(), map);
    }
  });

  const studioRule = rulesByLayer.ui.get('.cv .ur-studio') || {};
  assert.doesNotMatch(studioRule['grid-template-columns'] || '', /^300px\b/u, '桌面端左侧预览不得再写死 300px 窄列');
  assert.match(studioRule['grid-template-columns'] || '', /^minmax\(0,\s*1fr\)\s+clamp\(/u, '桌面端须左侧大预览自适应、右侧受限宽操作栏');
  assert.equal(studioRule['align-items'], 'start', '桌面双栏须顶部对齐，避免拉伸右栏制造底部大片空白');

  const actionsRow = rulesByLayer.ui.get('.cv .ur-actions-row') || {};
  assert.equal(actionsRow.display, 'grid', '主按钮组须使用二维网格避免窄列挤断');
  assert.match(actionsRow['grid-template-columns'] || '', /repeat\(2,\s*minmax\(0,\s*1fr\)\)/u, '辅助按钮须两列等宽排布');
  const primaryBtn = rulesByLayer.ui.get('.cv .ur-act-primary') || {};
  assert.equal(primaryBtn['grid-column'], '1 / -1', '主按钮（发到飞书 / 保存高清图）须独占整行突出主次');

  const deskFoot = rulesByLayer.ui.get('.cv .ur-desk-foot') || {};
  assert.notEqual(deskFoot['margin-top'], 'auto', '隐私开关行不得用 margin-top:auto 拉出底部大片空洞');

  const phoneStageCol = rulesByLayer.phone.get('.cv .ur-stage-col') || {};
  assert.equal(phoneStageCol['max-width'], 'none', '手机端海报区须满宽展示，不再限死 332px');
});

test('5 周期视图、统一脱敏（含 stories/titles/battlefield values.rows）、aux 起始日标注、看点轮换与缺指标移出候选池', () => {
  const v2Web = path.join(ASSET_WEB, 'v2');
  const catalog = JSON.parse(fs.readFileSync(path.join(v2Web, 'motifs.json'), 'utf8'));
  const bank = JSON.parse(fs.readFileSync(path.join(v2Web, 'copy_bank.json'), 'utf8'));

  const makePeriodView = (period, daysCount, opts = {}) => {
    const days = Array.from({ length: daysCount }, (_, i) => {
      const dt = new Date(Date.UTC(2026, 9, 17 + i));
      const iso = dt.toISOString().slice(0, 10);
      const wd = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dt.getUTCDay()];
      return {
        date: iso,
        weekday: wd,
        hours: i === daysCount - 2 ? 185.4 : (i === 2 ? 0 : 42.0 + (i % 5) * 9),
        done: 120 + i * 3,
        created: 130 + i * 3,
        night: 12.0,
        peak: 10 + (i % 4),
        weekend: dt.getUTCDay() === 0 || dt.getUTCDay() === 6,
        inputs: 30,
      };
    });
    const last = days[days.length - 1];
    const first = days[0];
    return {
      v: 2,
      period,
      mode: period === 'daily' ? 'complete' : 'live',
      fallback: '',
      date_key: last.date,
      since: first.date,
      until: last.date,
      partial: period !== 'daily',
      cutoff: period === 'daily' ? '24:00' : '15:30',
      label: period === 'rolling_90d'
        ? `近 90 天 · 有记录的 ${daysCount} 天 · ${first.date.slice(5).replace('-', '.')}–${last.date.slice(5).replace('-', '.')}*`
        : `${period} · ${first.date.slice(5).replace('-', '.')}–${last.date.slice(5).replace('-', '.')}`,
      footnote: period === 'daily' ? '' : '* 12.14 截至 15:30',
      generated_at: 1797240000,
      span_days: period === 'daily' ? 1 : period === 'weekly_7d' ? 7 : period === 'rolling_30d' ? 30 : period === 'rolling_90d' ? 90 : null,
      actual_days: daysCount,
      first_date: '2026-10-17',
      coverage: {
        leverage: { share: 0.77, since: '2026-11-26', level: period === 'rolling_30d' || period === 'rolling_90d' ? 'aux' : 'full' },
        battlefield: { share: 0.82, since: null, level: 'aux' },
        sleep: { share: 0.77, since: '2026-11-26', level: period === 'rolling_30d' ? 'aux' : 'full' },
        hands: { share: 0.95, since: null, level: 'full' },
        tokens: { share: 0.98, since: null, level: 'full' },
        ...(opts.coverage || {}),
      },
      stories: [
        {
          key: 'book', family: 'book', shape: 'span', role: 'main', score: 62, since: null,
          values: { days: 11, rounds: 65, hours: 113.4, since: '2026-11-20', until: '2026-12-02' },
          text: { title: '一个话题追了 11 天', sub: '11.20 到 12.02，一共 65 轮' },
          anon: { title: '一个话题追了 11 天', sub: '11.20 到 12.02，一共 65 轮' },
        },
        {
          key: 'battlefield', family: 'field', shape: 'rank', role: 'main', score: 50, since: null,
          values: {
            by: 'repo',
            count: 5,
            rows: [
              { name: 'secret-vault-repo', code: '仓库 A', share: 0.71 },
              { name: 'private-core', code: '仓库 B', share: 0.19 },
            ],
          },
          text: { title: '碰了 5 个仓库，71% 的工时在 secret-vault-repo', sub: '排第二的 private-core 占 19%' },
          anon: { title: '碰了 5 个仓库，71% 的工时在 仓库 A', sub: '排第二的 仓库 B 占 19%' },
        },
        {
          key: 'leverage', family: 'leverage', shape: 'big', role: period === 'rolling_30d' ? 'aux' : 'main', score: 66,
          since: period === 'rolling_30d' ? '2026-11-26' : null,
          values: { owner_inputs: 180, minutes_per_input: 58.2 },
          text: { title: '说了 180 句话', sub: '平均一句换来 58 分钟的活' },
          anon: { title: '说了 180 句话', sub: '平均一句换来 58 分钟的活' },
        },
        {
          key: 'sleep', family: 'night', shape: 'span', role: 'main', score: 80, since: null,
          values: { date: last.date, from: '02:26', to: '09:19', away_hours: 6.9, ai_hours: 44.7, done: 222, topics: 60 },
          text: { title: '02:26 说完最后一句，09:19 才再开口', sub: '中间 6.9 小时，AI 跑了 44.7 小时' },
          anon: { title: '02:26 说完最后一句，09:19 才再开口', sub: '中间 6.9 小时，AI 跑了 44.7 小时' },
        },
        {
          key: 'hours', family: 'hours', shape: 'big', role: 'main', score: 0, since: null,
          values: { hours: 420.5, workdays: 52.6 },
          text: { title: 'AI 跑了 420.5 小时', sub: '折合 52.6 个工作日' },
          anon: { title: 'AI 跑了 420.5 小时', sub: '折合 52.6 个工作日' },
        },
      ],
      story: 'sleep',
      titles: [
        { key: 'stay', name: '钉子户', family: 'field', ratio: 1.18, text: '71% 的工时都在 secret-vault-repo', anon: '71% 的工时都在 仓库 A' },
        { key: 'serial', name: '连载作者', family: 'book', ratio: 1.57, text: '一个话题追了 11 天、65 轮', anon: '一个话题追了 11 天、65 轮' },
      ],
      owner: {
        name: '机密姓名',
        seed: 'SECRET_OWNER_SEED_99',
        hidden: false,
        seal: { shape: 'square', grid: ['10101', '01110', '11011', '01110', '10101'] },
      },
      metrics: {
        hours: 420.5,
        workdays: 52.6,
        peak: 14,
        peak_at: '14:20',
        night_hours: 96.4,
        night_days: Math.min(daysCount, 7),
        created: 1840,
        done: 1800,
        stopped: 12,
        settled: 1812,
        pass_rate: 0.993,
        questions: 45,
        ask_every: 40.2,
        tools: [{ name: 'Antigravity', share: 0.62 }, { name: 'Claude Code', share: 0.38 }],
        top_tool: { name: 'Antigravity', share: 0.62 },
        streak: 59,
        days: daysCount,
        active_days: daysCount - (daysCount > 3 ? 1 : 0),
        best_day: { date: days[Math.max(0, daysCount - 2)].date, weekday: days[Math.max(0, daysCount - 2)].weekday, hours: 185.4 },
        weekend_hours: 185.4,
        hot_hour: 14,
        busy_hours: 48.0,
        parallel_avg: 6.2,
        owner_inputs: 180,
        minutes_per_input: 58.2,
        rounds_per_input: 6.4,
        nonstop: { hours: 47.5, from: '12-11 10:50', to: '12-13 10:18', ongoing: false },
        nonstop_record: { hours: 111.9, from: '11-25 10:08', to: '11-30 02:03' },
        sleep: { date: last.date, from: '02:26', to: '09:19', away_hours: 6.9, ai_hours: 44.7, done: 222, topics: 60 },
        sleeps: [
          { date: first.date, from: '01:10', to: '08:20', away_hours: 7.2, ai_hours: 18.4, done: 64, topics: 18 },
          { date: last.date, from: '02:26', to: '09:19', away_hours: 6.9, ai_hours: 44.7, done: 222, topics: 60 },
        ],
        pass_streak: { current: 200, best_in_period: 660, record: 940, record_at: '12-08 17:25' },
        delegation: { lead_share: 0.72, leads: 5, dispatches: 120, topics: 90 },
        wow: period === 'weekly_7d' ? { hours: { this: 420.5, last: 320.0, change: 0.314 }, created: { this: 1840, last: 1400, change: 0.31 }, inputs: { this: 180, last: 210, change: -0.14 } } : null,
        deep_think_share: 0.96,
        models_by_hours: [{ name: 'Gemini 4 Neon', share: 0.56 }, { name: 'Opus', share: 0.44 }],
        tokens: { input: 114_540_000_000, cache_ratio: 0.971, output: 120_000_000, untracked: 0 },
        hands: { commands: 4200, failed: 180, edits: 1100, files: 360, subagents: 140, untracked: 0 },
        fiercest: { commands: 466, subagents: 12, tokens: 80_000_000 },
        battlefield: {
          by: 'repo',
          rows: [
            { name: 'secret-vault-repo', code: '仓库 A', share: 0.71 },
            { name: 'private-core', code: '仓库 B', share: 0.19 },
          ],
          unassigned: 0.1,
          count: 5,
          hardest: { days: 11, rounds: 65, hours: 113.4 },
        },
        book: period === 'daily' ? null : { rounds: 65, days: 11, hours: 113.4, since: '2026-11-20', until: '2026-12-02' },
        records: [{ key: 'created', value: 1840, previous: 1500, previous_date: '2026-12-01' }],
        near_records: [],
        ...(opts.metrics || {}),
      },
      hidden: period === 'daily' ? ['book', 'wow'] : (opts.hidden || []),
      no_interrupt: false,
      series: {
        hourly: Array.from({ length: 24 }, (_, h) => (h === 3 ? 16.2 : h === 14 ? 22.4 : 6.0)),
        days,
        matrix: daysCount <= 30 ? days.map(() => Array.from({ length: 24 }, () => 2.0)) : [],
      },
      draw: { seed: 42, nonce: 0, motif: 'm01', name: '瑞士国际大字报', series: 'print', series_name: '经典平面与印刷海报', variant: 0 },
      copy: {
        poster: { id: 'p25', title: '今天折合 52.6 个工作日', sub: 'AI 合计跑了 420.5 小时。', family: 'hours', prints: ['hours'] },
        caption: null,
        quip: null,
      },
    };
  };

  // 1. 5 档视图提取 + 90 天不满 90 天必显“有记录的 N 天” + 导出文件名
  const vDaily = makePeriodView('daily', 1);
  const vLive = { ...vDaily, mode: 'live', partial: true, cutoff: '15:30' };
  const v7 = makePeriodView('weekly_7d', 7);
  const v30 = makePeriodView('rolling_30d', 30);
  const v90 = makePeriodView('rolling_90d', 59);
  const vAll = makePeriodView('all', 59);
  const extracted = extractV2Views({
    views: { daily: vDaily, daily_live: vLive, weekly_7d: v7, rolling_30d: v30, rolling_90d: v90, all: vAll },
  });
  assert.ok(extracted);
  assert.deepEqual(availableV2Periods(extracted), ['daily', 'weekly_7d', 'rolling_30d', 'rolling_90d', 'all']);
  assert.equal(activeViewKey('rolling_30d', true), 'rolling_30d');
  assert.equal(activeViewKey('rolling_90d', false), 'rolling_90d');
  assert.equal(activeViewKey('all', false), 'all');
  assert.match(formatPeriodMetaLine(v90), /有记录的 59 天/u);
  // 即使上游 label 没写“有记录的”，formatPeriodMetaLine 仍自动补齐且不重复
  const shortLabel90 = { ...v90, label: '近 90 天 · 10.17–12.14*' };
  assert.match(formatPeriodMetaLine(shortLabel90), /有记录的 59 天/u);
  assert.equal((formatPeriodMetaLine(v90).match(/有记录的/gu) || []).length, 1);
  assert.equal(v2ReportFilename(v30, 'm33'), `covey-用量战报-近30天-${v30.date_key}-m33.png`);
  assert.equal(v2ReportFilename(v90, 'm34'), `covey-用量战报-近90天-${v90.date_key}-m34.png`);
  assert.equal(v2ReportFilename(vAll, 'm34'), `covey-用量战报-全部-${vAll.date_key}-m34.png`);

  // 2. 统一脱敏入口（buildEffectiveV2View 与 registry.js renderMotif）双入口拦截且不改原对象
  const effHidden = buildEffectiveV2View(v30, { hideName: true });
  assert.equal(effHidden.owner.name, '');
  assert.equal(effHidden.owner.hidden, true);
  assert.equal(effHidden.metrics.battlefield.rows[0].name, '仓库 A');
  assert.equal(effHidden.metrics.battlefield.rows[1].name, '仓库 B');
  const bfStory = effHidden.stories.find((s) => s.key === 'battlefield');
  assert.equal(bfStory.text.title, bfStory.anon.title);
  assert.ok(!bfStory.text.title.includes('secret-vault-repo'));
  assert.equal(bfStory.values.rows[0].name, '仓库 A');
  assert.equal(bfStory.values.rows[1].name, '仓库 B');
  assert.equal(effHidden.titles[0].text, effHidden.titles[0].anon);
  assert.ok(!effHidden.titles[0].text.includes('secret-vault-repo'));
  // 原对象丝毫未被修改
  assert.equal(v30.owner.name, '机密姓名');
  assert.equal(v30.metrics.battlefield.rows[0].name, 'secret-vault-repo');
  assert.equal(v30.stories.find((s) => s.key === 'battlefield').values.rows[0].name, 'secret-vault-repo');
  assert.ok(v30.titles[0].text.includes('secret-vault-repo'));

  // 绕过 buildEffectiveV2View 直接调用 registry.js renderMotif 同样彻底脱敏且不改原对象
  const rawHidden = { ...v30, owner: { ...v30.owner, hidden: true } };
  const sanitized = globalThis.CoveyReport.kit.sanitizeViewForPrivacy(rawHidden);
  assert.equal(sanitized.owner.name, '');
  assert.equal(sanitized.owner.seed, 'covey-anon');
  assert.equal(sanitized.metrics.battlefield.rows[0].name, '仓库 A');
  assert.equal(sanitized.stories.find((s) => s.key === 'battlefield').text.title, sanitized.stories.find((s) => s.key === 'battlefield').anon.title);
  assert.equal(sanitized.stories.find((s) => s.key === 'battlefield').values.rows[0].name, '仓库 A');
  assert.equal(sanitized.titles[0].text, sanitized.titles[0].anon);
  assert.equal(rawHidden.owner.name, '机密姓名');
  assert.equal(rawHidden.metrics.battlefield.rows[0].name, 'secret-vault-repo');
  for (const id of registeredV2Motifs()) {
    const svg = renderV2Motif({ ...rawHidden, draw: { ...rawHidden.draw, motif: id, variant: 0 } });
    for (const secret of ['机密姓名', 'SECRET_OWNER_SEED_99', 'secret-vault-repo', 'private-core']) {
      assert.ok(!svg.includes(secret), `${id} 在 registry 入口匿名态泄漏「${secret}」`);
    }
  }

  // 3. aux 覆盖率仅在 since 非空时标“自某日起”，battlefield since=null 绝不印空日期
  assert.equal(coverageAuxNote(v30, 'leverage'), '自 11.26 起');
  assert.equal(coverageAuxNote(v30, 'battlefield'), '');
  assert.equal(coverageAuxNote(v30, 'tokens'), '');
  assert.equal(storyAuxNote(v30.stories.find((s) => s.key === 'leverage')), '自 11.26 起');
  assert.equal(storyAuxNote(v30.stories.find((s) => s.key === 'battlefield')), '');
  assert.equal(globalThis.CoveyReport.kit.coverageNote(v30, 'leverage'), '自 11.26 起');
  assert.equal(globalThis.CoveyReport.kit.coverageNote(v30, 'battlefield'), '');
  const m35AuxSvg = renderV2Motif({ ...v30, draw: { ...v30.draw, motif: 'm35', variant: 0 } });
  assert.ok(m35AuxSvg.includes('自 11.26 起'), 'm35 在 leverage 为 aux 且 since 非空时应标自某日起');
  const m35FullSvg = renderV2Motif({ ...v7, draw: { ...v7.draw, motif: 'm35', variant: 0 } });
  assert.ok(!m35FullSvg.includes('自 ') && !m35FullSvg.includes('自 起'), 'm35 在 full 档不应误印自某日起');

  // 4. m02/m03/m16/m23 与全部新专卡（m33–m44）缺指标时彻底移出候选池，m20/m22 已收起永不入池
  const missingView = makePeriodView('weekly_7d', 7, {
    hidden: ['leverage', 'nonstop', 'hands', 'tokens', 'book', 'sleep', 'model_shifts', 'milestones', 'record_wall', 'records', 'near_records', 'first_day', 'agree', 'pass_streak', 'wow'],
    metrics: {
      owner_inputs: 0, minutes_per_input: null, nonstop: null, hands: null, tokens: null, book: null, sleep: null, sleeps: [],
      model_shifts: null, milestones: [], record_wall: [], records: [], near_records: [], first_day: null, agree: null, pass_streak: null, wow: null,
    },
  });
  missingView.titles = [];
  const eligibleIds = new Set(eligibleMotifsForView(missingView, catalog).map((m) => m.id));
  for (const gated of ['m02', 'm03', 'm16', 'm20', 'm22', 'm23', 'm33', 'm35', 'm36', 'm37', 'm38', 'm39', 'm40', 'm41', 'm43', 'm44']) {
    assert.equal(eligibleIds.has(gated), false, `${gated} 缺指标/已收起时未移出候选池`);
    assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === gated), missingView), false);
  }
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm34'), vDaily), false, 'm34 日报单日应移出候选池');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm37'), vDaily), false, 'm37 日报单日应移出候选池');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm42'), vDaily), false, 'm42 日报单日应移出候选池');
  // 即使后端初始抽到 m16 或已收起的 m20，resolveInitialV2Card 也自动改挑在役合格母题
  for (const badInit of ['m16', 'm20', 'm22']) {
    const fixed = resolveInitialV2Card({ ...missingView, draw: { ...missingView.draw, motif: badInit, series: 'objects' } }, catalog, bank);
    assert.ok(eligibleIds.has(fixed.draw.motif), `resolveInitialV2Card 未替换 ${badInit}：${fixed.draw.motif}`);
  }
  const initFixed = resolveInitialV2Card({ ...missingView, draw: { ...missingView.draw, motif: 'm16', series: 'objects' } }, catalog, bank);
  assert.ok(eligibleIds.has(initFixed.draw.motif), `resolveInitialV2Card 未替换不合格初始母题：${initFixed.draw.motif}`);
  let rollDraw = initFixed.draw;
  let rollPoster = initFixed.poster?.id ?? null;
  let rollRecent = [];
  for (let i = 0; i < 40; i += 1) {
    const nxt = rerollCardLocally(missingView, rollDraw, rollPoster, rollRecent, catalog, bank);
    assert.ok(eligibleIds.has(nxt.draw.motif), `第 ${i + 1} 次换一张抽中了缺指标母题 ${nxt.draw.motif}`);
    rollDraw = nxt.draw;
    rollPoster = nxt.poster?.id ?? null;
    rollRecent = nxt.recent;
  }

  // 5. 「换一张」按看点列表顺序轮换，且标题与母题主体零家族冲突（自动去重测试：5 周期 × 全部合格母题）
  const leads7 = leadStoriesOf(v7);
  assert.ok(leads7.length >= 3 && !leads7.includes('hours'), '主角看点应排除兜底工时');
  let curS = leads7[0];
  let curD = v7.draw;
  let curP = v7.copy.poster?.id ?? null;
  let curR = [];
  const visitedStories = [curS];
  for (let i = 0; i < leads7.length; i += 1) {
    const r = rerollCardLocally(v7, curD, curP, curR, catalog, bank, curS);
    visitedStories.push(r.story);
    curS = r.story;
    curD = r.draw;
    curP = r.poster?.id ?? null;
    curR = r.recent;
  }
  assert.deepEqual(visitedStories.slice(0, leads7.length), leads7, '换一张应依次轮换全部主角看点');
  assert.equal(visitedStories[leads7.length], leads7[0], '看点轮完一圈后应回到首位');

  // 同图家族去重自动测试：覆盖 5 周期 × 全部合格母题，标题短句家族与母题 hero_families 零重叠
  for (const pv of [vDaily, v7, v30, v90, vAll]) {
    const elig = eligibleMotifsForView(pv, catalog);
    for (const mEntry of elig) {
      const heroSet = new Set(mEntry.hero_families ?? []);
      if (heroSet.size === 0) continue;
      const resolved = resolveInitialV2Card({ ...pv, draw: { ...pv.draw, motif: mEntry.id, series: mEntry.series } }, catalog, bank);
      if (resolved.poster) {
        const pf = posterTemplateFamilies(resolved.poster);
        for (const hf of heroSet) {
          assert.equal(pf.has(hf), false, `${pv.period}/${mEntry.id} 初始标题(${resolved.poster.id}) 与主体家族 ${hf} 冲突`);
        }
      }
      // 直接向 registry.renderMotif 塞一条撞工时家族的标题，入口也应自动替换掉原冲突标题
      if (heroSet.has('hours')) {
        const clashSvg = renderV2Motif({ ...pv, draw: { ...pv.draw, motif: mEntry.id, variant: 0 } });
        assert.ok(!clashSvg.includes('今天折合 52.6 个工作日'), `${pv.period}/${mEntry.id} 未在渲染入口拦截撞工时家族标题`);
      }
    }
  }

  // 6. 首图看点对齐与 30/90 天多日母题防叠字回归
  const initM24 = resolveInitialV2Card({ ...v90, draw: { ...v90.draw, motif: 'm24', series: 'objects' } }, catalog, bank);
  assert.equal(initM24.story, 'battlefield', '首图为 m24 护照时本张看点应自动对齐 battlefield');
  const v30Long = {
    ...v30,
    series: {
      ...v30.series,
      days: Array.from({ length: 30 }, (_, i) => ({
        date: `2026-11-${String((i % 28) + 1).padStart(2, '0')}`,
        weekday: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][i % 7],
        hours: 40 + (i % 9) * 12,
        night: 8 + (i % 5) * 3,
        done: 120 + i * 5,
        peak: 4 + (i % 15),
      })),
      matrix: Array.from({ length: 30 }, () => Array.from({ length: 24 }, (_, h) => (h % 3 === 0 ? 4.2 : 1.1))),
    },
  };
  for (const mid of ['m01', 'm15', 'm18', 'm19', 'm26', 'm27', 'm29', 'm31']) {
    const svg = renderV2Motif({ ...v30Long, draw: { ...v30Long.draw, motif: mid, variant: 0 } });
    const wkHits = (svg.match(/>周[一二三四五六日]\*?<\/text>/gu) || []).length;
    assert.ok(wkHits <= 7, `${mid} 在 30 天视图中仍输出了 ${wkHits} 个逐日周几标签，存在叠字风险`);
  }

  // 7. flaggedCopyV2 与 Python report_copy.py 口径一致（放行 nonstop 的没停过，拦截 AI 味与过头词）
  assert.equal(flaggedCopyV2('从 08:00 一直转，没停过', 'nonstop', { nonstop: '14.5' }), '');
  assert.equal(flaggedCopyV2('从 08:00 一直转，没停过', 'hours', { nonstop: '14.5' }), '没停过');
  for (const bad of ['效率之王', '今天封神了', '稀有度前 1%', '百分位 99%', '效率拉满', '睡后收菜']) {
    assert.ok(flaggedCopyV2(bad), `未拦截禁词/过头词：${bad}`);
  }
});

test('多周期审查回归：入口门控、30/60/90 天标签防叠字与防重字、30 天同比纪录、m34 180/365 天画布边界与系列对齐', () => {
  const v2Dir = path.join(ASSET_WEB, 'v2');
  const catalog = JSON.parse(fs.readFileSync(path.join(v2Dir, 'motifs.json'), 'utf8'));
  const bank = JSON.parse(fs.readFileSync(path.join(v2Dir, 'copy_bank.json'), 'utf8'));
  const coveyReport = globalThis.CoveyReport;
  assert.ok(coveyReport && coveyReport.kit, 'CoveyReport 共享注册表未挂载');
  assert.equal(coveyReport.kit.cards, undefined, '死代码 kit.cards 应已移除');
  assert.equal(catalog.motifs.find((m) => m.id === 'm34')?.name, '最忙那天的红圈', 'm34 母题名应更新为「最忙那天的红圈」');

  // 0. registry.js 注册表元数据（series / requires / heroFamilies / variants）与 motifs.json 逐套一致
  for (const mEntry of catalog.motifs) {
    const meta = coveyReport.info(mEntry.id);
    assert.ok(meta, `${mEntry.id} 未在 registry.js 注册`);
    assert.equal(meta.series, mEntry.series, `${mEntry.id} series 与 motifs.json 不一致`);
    assert.deepEqual([...meta.requires].sort(), [...(mEntry.requires || [])].sort(), `${mEntry.id} requires 与 motifs.json 不一致`);
    assert.equal(meta.palettes.length, mEntry.variants, `${mEntry.id} 配色变体数与 motifs.json 不一致`);
  }

  const makeLongDays = (count, startIso = '2026-01-01') => {
    const startMs = Date.parse(`${startIso}T00:00:00Z`);
    const wk = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
    return Array.from({ length: count }, (_, i) => {
      const dt = new Date(startMs + i * 86400000);
      const iso = dt.toISOString().slice(0, 10);
      const dow = dt.getUTCDay();
      return {
        date: iso,
        weekday: wk[dow],
        hours: i % 11 === 0 ? 0 : 12 + (i % 7) * 9.5 + (i === Math.floor(count / 2) ? 90 : 0),
        night: 2 + (i % 5) * 1.5,
        done: 40 + (i % 13) * 7,
        peak: 3 + (i % 14),
        weekend: dow === 0 || dow === 6,
      };
    });
  };
  const makeRichLongView = (period, count, startIso = '2026-09-15') => {
    const days = makeLongDays(count, startIso);
    const first = days[0];
    const last = days[days.length - 1];
    const best = days.reduce((a, b) => (b.hours > a.hours ? b : a), days[0]);
    const totalH = days.reduce((acc, d) => acc + d.hours, 0);
    return {
      v: 2,
      period,
      span_days: period === 'daily' ? 1 : period === 'weekly_7d' ? 7 : period === 'rolling_30d' ? 30 : period === 'rolling_90d' ? 90 : null,
      actual_days: count,
      first_date: first.date,
      mode: 'complete',
      fallback: '',
      date_key: last.date,
      since: first.date,
      until: last.date,
      partial: period !== 'daily',
      cutoff: period === 'daily' ? '24:00' : '14:30',
      label: period === 'rolling_90d'
        ? `近 90 天 · 有记录的 ${count} 天 · ${first.date.slice(5).replace('-', '.')}–${last.date.slice(5).replace('-', '.')}*`
        : `${period} · ${first.date.slice(5).replace('-', '.')}–${last.date.slice(5).replace('-', '.')}`,
      footnote: period === 'daily' ? '' : `* ${last.date.slice(5).replace('-', '.')} 截至 14:30`,
      generated_at: 1797240000,
      owner: { name: '张三', seed: 'seed-multiperiod', hidden: false, seal: { shape: 'square', grid: ['10101', '01110', '11011', '01110', '10101'] } },
      metrics: {
        hours: Number(totalH.toFixed(1)),
        workdays: Number((totalH / 8).toFixed(1)),
        peak: 18,
        peak_at: '14:20',
        night_hours: 120.5,
        night_days: Math.min(count, 20),
        created: 4800,
        done: 4500,
        stopped: 30,
        settled: 4530,
        pass_rate: 0.993,
        questions: 60,
        ask_every: 80,
        tools: [{ name: 'Antigravity', share: 0.6 }, { name: 'Claude Code', share: 0.4 }],
        top_tool: { name: 'Antigravity', share: 0.6 },
        streak: Math.min(count, 45),
        days: count,
        active_days: days.filter((d) => d.hours > 0).length,
        best_day: { date: best.date, weekday: best.weekday, hours: best.hours },
        weekend_hours: 420.5,
        hot_hour: 14,
        busy_hours: 96,
        parallel_avg: 6.1,
        owner_inputs: 320,
        minutes_per_input: 45,
        rounds_per_input: 5.2,
        nonstop: { hours: 36.5, from: '10-10 08:00', to: '10-11 20:30', ongoing: false },
        sleep: { date: last.date, from: '01:30', to: '08:40', away_hours: 7.2, ai_hours: 22.4, done: 110, topics: 20 },
        sleeps: [
          { date: first.date, from: '01:20', to: '08:10', away_hours: 6.8, ai_hours: 14.5, done: 60, topics: 12 },
          { date: last.date, from: '01:30', to: '08:40', away_hours: 7.2, ai_hours: 22.4, done: 110, topics: 20 },
        ],
        pass_streak: { current: 180, best_in_period: 520, record: 720, record_at: '10-18 16:00' },
        delegation: { lead_share: 0.62, leads: 4, dispatches: 90, topics: 50 },
        deep_think_share: 0.92,
        models_by_hours: [{ name: 'Gemini 4 Neon', share: 0.58 }, { name: 'Opus', share: 0.42 }],
        tokens: { input: 92_000_000_000, cache_ratio: 0.96, output: 110_000_000, untracked: 0 },
        hands: { commands: 3600, failed: 120, edits: 880, files: 240, subagents: 96, untracked: 0 },
        battlefield: { by: 'project', rows: [{ name: '专项甲', code: '专项 A', share: 0.52 }, { name: '专项乙', code: '专项 B', share: 0.28 }], unassigned: 0.2, count: 6, hardest: { days: 9, rounds: 58, hours: 88.4 } },
        book: { days: 9, rounds: 58, hours: 88.4, since: '2026-10-02', until: '2026-10-10' },
        records: [{ key: 'created', value: 4800, previous: 3900, previous_date: '2026-09-01' }],
        near_records: [],
        agree: { picked: 82, counted: 96 },
        reply: { count: 80, median_s: 162, p25_s: 90, p75_s: 310, within5_share: 0.72, fastest_s: 15, slowest_s: 2400 },
        model_shifts: {
          lead_days: { 'Gemini 4 Neon': Math.max(1, Math.floor(count * 0.55)), Opus: Math.max(1, count - Math.floor(count * 0.55)) },
          swaps: [
            { date: days[Math.floor(count * 0.35)]?.date || first.date, from: 'Opus', to: 'Gemini 4 Neon' },
            { date: days[Math.floor(count * 0.72)]?.date || last.date, from: 'Gemini 4 Neon', to: 'Opus' },
          ],
          alternation: null,
          current: { name: 'Opus', since: days[Math.floor(count * 0.72)]?.date || last.date, days: Math.max(1, count - Math.floor(count * 0.72)) },
          first_seen: [{ name: 'Opus', date: first.date }, { name: 'Gemini 4 Neon', date: days[Math.min(count - 1, 5)]?.date || first.date }],
          week_shift: { name: 'Gemini 4 Neon', from: { since: first.date, until: first.date, share: 0.25 }, to: { since: last.date, until: last.date, share: 0.58 } },
        },
        milestones: [
          { key: 'created', value: 10000, date: days[Math.floor(count * 0.6)]?.date || last.date },
          { key: 'hours', value: 2000, date: days[Math.floor(count * 0.4)]?.date || first.date },
        ],
        next_milestones: [{ key: 'created', value: 20000, left: 6200 }],
        first_day: { date: first.date, created: 16, hours: 4.5, models: ['Opus'] },
        record_wall: [
          { key: 'hours', value: best.hours, date: best.date },
          { key: 'created', value: 930, date: best.date },
          { key: 'nonstop', value: 36.5, date: last.date },
          { key: 'pass_streak', value: 720, date: last.date },
        ],
      },
      hidden: [],
      no_interrupt: false,
      series: {
        hourly: Array.from({ length: 24 }, (_, h) => (h === 14 ? 22.4 : 6.2)),
        days: days.map((d, i) => ({ ...d, created: d.done + 8, inputs: 20 + (i % 9) * 4 })),
        matrix: count <= 30 ? days.map(() => Array.from({ length: 24 }, () => 1.5)) : [],
        models: {
          names: ['Gemini 4 Neon', 'Opus'],
          days: days.map((d, i) => ({
            date: d.date,
            rounds: { Opus: i < count * 0.35 || i >= count * 0.72 ? 80 : 40, 'Gemini 4 Neon': i >= count * 0.35 && i < count * 0.72 ? 90 : 35 },
            other: 2,
            lead: i >= count * 0.35 && i < count * 0.72 ? 'Gemini 4 Neon' : 'Opus',
          })),
          weeks: [],
        },
      },
      stories: [
        { key: 'book', family: 'book', shape: 'span', role: 'main', score: 80, since: null, values: {}, text: { title: '一个话题追了 9 天', sub: '开了 58 轮' }, anon: { title: '一个话题追了 9 天', sub: '开了 58 轮' } },
        { key: 'tokens', family: 'scale', shape: 'big', role: 'main', score: 70, since: null, values: {}, text: { title: '吃进 920 亿 token', sub: '缓存 96%' }, anon: { title: '吃进 920 亿 token', sub: '缓存 96%' } },
      ],
      story: 'book',
      titles: [{ key: 'serial', name: '连载作者', family: 'book', ratio: 1.5, text: '一个话题追了 9 天', anon: '一个话题追了 9 天' }],
      draw: { seed: 99, nonce: 0, motif: 'm01', name: '瑞士国际大字报', series: 'print', series_name: '经典平面与印刷海报', variant: 0 },
      copy: { poster: { id: 'p54', title: '连着 520 轮一次跑通', sub: '稳得住节奏。' }, caption: null, quip: null },
    };
  };

  // 1. 共享 registry.js 入口统一门控（覆盖飞书 /report 与网页），缺指标切同系列合格母题，绝不编造数据或切到 m20/m22
  const vDayMissing = makeRichLongView('daily', 1, '2026-12-14');
  vDayMissing.hidden = ['book', 'leverage', 'nonstop', 'sleep', 'hands', 'tokens', 'model_shifts', 'milestones', 'record_wall', 'records', 'near_records', 'first_day', 'agree', 'pass_streak', 'wow'];
  vDayMissing.metrics = {
    ...vDayMissing.metrics,
    book: null, owner_inputs: 0, minutes_per_input: 0, nonstop: null, sleep: null, sleeps: [], hands: null, tokens: null,
    model_shifts: null, milestones: [], record_wall: [], records: [], near_records: [], first_day: null, agree: null, pass_streak: null, wow: null,
  };
  vDayMissing.titles = [];
  for (const gated of ['m02', 'm03', 'm16', 'm23', 'm33', 'm34', 'm35', 'm36', 'm37', 'm38', 'm39', 'm40', 'm41', 'm42', 'm43', 'm44']) {
    const svg = renderV2Motif({ ...vDayMissing, draw: { ...vDayMissing.draw, motif: gated, variant: 0 } });
    assert.ok(!svg.includes(`data-motif="${gated}"`), `${gated} 缺指标/单日未在 registry.js 入口切离`);
    assert.ok(!svg.includes('data-motif="m20"') && !svg.includes('data-motif="m22"'), `${gated} 门控回落到了已收起母题`);
    assert.ok(!svg.includes('00:00') || !svg.includes('07:00') || !svg.includes('间隔 7 小时'), `${gated} 退回仍编造了 00:00/07:00`);
    assert.ok(!svg.includes('亲口说出的 1 句话'), `${gated} 退回仍编造了 1 句话`);
  }

  // 2. 60 天与 90 天视图：全部 36 套母题同行底部刻度标签零重叠（独立估宽校验）
  const estWidth = (str, fs) => {
    let w = 0;
    for (const ch of str) {
      w += /[\u2e80-\u9fff\uff00-\uffef]/.test(ch) ? 0.98 : /[.,:· ]/.test(ch) ? 0.32 : /[0-9]/.test(ch) ? 0.58 : 0.6;
    }
    return w * fs;
  };
  for (const [period, count] of [['rolling_30d', 30], ['rolling_90d', 60], ['rolling_90d', 90]]) {
    const lv = makeRichLongView(period, count, period === 'rolling_30d' ? '2026-11-15' : '2026-09-15');
    for (const mEntry of catalog.motifs) {
      const svg = renderV2Motif({ ...lv, draw: { ...lv.draw, motif: mEntry.id, variant: 0 } });
      // 跟踪嵌套 <g transform="translate(tx,ty)"> 还原世界坐标，检查全部 36 套母题同行日期刻度零重叠且无重复相同日期
      const items = [];
      const rowTexts = [];
      const stack = [{ tx: 0, ty: 0, rot: false }];
      for (const match of svg.matchAll(/<(\/?)(g|text)\b([^>]*)>(?:([\s\S]*?)<\/text>)?/gu)) {
        const [, slash, tag, attrs, body] = match;
        if (tag === 'g') {
          if (slash) {
            if (stack.length > 1) stack.pop();
          } else if (!attrs.trim().endsWith('/')) {
            const cur = stack[stack.length - 1];
            const tf = (/transform="([^"]+)"/u.exec(attrs) || [])[1] || '';
            const tr = /translate\(\s*([-\d.]+)(?:[\s,]+([-\d.]+))?\s*\)/u.exec(tf);
            const dx = tr ? Number(tr[1]) : 0;
            const dy = tr && tr[2] != null ? Number(tr[2]) : 0;
            stack.push({ tx: cur.tx + dx, ty: cur.ty + dy, rot: cur.rot || /rotate\(/u.test(tf) });
          }
          continue;
        }
        if (slash || body == null) continue;
        const txt = body.replace(/<[^>]+>/gu, '').trim();
        // 单个 <text> 内禁止出现连续重复相同日期（如 11.25 11.25）
        const dupInOne = /\b(\d{2}\.\d{2})\s+\1\b/u.exec(txt);
        assert.equal(dupInOne, null, `${count} 天 ${mEntry.id} 单个文本内出现重复日期：「${txt}」`);
        const cur = stack[stack.length - 1];
        const x = Number((/x="([^"]+)"/u.exec(attrs) || [])[1]) + cur.tx;
        const y = Number((/y="([^"]+)"/u.exec(attrs) || [])[1]) + cur.ty;
        const fs = Number((/font-size="([^"]+)"/u.exec(attrs) || [])[1] || 12);
        const anchor = (/text-anchor="([^"]+)"/u.exec(attrs) || [])[1] || 'start';
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (/^\d{2}\.\d{2}\*?$/u.test(txt)) {
          rowTexts.push({ txt: txt.replace(/\*$/u, ''), y, x });
        }
        if (!/^\d{2}\.\d{2}(?:–\d{2}\.\d{2})?\*?$/u.test(txt)) continue;
        const w = estWidth(txt, fs);
        const left = anchor === 'middle' ? x - w / 2 : anchor === 'end' ? x - w : x;
        items.push({ txt, y, left, right: left + w });
      }
      items.sort((a, b) => a.y - b.y || a.left - b.left);
      for (let i = 1; i < items.length; i += 1) {
        const prev = items[i - 1];
        const cur = items[i];
        if (Math.abs(prev.y - cur.y) < 4) {
          assert.ok(
            prev.right <= cur.left + 1,
            `${count} 天 ${mEntry.id} 同行日期标签重叠：「${prev.txt}」右缘 ${prev.right.toFixed(1)} > 「${cur.txt}」左缘 ${cur.left.toFixed(1)}`,
          );
        }
      }
      rowTexts.sort((a, b) => a.y - b.y || a.x - b.x);
      for (let i = 1; i < rowTexts.length; i += 1) {
        const prev = rowTexts[i - 1];
        const cur = rowTexts[i];
        if (Math.abs(prev.y - cur.y) < 4) {
          assert.notEqual(prev.txt, cur.txt, `${count} 天 ${mEntry.id} 同行出现两个相同日期：${prev.txt}`);
        }
      }
    }
  }

  // 3. m34 在 180 天与 365 天自动切按周聚合，所有圆心+半径与星芒严格落在画布安全网格 [0,600]×[200,640] 内
  for (const spanDays of [180, 365]) {
    const vUltra = makeRichLongView('all', spanDays, '2025-12-15');
    const m34Svg = renderV2Motif({ ...vUltra, draw: { ...vUltra.draw, motif: 'm34', variant: 0 } });
    assert.ok(m34Svg.includes('data-motif="m34"'), `m34 ${spanDays} 天未正常渲染`);
    assert.ok(m34Svg.includes('按每周工时定圆面积') || m34Svg.includes('按每 2 周'), `m34 ${spanDays} 天未切到按周聚合`);
    let circleCount = 0;
    const m34Body = m34Svg.replace(/<defs>[\s\S]*?<\/defs>/gu, '');
    for (const cm of m34Body.matchAll(/<circle\b([^>]*)\/>/gu)) {
      const attrs = cm[1];
      const cx = Number((/cx="([^"]+)"/u.exec(attrs) || [])[1]);
      const cy = Number((/cy="([^"]+)"/u.exec(attrs) || [])[1]);
      const r = Number((/r="([^"]+)"/u.exec(attrs) || [])[1]);
      if (cy >= 638) continue; // 底部图例小圆点在 legY=646
      circleCount += 1;
      assert.ok(cx - r >= 0 && cx + r <= 600, `m34 ${spanDays} 天圆点横向越界: cx=${cx}, r=${r}`);
      assert.ok(cy - r >= 200 && cy + r <= 636, `m34 ${spanDays} 天圆点纵向越界压表头或图例: cy=${cy}, r=${r}`);
    }
    assert.ok(circleCount >= 20, `m34 ${spanDays} 天周聚合圆点数异常偏少: ${circleCount}`);
    if (spanDays === 365) {
      assert.ok(m34Svg.includes('单月') && m34Svg.includes('双月') && m34Svg.includes('2025.12–2026.12'), 'm34 跨年 365 天应展示单月/双月两色图例与起止年月');
    }
  }

  // 3b. 近 30 天同比与纪录全部改用前 30 天 / 那 30 天，绝不写死前 7 天/上周/那 7 天
  const v30Wow = makeRichLongView('rolling_30d', 30, '2026-11-15');
  v30Wow.metrics.records = [];
  v30Wow.metrics.wow = { hours: { this: 2200, last: 1008.6, change: 1.181 }, created: { this: 9000, last: 5000, change: 0.8 }, inputs: { this: 400, last: 380, change: 0.05 } };
  const v30Rec = makeRichLongView('rolling_30d', 30, '2026-11-15');
  v30Rec.metrics.records = [{ key: 'hours', value: 2200, previous: 1031.1, previous_date: '2026-11-15' }];
  for (const [tag, v30Case] of [['30d-wow', v30Wow], ['30d-rec', v30Rec]]) {
    for (const mEntry of catalog.motifs) {
      const svg = renderV2Motif({ ...v30Case, draw: { ...v30Case.draw, motif: mEntry.id, variant: 0 } });
      assert.doesNotMatch(svg, /前\s*7\s*天|上周|上一周|那\s*7\s*天|最好\s*7\s*天/u, `${tag} ${mEntry.id} 在近 30 天仍写死 7 天/上周`);
    }
  }
  assert.ok(renderV2Motif({ ...v30Wow, draw: { ...v30Wow.draw, motif: 'm05', variant: 0 } }).includes('前 30 天'), 'm05 近 30 天同比应写前 30 天');
  assert.ok(renderV2Motif({ ...v30Rec, draw: { ...v30Rec.draw, motif: 'm20', variant: 0 } }).includes('那 30 天'), 'm20 近 30 天纪录应写那 30 天');

  // 4. 全量 96 条文案家族识别零漏判、7 条非工时零误判 + 服务端形状 {id, title, sub} 与 poster=null 去重
  const sampleRich = makeRichLongView('weekly_7d', 7, '2026-12-08');
  sampleRich.metrics.wow = { hours: { this: 420, last: 300, change: 0.4 }, created: { this: 1800, last: 1400, change: 0.28 }, inputs: { this: 180, last: 200, change: -0.1 } };
  const { words: sampleWords } = factsWordsV2(sampleRich);
  const fullWords = { ...sampleWords, best_day: '周六', best_hours: '185.4', nonstop_from: '08:00', wow_hours: '40%' };
  const nonHoursWatch = new Set(['p02', 'p05', 'p07', 'p08', 'p31', 'p32', 'p49']);
  for (const entry of bank.poster_templates) {
    const title = fillCopyV2(entry.title, fullWords);
    const sub = fillCopyV2(entry.sub, fullWords);
    const regFams = coveyReport.kit.inferFamilies(`${title} ${sub}`);
    const tsFams = inferCopyFamilies(`${title} ${sub}`);
    assert.deepEqual([...regFams].sort(), [...tsFams].sort(), `${entry.id} 前后端家族反推不一致`);
    if (entry.family) {
      assert.ok(regFams.has(entry.family), `${entry.id} 声明家族 ${entry.family} 未被正则反推命中：${title} / ${sub}`);
    }
    if (nonHoursWatch.has(entry.id)) {
      assert.equal(regFams.has('hours'), false, `${entry.id} 被误判为 hours：${title} / ${sub}`);
    }
    // 未注册 copy_bank 时（飞书出图路径）单靠正则也能识别服务端形状声明家族且不误判 p31
    const srvShape = { id: entry.id, title, sub };
    const bareReg = coveyReport.kit.posterFamilies(srvShape);
    if (entry.family) {
      assert.ok(bareReg.has(entry.family), `未注册表时服务端形状 ${entry.id} 未识别家族 ${entry.family}`);
    }
    if (nonHoursWatch.has(entry.id)) {
      assert.equal(bareReg.has('hours'), false, `服务端形状 ${entry.id} 被误判为 hours`);
    }
    const srvTs = posterTemplateFamilies(srvShape, bank);
    if (entry.family) {
      assert.ok(srvTs.has(entry.family), `前端服务端形状 ${entry.id} 未识别家族 ${entry.family}`);
    }
  }
  // 注册文案库后同样通过，并在用例末尾重置空表避免污染后续用例
  registerV2CopyBank(bank);
  try {
    const p31Entry = bank.poster_templates.find((e) => e.id === 'p31');
    const p31Reg = coveyReport.kit.posterFamilies({
      id: 'p31',
      title: fillCopyV2(p31Entry.title, fullWords),
      sub: fillCopyV2(p31Entry.sub, fullWords),
    });
    assert.ok(p31Reg.has('night') && !p31Reg.has('hours'), 'p31 注册文案库后应仅归 night 不误判 hours');
  } finally {
    registerV2CopyBank({ poster_templates: [] });
  }
  // 服务端形状碰撞：p05(night) 在 m19/m36、p13(parallel) 在 m15 上均被入口自动替换
  const srvCollision = {
    ...sampleRich,
    draw: { ...sampleRich.draw, motif: 'm36', variant: 0 },
    copy: { poster: { id: 'p05', title: '两句话之间隔了 6.9 小时', sub: '02:26 到 09:19 这段空档，AI 跑了 40 小时。' }, caption: null, quip: null },
  };
  assert.ok(!renderV2Motif(srvCollision).includes('两句话之间隔了 6.9 小时'), '服务端形状 p05 在 m36 上未去重');
  // poster=null 过渡态：主角看点撞主体家族时 renderMotif 也去重
  const nullPosterView = {
    ...sampleRich,
    draw: { ...sampleRich.draw, motif: 'm33', variant: 0 },
    story: 'book',
    copy: { poster: null, caption: null, quip: null },
  };
  assert.ok(!renderV2Motif(nullPosterView).includes('>一个话题追了 9 天<'), 'poster=null 时 m33 附注未避开 book 家族');
  // kit.facts done=0 时归 scale 不归 pass
  const zeroDoneView = { ...sampleRich, hidden: ['pass_rate'], metrics: { ...sampleRich.metrics, done: 0, pass_rate: null } };
  const fNoScale = coveyReport.kit.facts(zeroDoneView, ['scale']);
  assert.equal(fNoScale.some((r) => r.key === 'done'), false, 'done=0 显示新开任务时应归 scale 并被 excludeFamilies 排除');

  // 5. 长周期措辞一致、best_day 缺失不崩溃、工坊周期消失自动回落
  const v60 = makeRichLongView('rolling_90d', 60, '2026-10-17');
  for (const mid of ['m01', 'm02', 'm05', 'm07', 'm17', 'm21', 'm22', 'm28', 'm32']) {
    const svg = renderV2Motif({ ...v60, draw: { ...v60.draw, motif: mid, variant: 0 } });
    assert.ok(!svg.includes('每日工时') && !svg.includes('每日运行状态') && !svg.includes('每日立面剖面'), `${mid} 在 60 天分段图仍写“每日”`);
    assert.ok(!svg.includes('本周最忙一天') && !svg.includes('每周一页'), `${mid} 在 60 天仍写“本周/每周”`);
  }
  const m24NoBf = renderV2Motif({
    ...makeRichLongView('rolling_30d', 30, '2026-11-15'),
    hidden: ['battlefield'],
    metrics: { ...makeRichLongView('rolling_30d', 30, '2026-11-15').metrics, battlefield: null },
    draw: { ...v60.draw, motif: 'm24', variant: 0 },
  });
  assert.ok(m24NoBf.includes('精选 7 枚足迹章') && !m24NoBf.includes('本周最忙日'), 'm24 长周期无主战场退路措辞与印章数不符');
  const noBest = { ...v60, metrics: { ...v60.metrics, best_day: null } };
  assert.doesNotThrow(() => factsWordsV2(noBest), 'factsWordsV2 缺 best_day 不应崩溃');
  for (const mEntry of catalog.motifs) {
    assert.doesNotThrow(() => renderV2Motif({ ...noBest, draw: { ...noBest.draw, motif: mEntry.id, variant: 0 } }), `${mEntry.id} 缺 best_day 崩溃`);
  }
  const studioSrc = fs.readFileSync(path.join(WEB, 'client/src/cv/UsageReportStudio.tsx'), 'utf8');
  assert.ok(studioSrc.includes('const effectiveTab'), 'UsageReportStudio.tsx 缺少选中周期消失后的自动回落保护');

  // 6. 二批 8 款新图（m37–m44）180/365 天跨年防越界/禁词清零/匿名防泄露 + 旧图看点换核验证
  for (const spanDays of [180, 365]) {
    const vCross = makeRichLongView('all', spanDays, '2025-12-15');
    for (const mid of ['m37', 'm38', 'm39', 'm40', 'm41', 'm42', 'm43', 'm44']) {
      for (let v = 0; v < 2; v += 1) {
        const svg = renderV2Motif({ ...vCross, draw: { ...vCross.draw, motif: mid, variant: v } });
        assert.ok(svg.includes(`data-motif="${mid}"`), `${mid} v${v} 在 ${spanDays} 天跨年未渲染自身`);
        assert.ok(!/\bNaN\b|\bundefined\b/.test(svg), `${mid} v${v} 在 ${spanDays} 天跨年出现 NaN/undefined`);
        assert.doesNotMatch(svg, /睡|熬夜|通宵|醒来|稀有度|百分位|SSR|之王|封神|拉满|赋能/u, `${mid} 命中禁词或过头措辞`);
      }
    }
    // m42 咖啡集点卡在 180/365 天切按周集章，所有圆章完整落在集章托盘内
    const m42Svg = renderV2Motif({ ...vCross, draw: { ...vCross.draw, motif: 'm42', variant: 0 } });
    assert.ok(m42Svg.includes('按周集章'), `m42 在 ${spanDays} 天应切按周集章`);
    assert.ok(m42Svg.includes('2025.12.15–2026.'), `m42 在 ${spanDays} 天跨年应显示年份起止`);
    for (const gm of m42Svg.matchAll(/<g transform="translate\(([\d.]+),\s*([\d.]+)\) rotate\([^)]+\)">[\s\S]*?<circle cx="0" cy="0" r="([\d.]+)"/gu)) {
      const cx = Number(gm[1]);
      const cy = Number(gm[2]);
      const r = Number(gm[3]);
      assert.ok(cx - r >= 36 && cx + r <= 564, `m42 ${spanDays} 天圆章横向越界: cx=${cx}, r=${r}`);
      assert.ok(cy - r >= 200 && cy + r <= 630, `m42 ${spanDays} 天圆章纵向越界: cy=${cy}, r=${r}`);
    }
  }
  // m44 行情牌在 rolling_30d 下 wow.inputs.change=null 稳定渲染且写“前 30 天”，无 wow 时自动切 Token 规模报价
  const v30PartialWow = makeRichLongView('rolling_30d', 30, '2026-11-15');
  v30PartialWow.metrics.wow = {
    hours: { this: 3057.3, last: 1009.9, change: 2.0273 },
    created: { this: 13845, last: 4064, change: 2.4067 },
    inputs: { this: 4299, last: 2886, change: null },
  };
  const m44Wow30 = renderV2Motif({ ...v30PartialWow, draw: { ...v30PartialWow.draw, motif: 'm44', variant: 0 } });
  assert.ok(m44Wow30.includes('前 30 天') && !m44Wow30.includes('前 7 天'), 'm44 在近 30 天同比应写前 30 天');
  const vAllTok = makeRichLongView('all', 60, '2026-10-17');
  vAllTok.metrics.wow = null;
  vAllTok.hidden = ['wow'];
  const m44Tok = renderV2Motif({ ...vAllTok, draw: { ...vAllTok.draw, motif: 'm44', variant: 1 } });
  assert.ok(m44Tok.includes('本期读入 Token 总量') && m44Tok.includes('缓存命中率'), 'm44 无 wow 时应切换 Token 规模报价板');

  // 旧图换核回归：选定非工时看点（如 records / nonstop / agree / models）时，改造后的旧图主大字切换为当前看点而非写死工时
  const vRecore = makeRichLongView('rolling_30d', 30, '2026-11-15');
  const m01Nonstop = renderV2Motif({ ...vRecore, story: 'nonstop', draw: { ...vRecore.draw, motif: 'm01', variant: 0 } });
  assert.ok(m01Nonstop.includes('最长连续运转') && m01Nonstop.includes('36.5'), 'm01 选定 nonstop 看点时应以连续运转为主数');
  const m18Agree = renderV2Motif({ ...vRecore, story: 'agree', draw: { ...vRecore.draw, motif: 'm18', variant: 0 } });
  assert.ok(m18Agree.includes('选了它推荐的') && m18Agree.includes('85.4%'), 'm18 选定 agree 看点时应以推荐采纳率为主数');
  const m14Models = renderV2Motif({ ...vRecore, story: 'models', draw: { ...vRecore.draw, motif: 'm14', variant: 0 } });
  assert.ok(m14Models.includes('Gemini 4 Neon') && m14Models.includes('58'), 'm14 选定 models 看点时应以主力模型份额为主数');
  for (const recoreId of ['m04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm21', 'm25', 'm26', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32']) {
    const svg = renderV2Motif({ ...vRecore, story: 'pass_streak', draw: { ...vRecore.draw, motif: recoreId, variant: 0 } });
    assert.ok(svg.includes('连续一次跑通') && svg.includes('520'), `${recoreId} 选定 pass_streak 看点时未切换主大字与标题`);
  }

  // 7. 独立审查 9 条必改与重点建议回归锁定：
  // 7a) m41 附注无多余半角逗号、按累计工时口径、去掉自造偏高/偏低判词，且低基数 1 轮日报被拒
  const m41Svg = renderV2Motif({ ...vRecore, draw: { ...vRecore.draw, motif: 'm41', variant: 0 } });
  const m41Plain = m41Svg.replace(/<[^>]+>/gu, ' ');
  assert.doesNotMatch(m41Plain, /,[^0-9\s]/u, 'm41 附注不得经数组拼接多出半角逗号');
  assert.doesNotMatch(m41Plain, /偏高|偏低|偏快|按有效轮次实测统计/u, 'm41 不得保留自造偏高判词或错误轮次口径');
  assert.ok(m41Plain.includes('按累计工时占比'), 'm41 高思考档须写明按累计工时占比');
  const lowDailyCheckup = {
    ...makeRichLongView('daily', 1, '2026-12-14'),
    metrics: {
      ...makeRichLongView('daily', 1, '2026-12-14').metrics,
      done: 1,
      created: 1,
      agree: { picked: 1, counted: 1 },
      pass_streak: { best_in_period: 1, record: 1 },
    },
  };
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm41'), lowDailyCheckup), false, 'm41 须拦截 1 轮低基数日报');

  // 7b) m44 有环比时严格 3 行同比表 + 下方双附记牌，不把缓存/跑通塞进“前 N 天/涨跌”列，日报不写“长周期规模报价”
  assert.ok(!m44Wow30.includes('实测规模') && m44Wow30.includes('本期读入 Token') && m44Wow30.includes('本期做完轮次'), 'm44 有环比时须将 Token 与轮次放独立附记牌');
  const dailyNoWow = { ...makeRichLongView('daily', 1, '2026-12-14'), metrics: { ...makeRichLongView('daily', 1, '2026-12-14').metrics, wow: null } };
  const m44DailySvg = renderV2Motif({ ...dailyNoWow, draw: { ...dailyNoWow.draw, motif: 'm44', variant: 0 } });
  assert.ok(!m44DailySvg.includes('长周期规模报价') && m44DailySvg.includes('当日规模报价'), 'm44 日报不得误写长周期规模报价');

  // 7c) m39 near_records 按周期跨度标清“30 天最高工时 · 差一点”且尊重 hidden
  const m39Near = {
    ...vRecore,
    hidden: ['peak'],
    metrics: {
      ...vRecore.metrics,
      records: [],
      near_records: [{ key: 'hours', value: 277.7, record: 290.5, record_date: '2026-10-15' }],
      record_wall: [{ key: 'peak', value: 1, date: '2026-11-20' }],
    },
    draw: { ...vRecore.draw, motif: 'm39', variant: 0 },
  };
  const m39NearSvg = renderV2Motif(m39Near);
  assert.ok(m39NearSvg.includes('30 天最高工时 · 差一点') && !m39NearSvg.includes('单日最高工时 · 差一点'), 'm39 near_records 须按 periodSpanDays 标清天数');
  assert.ok(!m39NearSvg.includes('最高同时开动'), 'm39 须尊重 hidden 过滤低基数隐藏项');

  // 7d) m07/m11/m12/m21/m32 不印后端原句 hero.title 避免同数三印；m27 wow 不双印
  const vDel = {
    ...vRecore,
    story: 'delegation',
    metrics: { ...vRecore.metrics, delegation: { lead_share: 0.731, leads: 5, dispatches: 120 } },
    stories: [
      { key: 'delegation', role: 'main', family: 'leverage', text: { title: '73% 的工时花在负责人派的活上', sub: '5 个负责人派活 120 次' } },
      { key: 'pass_streak', role: 'main', family: 'pass', text: { title: '连着 520 轮一次跑通', sub: '一直没停住' } },
    ],
  };
  for (const mid of ['m07', 'm11', 'm12', 'm21', 'm32']) {
    const svg = renderV2Motif({ ...vDel, draw: { ...vDel.draw, motif: mid, variant: 0 } });
    assert.ok(!svg.includes('的工时花在负责人派的活上'), `${mid} 不得直接印后端 hero.title 造成主数重复`);
  }
  const m27WowSvg = renderV2Motif({ ...v30PartialWow, story: 'wow', draw: { ...v30PartialWow.draw, motif: 'm27', variant: 0 } });
  assert.equal((m27WowSvg.match(/\+202\.7%/gu) || []).length, 1, 'm27 选定 wow 看点时不得在底槽重印同一涨跌幅');

  // 7e) records 取 max(strength) 且 storySeries 同步 metricKey
  const vMultiRec = {
    ...vRecore,
    story: 'records',
    metrics: {
      ...vRecore.metrics,
      records: [
        { key: 'hours', value: 300, previous: 200, previous_date: '2026-10-15' },
        { key: 'created', value: 900, previous: 200, previous_date: '2026-10-15' },
      ],
    },
  };
  const bestHero = coveyReport.kit.storyHero(vMultiRec);
  assert.equal(bestHero.metricKey, 'created', 'storyHero records 须与后端一致取 strength 最大项');
  assert.equal(coveyReport.kit.storySeries(vMultiRec, bestHero, 7).metric, 'created', 'storySeries 须跟随实际展示的 metricKey');
  const vHoursRec = { ...vMultiRec, metrics: { ...vMultiRec.metrics, records: [vMultiRec.metrics.records[0]] } };
  assert.equal(coveyReport.kit.storySeries(vHoursRec, coveyReport.kit.storyHero(vHoursRec), 7).metric, 'hours', '工时纪录主图序列须保持工时');

  // 7f) 网页首屏与飞书同源：22 套换核旧图（含 m18）不把后端 view.story 改回 hours；换一张跨张避开上一张主家族
  for (const mid of ['m01', 'm06', 'm07', 'm14', 'm18', 'm21', 'm27', 'm32']) {
    const baseCard = { ...vDel, draw: { ...vDel.draw, motif: mid, variant: 0 } };
    const init = resolveInitialV2Card(baseCard, catalog, bank);
    assert.equal(init.story, 'delegation', `网页首屏对动态换核旧图 ${mid} 不得覆盖后端 view.story`);
  }
  const vMultiFam = {
    ...vRecore,
    story: 'fiercest',
    metrics: {
      ...vRecore.metrics,
      fiercest: { commands: 466, subagents: 3, tokens: 12_000_000 },
      hands: { commands: 13_813, files: 44, edits: 120, failed: 5, subagents: 10, untracked: 0 },
    },
    stories: [
      { key: 'fiercest', role: 'main', family: 'hands', text: { title: '一轮跑了 466 条命令', sub: '' } },
      { key: 'hands', role: 'main', family: 'hands', text: { title: '跑了 13,813 条命令', sub: '' } },
      { key: 'pass_streak', role: 'main', family: 'pass', text: { title: '连着 520 轮一次跑通', sub: '' } },
    ],
  };
  const rNext = rerollCardLocally(vMultiFam, { ...vMultiFam.draw, motif: 'm07' }, null, [], catalog, bank, 'fiercest');
  assert.equal(rNext.story, 'pass_streak', '换一张须优先错开同家族 hands 看点（fiercest → hands），切到不同家族');
  const rThird = rerollCardLocally(vMultiFam, rNext.draw, rNext.poster?.id ?? null, rNext.recent, catalog, bank, rNext.story);
  assert.equal(rThird.story, 'hands', '被后推的同家族看点 hands 须在后续换图中补上，不得永久跳过');

  // 7f-2) 模拟日报/今日实时 5 与 7 个主角看点（含连续同家族 fiercest + hands），连续换 60 次须 100% 全可达且相邻同家族为 0
  for (const storySpecs of [
    [
      { key: 'records', role: 'main', family: 'record', text: { title: '破纪录', sub: '' } },
      { key: 'sleep', role: 'main', family: 'night', text: { title: '睡后推进', sub: '' } },
      { key: 'nonstop', role: 'main', family: 'continuous', text: { title: '连续运转', sub: '' } },
      { key: 'fiercest', role: 'main', family: 'hands', text: { title: '一轮 466 命令', sub: '' } },
      { key: 'hands', role: 'main', family: 'hands', text: { title: '共 13,813 命令', sub: '' } },
    ],
    [
      { key: 'records', role: 'main', family: 'record', text: { title: '破纪录', sub: '' } },
      { key: 'sleep', role: 'main', family: 'night', text: { title: '睡后推进', sub: '' } },
      { key: 'nonstop', role: 'main', family: 'continuous', text: { title: '连续运转', sub: '' } },
      { key: 'leverage', role: 'main', family: 'leverage', text: { title: '每句换推进', sub: '' } },
      { key: 'fiercest', role: 'main', family: 'hands', text: { title: '一轮 466 命令', sub: '' } },
      { key: 'hands', role: 'main', family: 'hands', text: { title: '共 13,813 命令', sub: '' } },
      { key: 'peak', role: 'main', family: 'parallel', text: { title: '同时开动', sub: '' } },
    ],
  ]) {
    const vReach = { ...vMultiFam, story: storySpecs[0].key, stories: storySpecs };
    let draw = { ...vReach.draw, motif: 'm07' };
    let story = vReach.story;
    let poster = null;
    let recent = [];
    const seen = new Map();
    let sameFam = 0;
    const famOf = (k) => storySpecs.find((s) => s.key === k)?.family ?? k;
    for (let i = 0; i < 60; i += 1) {
      const r = rerollCardLocally(vReach, draw, poster, recent, catalog, bank, story);
      if (story && r.story && famOf(story) === famOf(r.story) && famOf(story) !== 'hours') sameFam += 1;
      draw = r.draw;
      story = r.story;
      poster = r.poster?.id ?? null;
      recent = r.recent;
      seen.set(story, (seen.get(story) || 0) + 1);
    }
    for (const spec of storySpecs) {
      assert.ok((seen.get(spec.key) || 0) >= 8, `主角看点 ${spec.key} 连换 60 次须均衡可达，实际 ${seen.get(spec.key) || 0}`);
    }
    assert.equal(sameFam, 0, `${storySpecs.length} 个主角看点连换 60 次不应出现相邻同家族碰撞`);
  }

  // 7f-3) 文案与排版小修回归：m41/m43 覆盖率括号无尾空格、m41 无夸张/矛盾附注、m21 5,000 轮中线不截断、m44 右卡不重印起始日
  const vCovPolish = {
    ...makeRichLongView('rolling_30d', 30, '2026-11-16'),
    coverage: {
      tokens: { level: 'aux', since: '2026-12-14' },
      agree: { level: 'aux', since: '2026-12-14' },
      deep_think_share: { level: 'aux', since: '2026-12-14' },
    },
    metrics: {
      ...makeRichLongView('rolling_30d', 30, '2026-11-16').metrics,
      deep_think_share: 0.9,
      agree: null,
      pass_streak: null,
      sleep: { ai_hours: 12, away_hours: 7, from: '00:20', to: '07:20' },
      tokens: { input: 20_000_000_000, output: 100_000_000, cache_ratio: 0.965, untracked: 18 },
      wow: null,
    },
  };
  const m43CovSvg = renderV2Motif({ ...vCovPolish, draw: { ...vCovPolish.draw, motif: 'm43', variant: 0 } });
  assert.ok(m43CovSvg.includes('自 12.14）') && !m43CovSvg.includes('自 12.14 ）'), 'm43 覆盖率括号内不得有尾空格');
  const m41CovSvg = renderV2Motif({
    ...vCovPolish,
    metrics: {
      ...vCovPolish.metrics,
      agree: { picked: 4, counted: 10 },
      pass_streak: { current: 5, best_in_period: 12, record: 12, record_at: '12-14 10:00' },
      sleep: null,
      night_hours: 20,
      reply: { count: 12, median_s: 40, within5_share: 0.8 },
    },
    draw: { ...vCovPolish.draw, motif: 'm41', variant: 0 },
  });
  assert.ok(m41CovSvg.includes('自 12.14<') && !m41CovSvg.includes('自 12.14 <'), 'm41 对照列覆盖率不得留尾空格');
  assert.ok(m41CovSvg.includes('留足了思考空间') && !m41CovSvg.includes('一律深算') && !m41CovSvg.includes('完整口径') && !m41CovSvg.includes('没停住'), 'm41 须清夸张与矛盾附注');
  const m44NoDupSinceSvg = renderV2Motif({ ...vCovPolish, draw: { ...vCovPolish.draw, motif: 'm44', variant: 0 } });
  assert.ok(m44NoDupSinceSvg.includes('本期读入 Token（自 12.14 起）'), 'm44 左牌保留覆盖率起始日');
  assert.ok(m44NoDupSinceSvg.includes('>另有 18 轮未计入<'), 'm44 右牌不得重复拼接起始日导致截断');
  const vM21Big = {
    ...vMultiRec,
    story: 'records',
    series: { ...vMultiRec.series, days: vMultiRec.series.days.map((d, i) => ({ ...d, created: i === 0 ? 4800 : 0 })) },
    metrics: { ...vMultiRec.metrics, records: [vMultiRec.metrics.records[1]] },
  };
  const m21BigSvg = renderV2Motif({ ...vM21Big, draw: { ...vM21Big.draw, motif: 'm21', variant: 0 } });
  assert.ok(m21BigSvg.includes('中线 2,500') && !m21BigSvg.includes('中线 2,5…'), 'm21 5,000 轮量程中线标签不得截断');

  // 7g) m14 比例槽仅用于占比型看点；全部周期 streak 不把 first_date 错当连跑起点；spaced 不给顿号句号加空格
  const m14TokSvg = renderV2Motif({ ...vRecore, story: 'tokens', draw: { ...vRecore.draw, motif: 'm14', variant: 0 } });
  assert.ok(m14TokSvg.includes('本期读入 Token') && m14TokSvg.includes('亿 Token'), 'm14 Token 看点大字须展示读入总量而非缓存率');
  const vBrokenStreak = {
    ...makeRichLongView('all', 365, '2025-12-15'),
    first_date: '2025-12-15',
    story: 'streak',
    metrics: { ...makeRichLongView('all', 365, '2025-12-15').metrics, days: 365, active_days: 300, streak: 45 },
  };
  const m14StreakSvg = renderV2Motif({ ...vBrokenStreak, draw: { ...vBrokenStreak.draw, motif: 'm14', variant: 0 } });
  assert.ok(m14StreakSvg.includes('连续运转未断') && m14StreakSvg.includes('>45<') && !m14StreakSvg.includes('自 2025.12.15 起'), 'streak 全部周期不得错用 first_date 且 m14 须展示真实连跑天数');
  assert.equal(coveyReport.kit.spaced('Opus、GPT-6 Astra 62.2%。'), 'Opus、GPT-6 Astra 62.2%。', 'spaced 不得在中文顿号与句号前后插入空格');

  // 7h) 跨张避重区分主/次家族：全部档真实看点循环下 m40 可达、90 天档 model_shifts 槽 m23 可达、
  //     30 天 rhythm->records 换核旧图不被兜底 hours 误杀，且 m29 30 天纪录副注无省略号截断
  const allStoriesCycle = [
    { key: 'career', role: 'main', family: 'career', text: { title: '第 60 天，18,098 轮', sub: '' } },
    { key: 'nonstop', role: 'main', family: 'continuous', text: { title: '最长连转 47.5 小时', sub: '' } },
    { key: 'record_wall', role: 'main', family: 'record', text: { title: '单日最高 185.4 小时', sub: '' } },
    { key: 'model_shifts', role: 'main', family: 'model', text: { title: 'Opus 连续领跑', sub: '' } },
    { key: 'milestone', role: 'main', family: 'milestone', text: { title: '跨过第 10,000 轮', sub: '' } },
    { key: 'pass_streak', role: 'main', family: 'pass', text: { title: '连着 720 轮一次跑通', sub: '' } },
    { key: 'streak', role: 'main', family: 'continuous', text: { title: '连续 60 天有活', sub: '' } },
    { key: 'models', role: 'main', family: 'model', text: { title: '主力模型 Opus', sub: '' } },
  ];
  const vAllReach = {
    ...makeRichLongView('all', 60, '2026-10-17'),
    story: 'career',
    stories: allStoriesCycle,
  };
  let allDraw = { ...vAllReach.draw, motif: 'm11', series: 'objects', nonce: 0 };
  let allStory = 'career';
  let allPoster = null;
  let allRecent = [];
  let m40Hits = 0;
  let m40OwnSlotHits = 0;
  let allAdjSameFam = 0;
  const allFamOf = (k) => allStoriesCycle.find((s) => s.key === k)?.family ?? null;
  for (let i = 0; i < 120; i += 1) {
    const r = rerollCardLocally(vAllReach, allDraw, allPoster, allRecent, catalog, bank, allStory);
    if (allStory && r.story && allFamOf(allStory) === allFamOf(r.story) && allFamOf(allStory) !== 'hours') {
      allAdjSameFam += 1;
    }
    if (r.draw.motif === 'm40') {
      m40Hits += 1;
      if (r.story === 'career' || r.story === 'milestone') m40OwnSlotHits += 1;
      // 同图标题去重仍使用全量 hero_families（career + model），不得因跨张放开次家族而退化
      if (r.poster) {
        const pf = posterTemplateFamilies(r.poster, bank);
        assert.equal(pf.has('career'), false, `m40 图上标题(${r.poster.id}) 不得与 career 冲突`);
        assert.equal(pf.has('model'), false, `m40 图上标题(${r.poster.id}) 不得与 model 冲突`);
      }
    }
    allDraw = r.draw;
    allStory = r.story;
    allPoster = r.poster?.id ?? null;
    allRecent = r.recent;
  }
  assert.ok(m40Hits >= 1 && m40OwnSlotHits >= 1, `全部档真实循环（career 紧跟 models、milestone 紧跟 model_shifts）连换 120 次须在匹配槽位抽中 m40，实际总计 ${m40Hits} / 自有槽 ${m40OwnSlotHits}`);
  assert.equal(allAdjSameFam, 0, '全部档连换 120 次相邻看点不得撞同一非工时主家族');

  const stories90 = [
    { key: 'model_shifts', role: 'main', family: 'model', text: { title: '换班领跑', sub: '' } },
    { key: 'milestone', role: 'main', family: 'milestone', text: { title: '跨过关口', sub: '' } },
    { key: 'book', role: 'main', family: 'book', text: { title: '单话题连载', sub: '' } },
    { key: 'streak', role: 'main', family: 'continuous', text: { title: '连续运转', sub: '' } },
    { key: 'tokens', role: 'main', family: 'scale', text: { title: 'Token 规模', sub: '' } },
  ];
  const v90Reach = {
    ...makeRichLongView('rolling_90d', 60, '2026-10-17'),
    story: 'tokens',
    stories: stories90,
  };
  let m23ModelShiftHits = 0;
  let m23TokenHits = 0;
  let d90 = { ...v90Reach.draw, motif: 'm44', series: 'data', nonce: 0 };
  let s90 = 'tokens';
  let p90 = null;
  let rec90 = [];
  for (let i = 0; i < 120; i += 1) {
    const r = rerollCardLocally(v90Reach, d90, p90, rec90, catalog, bank, s90);
    if (r.draw.motif === 'm23') {
      if (r.story === 'model_shifts') m23ModelShiftHits += 1;
      if (r.story === 'tokens') m23TokenHits += 1;
    }
    d90 = r.draw;
    s90 = r.story;
    p90 = r.poster?.id ?? null;
    rec90 = r.recent;
  }
  assert.ok(m23ModelShiftHits >= 1, `90 天档 tokens -> model_shifts 槽位不得因次家族 scale 挡死 m23，实际命中 ${m23ModelShiftHits}`);
  assert.ok(m23TokenHits >= 1, `90 天档 tokens 槽位 m23 应正常可达，实际命中 ${m23TokenHits}`);

  // 30 天档 rhythm(hours) -> records(record)：换核旧图不应被上一张纯工时 hours 兜底误杀
  const v30RhythmToRec = {
    ...makeRichLongView('rolling_30d', 30, '2026-11-16'),
    story: 'rhythm',
    stories: [
      { key: 'records', role: 'main', family: 'record', text: { title: '刷新纪录', sub: '' } },
      { key: 'rhythm', role: 'main', family: 'hours', text: { title: '最忙一天', sub: '' } },
    ],
  };
  const recoreOnRecords = new Set(['m01', 'm04', 'm09', 'm12', 'm21', 'm29']);
  let recorePicked = 0;
  for (let n = 0; n < 30; n += 1) {
    const r = rerollCardLocally(
      v30RhythmToRec,
      { ...v30RhythmToRec.draw, motif: 'm05', series: 'print', nonce: n },
      null,
      [],
      catalog,
      bank,
      'rhythm',
    );
    assert.equal(r.story, 'records');
    if (recoreOnRecords.has(r.draw.motif)) recorePicked += 1;
  }
  assert.ok(recorePicked >= 1, '30 天档 rhythm -> records 换核旧图不应因兜底 hours 被全部挡出候选池');

  // m29 30 天刷新新开轮次纪录副注无省略号截断，且纯工时模式保持主干 62px 主大数原布局
  const vM29Rec30 = {
    ...makeRichLongView('rolling_30d', 30, '2026-11-16'),
    story: 'records',
    metrics: {
      ...makeRichLongView('rolling_30d', 30, '2026-11-16').metrics,
      created: 13946,
      done: 13800,
      hours: 3067.8,
      records: [{ key: 'created', value: 13946, previous: 4147, previous_date: '2026-11-15' }],
    },
  };
  for (const variant of [0, 1]) {
    const m29Svg = renderV2Motif({ ...vM29Rec30, draw: { ...vM29Rec30.draw, motif: 'm29', variant } });
    assert.ok(m29Svg.includes('13,946') && m29Svg.includes('原纪录 4,147 轮（10.17–11.15 那 30 天）'), `m29 v${variant} 30 天纪录副注应完整呈现`);
    assert.ok(m29Svg.includes('y="226"') && m29Svg.includes('y="242"'), `m29 v${variant} 看点换核态副注与表格应整体下移 2px`);
    assert.ok(!m29Svg.includes('…'), `m29 v${variant} 30 天纪录副注不应出现省略号截断`);
  }
  const m29PureHoursSvg = renderV2Motif({ ...vM29Rec30, story: null, draw: { ...vM29Rec30.draw, motif: 'm29', variant: 1 } });
  assert.ok(
    m29PureHoursSvg.includes('近 30 天实测累计工时')
      && m29PureHoursSvg.includes('y="214"')
      && m29PureHoursSvg.includes('y="184"')
      && m29PureHoursSvg.includes('y="236"')
      && m29PureHoursSvg.includes('完成 13,800 轮'),
    'm29 纯工时态须保持主干原有两栏布局与表格起点',
  );
  assert.ok(!m29PureHoursSvg.includes('…'), 'm29 纯工时态不应出现省略号截断');
});

test('自选看点小签（Story Chips）、周期切换重置、隐藏姓名联动与 m44/m29/m10 细节回归', () => {
  const v2Web = path.join(ASSET_WEB, 'v2');
  const catalog = JSON.parse(fs.readFileSync(path.join(v2Web, 'motifs.json'), 'utf8'));
  const bank = JSON.parse(fs.readFileSync(path.join(v2Web, 'copy_bank.json'), 'utf8'));
  const m44Meta = catalog.motifs.find((m) => m.id === 'm44');
  assert.ok(m44Meta, 'motifs.json 须存在 m44');

  // 1. 全量 24 个看点键与个人称号均映射为日常中文短签，未知键回退中文且永不暴露英文内部 key
  const knownKeys = [
    'records', 'near_records', 'record_wall', 'career', 'sleep', 'nonstop',
    'model_shifts', 'milestone', 'leverage', 'wow', 'book', 'pass_streak',
    'delegation', 'fiercest', 'battlefield', 'streak', 'agree', 'tokens',
    'hands', 'peak', 'rhythm', 'models', 'reply', 'hours', TITLES_STORY_KEY,
  ];
  for (const key of knownKeys) {
    const label = storyChipLabel(key);
    assert.ok(label.length >= 2 && label.length <= 10, `看点短签 ${key} -> ${label} 长度异常`);
    assert.doesNotMatch(label, /^[a-z0-9_]+$/iu, `看点短签 ${key} 不得暴露英文内部 key`);
  }
  assert.equal(storyChipLabel('records'), '刷新纪录');
  assert.equal(storyChipLabel('wow'), '环比变化');
  assert.equal(storyChipLabel('model_shifts'), '模型换班');
  assert.equal(storyChipLabel('sleep'), '睡后干活');
  assert.equal(storyChipLabel('leverage'), '人机杠杆');
  assert.equal(storyChipLabel('battlefield'), '主战场');
  assert.equal(storyChipLabel('streak'), '连续打卡');
  assert.equal(storyChipLabel('milestone'), '累计里程碑');
  assert.equal(storyChipLabel('tokens'), 'Token 规模');
  assert.equal(storyChipLabel('pass_streak'), '连续跑通');
  assert.equal(storyChipLabel(TITLES_STORY_KEY), '个人称号');
  assert.equal(storyChipLabel('future_unregistered_key'), '本期看点');

  // 2. 构造 30 天富数据视图（含真实人名、仓库名、主战场、多看点与个人称号）
  const days30 = Array.from({ length: 30 }, (_, i) => {
    const dt = new Date(Date.UTC(2026, 10, 16 + i));
    const iso = dt.toISOString().slice(0, 10);
    return {
      date: iso,
      weekday: ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][dt.getUTCDay()],
      hours: 80 + (i % 7) * 14,
      done: 400 + (i % 5) * 40,
      created: 410 + (i % 5) * 42,
      night: 20 + (i % 4) * 5,
      peak: 10 + (i % 8),
      weekend: dt.getUTCDay() === 0 || dt.getUTCDay() === 6,
      inputs: 30 + (i % 6) * 5,
    };
  });
  const modelDays = days30.map((d, i) => ({
    date: d.date,
    rounds: { Opus: i < 15 ? 240 : 120, 'Gemini 4 Neon': i < 15 ? 110 : 270 },
    other: 12,
    lead: i < 15 ? 'Opus' : 'Gemini 4 Neon',
  }));
  const rich30 = {
    v: 2,
    period: 'rolling_30d',
    mode: 'complete',
    fallback: '',
    date_key: '2026-12-15',
    since: '2026-11-16',
    until: '2026-12-15',
    partial: false,
    cutoff: '24:00',
    label: '近 30 天 · 11.16–12.15',
    footnote: '',
    generated_at: 1797300000,
    span_days: 30,
    actual_days: 30,
    first_date: '2026-10-17',
    owner: {
      name: '张实名',
      seed: 'SEED_STORY_CHIPS_30D',
      hidden: false,
      seal: { shape: 'square', grid: ['10101', '01110', '11011', '01110', '10101'] },
    },
    hidden: [],
    no_interrupt: false,
    coverage: {
      tokens: { share: 0.96, since: null, level: 'full' },
      hands: { share: 0.95, since: null, level: 'full' },
      leverage: { share: 0.95, since: null, level: 'full' },
      sleep: { share: 0.9, since: null, level: 'full' },
      delegation: { share: 0.92, since: null, level: 'full' },
      agree: { share: 0.9, since: null, level: 'full' },
      reply: { share: 0.9, since: null, level: 'full' },
      battlefield: { share: 0.9, since: null, level: 'full' },
      models_by_hours: { share: 0.96, since: null, level: 'full' },
      deep_think_share: { share: 0.95, since: null, level: 'full' },
    },
    stories: [
      { key: 'records', family: 'record', shape: 'record', role: 'main', score: 96, since: null, values: {}, text: { title: '这 30 天开了 13,946 轮，新纪录', sub: '之前最多的 30 天是 4,147 轮' }, anon: { title: '这 30 天开了 13,946 轮，新纪录', sub: '之前最多的 30 天是 4,147 轮' } },
      { key: 'wow', family: 'change', shape: 'pair', role: 'main', score: 78, since: null, values: {}, text: { title: '比上一个 30 天多跑了 203%', sub: '上一个 30 天是 1,014.4 小时' }, anon: { title: '比上一个 30 天多跑了 203%', sub: '上一个 30 天是 1,014.4 小时' } },
      { key: 'model_shifts', family: 'model', shape: 'pair', role: 'main', score: 75, since: null, values: {}, text: { title: 'Opus 和 Gemini 4 Neon 换了两回第一', sub: '' }, anon: { title: 'Opus 和 Gemini 4 Neon 换了两回第一', sub: '' } },
      { key: 'leverage', family: 'leverage', shape: 'big', role: 'main', score: 69, since: null, values: {}, text: { title: '这 30 天说了 1,120 句话', sub: '平均一句换来 165 分钟的活' }, anon: { title: '这 30 天说了 1,120 句话', sub: '平均一句换来 165 分钟的活' } },
      { key: 'battlefield', family: 'field', shape: 'rank', role: 'main', score: 54, since: null, values: { by: 'repo', rows: [{ name: 'secret-core-repo', code: '仓库 A', share: 0.64 }, { name: 'secret-sub-repo', code: '仓库 B', share: 0.21 }] }, text: { title: '碰了 9 个仓库，64% 的工时在 secret-core-repo', sub: '排第二的 secret-sub-repo 占 21%' }, anon: { title: '碰了 9 个仓库，64% 的工时在 仓库 A', sub: '排第二的 仓库 B 占 21%' } },
      { key: 'milestone', family: 'milestone', shape: 'big', role: 'main', score: 68, since: null, values: {}, text: { title: '12.12，跨过第 10,000 轮', sub: '' }, anon: { title: '12.12，跨过第 10,000 轮', sub: '' } },
      { key: 'tokens', family: 'scale', shape: 'big', role: 'main', score: 42, since: null, values: {}, text: { title: '这 30 天喂进去 69.8 亿 token', sub: '97% 是从缓存里直接拿的' }, anon: { title: '这 30 天喂进去 69.8 亿 token', sub: '97% 是从缓存里直接拿的' } },
      { key: 'pass_streak', family: 'pass', shape: 'big', role: 'main', score: 55, since: null, values: {}, text: { title: '连着 663 轮一次跑通', sub: '' }, anon: { title: '连着 663 轮一次跑通', sub: '' } },
      { key: 'streak', family: 'continuous', shape: 'grid', role: 'main', score: 45, since: null, values: {}, text: { title: '30 天，天天有活', sub: '' }, anon: { title: '30 天，天天有活', sub: '' } },
      { key: 'sleep', family: 'night', shape: 'span', role: 'aux', score: 80, since: null, values: {}, text: { title: '02:14 说完最后一句，07:39 才再开口', sub: '' }, anon: { title: '02:14 说完最后一句，07:39 才再开口', sub: '' } },
      { key: 'hours', family: 'hours', shape: 'big', role: 'main', score: 0, since: null, values: {}, text: { title: '这 30 天 AI 跑了 3,072.3 小时', sub: '' }, anon: { title: '这 30 天 AI 跑了 3,072.3 小时', sub: '' } },
    ],
    story: 'records',
    titles: [
      { key: 'stay', name: '钉子户', family: 'field', ratio: 1.07, text: '64% 的工时都在 secret-core-repo', anon: '64% 的工时都在 仓库 A' },
      { key: 'few_words', name: '话少活多', family: 'leverage', ratio: 5.5, text: '一句话换来 165 分钟的活', anon: '一句话换来 165 分钟的活' },
    ],
    metrics: {
      days: 30,
      active_days: 30,
      hours: 3072.3,
      workdays: 384.0,
      created: 13946,
      done: 13800,
      stopped: 146,
      settled: 13946,
      pass_rate: 0.9895,
      peak: 20,
      peak_at: '12-12 00:02',
      night_hours: 720.4,
      night_days: 30,
      weekend_hours: 820.0,
      questions: 190,
      ask_every: 73.4,
      streak: 60,
      best_day: { date: '2026-12-12', weekday: '周六', hours: 185.4 },
      hot_hour: 2,
      tools: [{ name: 'Antigravity', share: 0.62 }, { name: 'Claude Code', share: 0.36 }],
      top_tool: { name: 'Antigravity', share: 0.62 },
      parallel_avg: 6.4,
      topics_active: 980,
      owner_inputs: 1120,
      minutes_per_input: 164.6,
      nonstop: { hours: 47.5, from: '12-11 10:50', to: '12-13 10:18', ongoing: false },
      sleep: { date: '2026-12-12', from: '02:14', to: '07:39', away_hours: 5.4, ai_hours: 36.1, done: 134, topics: 38 },
      pass_streak: { current: 320, best_in_period: 663, record: 940, record_at: '12-08 17:25' },
      delegation: { lead_share: 0.73, leads: 9, dispatches: 865, topics: 675 },
      wow: {
        hours: { this: 3072.3, last: 1014.4, change: 2.0287 },
        created: { this: 13946, last: 4147, change: 2.3629 },
        inputs: { this: 1120, last: 1480, change: -0.2432 },
      },
      deep_think_share: 0.98,
      models_by_hours: [{ name: 'Gemini 4 Neon', share: 0.61 }, { name: 'Opus', share: 0.37 }],
      tokens: { input: 6982783138, cache_ratio: 0.9722, output: 35080720, untracked: 0 },
      reply: { count: 42, median_s: 140, p25_s: 90, p75_s: 300, within5_share: 0.76, fastest_s: 12, slowest_s: 2400 },
      agree: { picked: 34, counted: 42 },
      hands: { commands: 18420, failed: 320, edits: 5200, files: 1280, subagents: 610, untracked: 0 },
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'secret-core-repo', code: '仓库 A', share: 0.64 },
          { name: 'secret-sub-repo', code: '仓库 B', share: 0.21 },
        ],
        unassigned: 0.05,
        count: 9,
        hardest: { days: 8, rounds: 210, hours: 32.5 },
      },
      records: [{ key: 'created', value: 13946, previous: 4147, previous_date: '2026-11-15' }],
      near_records: [],
      book: { rounds: 210, days: 8, hours: 32.5, since: '2026-12-01', until: '2026-12-08' },
      model_shifts: {
        lead_days: { Opus: 15, 'Gemini 4 Neon': 15 },
        swaps: [{ date: '2026-12-01', from: 'Opus', to: 'Gemini 4 Neon' }],
        alternation: {
          since: '2026-11-20',
          until: '2026-12-10',
          swaps: [
            { date: '2026-11-28', from: 'Opus', to: 'Gemini 4 Neon' },
            { date: '2026-12-05', from: 'Gemini 4 Neon', to: 'Opus' },
          ],
        },
        current: { name: 'Gemini 4 Neon', since: '2026-12-01', days: 15 },
        first_seen: [],
        week_shift: null,
      },
      milestones: [{ key: 'created', value: 10000, date: '2026-12-12' }],
      next_milestones: [{ key: 'created', value: 20000, left: 6054 }],
      first_day: { date: '2026-10-17', created: 42, hours: 9.5, models: ['Opus'] },
      record_wall: [{ key: 'hours', value: 185.4, date: '2026-12-12' }],
    },
    series: {
      hourly: Array.from({ length: 24 }, () => 8),
      days: days30,
      matrix: Array.from({ length: 7 }, () => Array.from({ length: 24 }, () => 8)),
      models: { names: ['Opus', 'Gemini 4 Neon'], days: modelDays, weeks: [] },
    },
    draw: { seed: 1, nonce: 0, motif: 'm39', name: '纪录奖牌墙', series: 'objects', series_name: '实体票据与日常器物', variant: 0 },
    copy: { poster: { id: 'p01', title: '连着 663 轮一次跑通', sub: '' }, caption: null, quip: null },
  };

  // 3. storyChipsOf 顺序、排除兜底 hours、附带个人称号、无称号时不列个人称号
  const chips = storyChipsOf(rich30, catalog, 'records');
  assert.deepEqual(
    chips.map((c) => c.key),
    ['records', 'wow', 'model_shifts', 'leverage', 'battlefield', 'milestone', 'tokens', 'pass_streak', 'streak', 'titles'],
  );
  assert.ok(!chips.some((c) => c.key === 'hours'), '存在其他主角看点时小签不列兜底 hours');
  const chipsNoTitles = storyChipsOf({ ...rich30, titles: [] }, catalog, 'records');
  assert.ok(!chipsNoTitles.some((c) => c.key === TITLES_STORY_KEY), '无实测称号时不显示个人称号小签');

  // 4. 点击每个看点小签：挑适配在役母题（拦截 m20/m22）、标题与主体家族零碰撞、非 titles 看点不落进 m43
  let curDraw = rich30.draw;
  let curPosterId = rich30.copy.poster.id;
  let recent = [];
  const stack = [{ draw: curDraw, posterId: curPosterId, story: 'records' }];
  for (const chip of chips) {
    const picked = pickCardForStory(rich30, chip.key, curDraw, curPosterId, recent, catalog, bank);
    assert.equal(picked.story, chip.key, `点击 ${chip.label} 后 story 必须切到 ${chip.key}`);
    assert.notEqual(picked.draw.motif, 'm20', '点击小签不得抽到已退役 m20');
    assert.notEqual(picked.draw.motif, 'm22', '点击小签不得抽到已退役 m22');
    const chosenEntry = catalog.motifs.find((m) => m.id === picked.draw.motif);
    assert.ok(chosenEntry && isMotifEligible(chosenEntry, rich30), `点击 ${chip.label} 须选在役合格母题，实际 ${picked.draw.motif}`);
    if (chip.key === TITLES_STORY_KEY) {
      assert.equal(picked.draw.motif, 'm43', '点击「个人称号」应直达 m43 球员卡');
    } else {
      assert.notEqual(picked.draw.motif, 'm43', `点击非称号看点 ${chip.key} 不应误落进仅画称号的 m43`);
      assert.ok(chosenEntry.stories?.includes(chip.key), `点击 ${chip.key} 应选匹配该看点的母题，实际 ${picked.draw.motif}`);
    }
    const heroSet = new Set(effectiveHeroFamilies(chosenEntry, rich30, chip.key));
    if (picked.poster && heroSet.size > 0) {
      const pf = posterTemplateFamilies(picked.poster, bank);
      const overlap = [...pf].filter((f) => heroSet.has(f));
      assert.deepEqual(overlap, [], `点击 ${chip.key} 后标题(${picked.poster.id})不得与主体家族 ${[...heroSet]} 冲突`);
    }
    const svg = renderV2Motif(buildEffectiveV2View(rich30, { draw: picked.draw, poster: picked.poster, story: picked.story }));
    assert.ok(svg.startsWith('<svg') && !/\bNaN\b|\bundefined\b/.test(svg), `点击 ${chip.key} 渲染 SVG 异常`);
    stack.push({ draw: picked.draw, posterId: picked.poster?.id ?? null, story: picked.story });
    curDraw = picked.draw;
    curPosterId = picked.poster?.id ?? null;
    recent = picked.recent;
  }

  // 重复点击「个人称号」小签时翻转 m43 配色变体，不出现死点
  const titleAgain = pickCardForStory(rich30, TITLES_STORY_KEY, curDraw, curPosterId, recent, catalog, bank);
  assert.equal(titleAgain.draw.motif, 'm43');
  assert.notEqual(titleAgain.draw.variant, curDraw.variant, '再次点击「个人称号」应切到另一套配色变体');

  // 4b. 专卡不合格且存在个人称号（m43 合格）时，点击该非称号看点或「换一张」轮到该看点，均不落进只画称号的 m43，直接回落换核旧图
  const recoreIds = new Set([
    'm01', 'm04', 'm05', 'm06', 'm07', 'm08', 'm09', 'm10', 'm11', 'm12', 'm13', 'm14',
    'm18', 'm21', 'm25', 'm26', 'm27', 'm28', 'm29', 'm30', 'm31', 'm32',
  ]);
  const noBookAceView = {
    ...rich30,
    metrics: {
      ...rich30.metrics,
      owner_inputs: 0,
      minutes_per_input: null,
      book: { days: 1, rounds: 12, hours: 3.2, since: '2026-12-15', until: '2026-12-15' },
      first_day: null,
    },
    stories: [
      { key: 'book', family: 'book', shape: 'big', role: 'main', score: 82, since: null, values: {}, text: { title: '单话题连载', sub: '' }, anon: { title: '单话题连载', sub: '' } },
      { key: 'career', family: 'career', shape: 'big', role: 'main', score: 80, since: null, values: {}, text: { title: '生涯总账', sub: '' }, anon: { title: '生涯总账', sub: '' } },
      { key: 'delegation', family: 'leverage', shape: 'big', role: 'main', score: 76, since: null, values: {}, text: { title: '负责人派活占 73%', sub: '' }, anon: { title: '负责人派活占 73%', sub: '' } },
    ],
  };
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm02'), noBookAceView), false, 'm02 专卡应不合格');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm33'), noBookAceView), false, 'm33 专卡应不合格');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm35'), noBookAceView), false, 'm35 专卡应不合格');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm40'), noBookAceView), false, 'm40 专卡应不合格');
  assert.equal(isMotifEligible(catalog.motifs.find((m) => m.id === 'm43'), noBookAceView), true, '有称号时 m43 仍在候选池');
  for (const storyKey of ['book', 'career', 'delegation']) {
    for (let nonce = 0; nonce < 12; nonce += 1) {
      const picked = pickCardForStory(
        noBookAceView,
        storyKey,
        { ...noBookAceView.draw, motif: 'm01', series: 'print', nonce },
        null,
        [],
        catalog,
        bank,
      );
      assert.notEqual(picked.draw.motif, 'm43', `专卡不合格时点击 ${storyKey} 不得落到只画称号的 m43`);
      assert.ok(recoreIds.has(picked.draw.motif), `专卡不合格时点击 ${storyKey} 应回落换核旧图，实际 ${picked.draw.motif}`);
    }
  }
  for (let nonce = 0; nonce < 12; nonce += 1) {
    const rolled = rerollCardLocally(
      noBookAceView,
      { ...noBookAceView.draw, motif: 'm01', series: 'print', nonce },
      null,
      [],
      catalog,
      bank,
      'book',
    );
    assert.notEqual(rolled.draw.motif, 'm43', '换一张切到专卡不合格的非称号看点时也不得落到 m43');
    assert.ok(recoreIds.has(rolled.draw.motif), `换一张回落应选中换核旧图，实际 ${rolled.draw.motif}`);
  }

  // 5. 与「上一张」「换一张」联动：从「个人称号」点「换一张」平滑进入主角轮换且避开称号主家族；从任意小签点「换一张」紧接顺延
  const afterTitleReroll = rerollCardLocally(rich30, curDraw, curPosterId, recent, catalog, bank, TITLES_STORY_KEY);
  assert.ok(afterTitleReroll.story && afterTitleReroll.story !== TITLES_STORY_KEY, '从「个人称号」点换一张应平滑回到主角看点轮换');
  const prevSnap = stack[stack.length - 2];
  assert.equal(prevSnap.story, 'streak', '历史栈「上一张」应精准回退到点击个人称号前的 streak');
  const afterStreakReroll = rerollCardLocally(rich30, prevSnap.draw, prevSnap.posterId, recent, catalog, bank, prevSnap.story);
  assert.ok(afterStreakReroll.story && afterStreakReroll.story !== prevSnap.story, '从回退后的小签点换一张应从当前看点继续轮换');

  // 6. 与「隐藏姓名」联动：小签、本张看点（含主战场与个人称号）及渲染 SVG 均零泄漏真名与仓库名（含缺 anon 兜底）
  const anonBf = buildEffectiveV2View(rich30, { story: 'battlefield', hideName: true });
  const anonTitles = buildEffectiveV2View(rich30, { story: TITLES_STORY_KEY, draw: { ...rich30.draw, motif: 'm43', series: 'print', variant: 0 }, hideName: true });
  const anonChips = storyChipsOf(anonBf, catalog, 'records');
  for (const c of anonChips) {
    assert.ok(!c.label.includes('张实名') && !c.label.includes('secret-core-repo'), `隐藏姓名下小签泄漏隐私：${c.label}`);
  }
  const anonBfTitle = activeStoryHeadlineOf(anonBf);
  assert.ok(anonBfTitle.includes('仓库 A') && !anonBfTitle.includes('secret-core-repo') && !anonBfTitle.includes('张实名'), `隐藏姓名下主战场看点泄漏仓库名：${anonBfTitle}`);
  const anonTitleLine = activeStoryHeadlineOf(anonTitles);
  assert.ok(anonTitleLine.includes('钉子户') && anonTitleLine.includes('仓库 A') && !anonTitleLine.includes('secret-core-repo'), `隐藏姓名下个人称号看点泄漏仓库名：${anonTitleLine}`);
  const anonNoAnonField = buildEffectiveV2View({
    ...rich30,
    stories: rich30.stories.map((s) => (s.key === 'battlefield' ? { ...s, anon: undefined } : s)),
  }, { story: 'battlefield', hideName: true });
  assert.ok(!activeStoryHeadlineOf(anonNoAnonField).includes('secret-core-repo'), '主战场看点缺 anon 字段时隐藏姓名仍须兜底脱敏');

  // 6b. 缺 anon 边界脱敏：互为前缀且短名在前、中英混排插空格、缺 sub 不抛错、称号缺 anon 对称脱敏
  const prefixRepoView = {
    ...rich30,
    metrics: {
      ...rich30.metrics,
      battlefield: {
        by: 'repo',
        rows: [
          { name: 'covey', code: '仓库 A', share: 0.58 },
          { name: 'covey-internal', code: '仓库 B', share: 0.27 },
        ],
        unassigned: 0.15,
        count: 2,
        hardest: null,
      },
    },
    stories: rich30.stories.map((s) => (
      s.key === 'battlefield'
        ? {
            ...s,
            anon: undefined,
            values: {
              by: 'repo',
              rows: [
                { name: 'covey', code: '仓库 A', share: 0.58 },
                { name: 'covey-internal', code: '仓库 B', share: 0.27 },
              ],
            },
            text: { title: '碰了 2 个仓库，58% 的工时在 covey', sub: '排第二的 covey-internal 占 27%' },
          }
        : s
    )),
  };
  const prefixAnon = buildEffectiveV2View(prefixRepoView, { story: 'battlefield', hideName: true });
  const prefixBf = prefixAnon.stories.find((s) => s.key === 'battlefield');
  assert.equal(prefixBf.text.title, '碰了 2 个仓库，58% 的工时在 仓库 A');
  assert.equal(prefixBf.text.sub, '排第二的 仓库 B 占 27%', '互为前缀仓库名不得因短名在前残留 -internal 半截名');

  const mixedMissingSubView = {
    ...rich30,
    metrics: {
      ...rich30.metrics,
      battlefield: {
        by: 'project',
        rows: [
          { name: 'Covey产品体验', code: '专项 A', share: 0.62 },
          { name: 'Covey产品体验v2', code: '专项 B', share: 0.24 },
        ],
        unassigned: 0.14,
        count: 2,
        hardest: null,
      },
    },
    stories: rich30.stories.map((s) => (
      s.key === 'battlefield'
        ? {
            ...s,
            anon: undefined,
            values: {
              by: 'project',
              rows: [
                { name: 'Covey产品体验', code: '专项 A', share: 0.62 },
                { name: 'Covey产品体验v2', code: '专项 B', share: 0.24 },
              ],
            },
            // 故意省略 sub 字段验证空值保护，并用 spaced 后的中英混排标题
            text: { title: '碰了 2 个专项，62% 的工时在 Covey 产品体验，次选 Covey 产品体验 v2' },
          }
        : s
    )),
    titles: [
      { key: 'stay', name: '钉子户', family: 'field', ratio: 1.05, text: '62% 的工时都在 Covey 产品体验' },
    ],
  };
  let mixedAnon;
  assert.doesNotThrow(() => {
    mixedAnon = buildEffectiveV2View(mixedMissingSubView, { story: 'battlefield', hideName: true });
  }, '主战场看点缺 anon 且缺 sub 时不得抛 TypeError');
  const mixedBf = mixedAnon.stories.find((s) => s.key === 'battlefield');
  assert.equal(mixedBf.text.sub, '');
  assert.ok(
    mixedBf.text.title.includes('专项 A')
      && mixedBf.text.title.includes('专项 B')
      && !mixedBf.text.title.includes('Covey')
      && !mixedBf.text.title.includes('产品体验'),
    `中英混排插空格专项名须完整脱敏，实际：${mixedBf.text.title}`,
  );
  const mixedTitlesAnon = buildEffectiveV2View(mixedMissingSubView, {
    story: TITLES_STORY_KEY,
    draw: { ...rich30.draw, motif: 'm43', series: 'print', variant: 0 },
    hideName: true,
  });
  const mixedTitleHeadline = activeStoryHeadlineOf(mixedTitlesAnon);
  assert.equal(mixedTitleHeadline, '钉子户 · 62% 的工时都在 专项 A', '称号缺 anon 时 activeStoryHeadlineOf 须对称脱敏');
  const mixedM43Svg = renderV2Motif(mixedTitlesAnon);
  assert.ok(!mixedM43Svg.includes('Covey') && !mixedM43Svg.includes('产品体验'), '称号缺 anon 时 m43 海报也不得泄漏真专项名');
  const m43AnonSvg = renderV2Motif(anonTitles);
  assert.ok(!m43AnonSvg.includes('张实名') && !m43AnonSvg.includes('secret-core-repo'), '隐藏姓名下 m43 海报不得泄漏真名或仓库名');

  // 7. m44 缺 wow 主家族两端对齐：usageReportV2.ts 与 registry.js 均按 ['scale'] 计
  assert.deepEqual(effectiveHeroFamilies(m44Meta, rich30, 'wow'), ['change', 'scale']);
  const noWowView = { ...rich30, metrics: { ...rich30.metrics, wow: null } };
  const hiddenWowView = { ...rich30, hidden: ['wow'] };
  assert.deepEqual(effectiveHeroFamilies(m44Meta, noWowView, 'tokens'), ['scale']);
  assert.deepEqual(effectiveHeroFamilies(m44Meta, hiddenWowView, 'tokens'), ['scale']);
  // registry.js 同口径验证：缺 wow 时 change 家族短句不被误替换，scale 家族短句被正常去重；有 wow 时 change 家族短句被去重
  const m44NoWowChange = renderV2Motif({
    ...noWowView,
    draw: { ...noWowView.draw, motif: 'm44', variant: 0 },
    copy: { ...noWowView.copy, poster: { id: 'p_change_probe', title: '比上一个 30 天多跑 20%', sub: '', family: 'change' } },
  });
  assert.ok(m44NoWowChange.includes('本期读入 Token'), 'm44 缺 wow 须切换 Token 盘口');
  const m44WithWowChange = renderV2Motif({
    ...rich30,
    draw: { ...rich30.draw, motif: 'm44', variant: 0 },
    copy: { ...rich30.copy, poster: { id: 'p_change_probe', title: '比上一个 30 天多跑 20%', sub: '', family: 'change' } },
  });
  assert.ok(m44WithWowChange.includes('较前 30 天'), 'm44 有 wow 须呈现环比翻牌');
  const v2TsSrc = fs.readFileSync(path.join(CV, 'usageReportV2.ts'), 'utf8');
  assert.doesNotMatch(v2TsSrc, /确保选标题短句与跨张避重和飞书出图零分叉/u, 'effectiveHeroFamilies 上方过时注释须同步清理');

  // 8. m10 30 天环比与刷新纪录长副注零截断，纯工时态保留原两栏运程框
  for (const variant of [0, 1]) {
    const m10WowSvg = renderV2Motif({ ...rich30, story: 'wow', draw: { ...rich30.draw, motif: 'm10', variant } });
    assert.ok(
      m10WowSvg.includes('前 30 天 1,014.4 小时 → 本期 3,072.3 小时'),
      `m10 v${variant} 30 天环比副行应完整显示，不得截断`,
    );
    assert.ok(!m10WowSvg.includes('…'), `m10 v${variant} 30 天环比不应出现省略号截断`);
    const m10RecSvg = renderV2Motif({ ...rich30, story: 'records', draw: { ...rich30.draw, motif: 'm10', variant } });
    assert.ok(
      m10RecSvg.includes('原纪录 4,147 轮（10.17–11.15 那 30 天）') && !m10RecSvg.includes('…'),
      `m10 v${variant} 30 天刷新纪录副行应完整无截断`,
    );
  }
  const m10SinceSvg = renderV2Motif({
    ...rich30,
    story: 'wow',
    coverage: { ...rich30.coverage, wow: { share: 0.7, since: '2026-12-01', level: 'aux' } },
    draw: { ...rich30.draw, motif: 'm10', variant: 0 },
  });
  assert.ok(
    m10SinceSvg.includes('>较前 30 天工时<')
      && !m10SinceSvg.includes('较前 30 天工时 · 自 12.01 起')
      && m10SinceSvg.includes('前 30 天 1,014.4 小时 → 本期 3,072.3 小时 · 自 12.01 起')
      && !m10SinceSvg.includes('…'),
    'm10 换核态有 hero.since 时须拼入下方 440px 通栏副注而非挤进 204px 窄标签',
  );
  const m10PureHoursSvg = renderV2Motif({ ...rich30, story: null, draw: { ...rich30.draw, motif: 'm10', variant: 0 } });
  assert.ok(
    m10PureHoursSvg.includes('y="146"') && m10PureHoursSvg.includes('height="86"') && m10PureHoursSvg.includes('折合 384 个工作日'),
    'm10 纯工时态须保持原有两栏运程框布局',
  );

  // 9. UsageReportStudio / usageReport.css / tags.css 接入与规范守卫
  const studioSrc = fs.readFileSync(path.join(CV, 'UsageReportStudio.tsx'), 'utf8');
  const urCssSrc = fs.readFileSync(path.join(CV, 'usageReport.css'), 'utf8');
  const tagsCssSrc = fs.readFileSync(path.join(CV, 'tags.css'), 'utf8');
  assert.match(studioSrc, /data-testid="ur-story-chips"/u, 'UsageReportStudio 须渲染自选看点小签容器');
  assert.match(studioSrc, /pickCardForStory\(/u, '点击小签须调用 pickCardForStory');
  assert.match(studioSrc, /<HScroll\s+className="ur-story-scroll"/u, '手机端自选看点小签须经 HScroll 单行横滑');
  assert.match(studioSrc, /activeRect\.left\s*-\s*scrollerRect\.left\s*\+\s*scroller\.scrollLeft/u, '手机端横滑定位须基于 getBoundingClientRect 差值加 scrollLeft，避免 offsetLeft 坐标系偏移');
  assert.doesNotMatch(studioSrc, /activeEl\.offsetLeft/u, '不得使用易受祖先 padding 偏移的 activeEl.offsetLeft');
  assert.equal((studioSrc.match(/aria-label="自选看点"/gu) ?? []).length, 1, '手机端内层 .ur-story-chips 不得与外层 HScroll 重复声明 aria-label="自选看点"');
  assert.match(studioSrc, /if \(next !== effectiveTab\) \{\s*setDecks\(\{\}\);/u, '切换周期时须清空旧历史栈重置到新周期首屏');
  assert.match(studioSrc, /if \(live !== dailyLive\) \{\s*setDecks\(\{\}\);/u, '切换昨日收版/今日实时时须重置到首屏');
  assert.match(tagsCssSrc, /\.ur-story-chip\b/u, 'tags.css 短标签表须收录 .ur-story-chip');
  assert.match(urCssSrc, /\.cv \.ur-story-scroll \.ur-story-chips\s*\{[^}]*flex-wrap:\s*nowrap/u, '手机端小签横滑容器须设 flex-wrap: nowrap');
  assert.match(urCssSrc, /\.cv \.ur-story-chip\s*\{[^}]*min-height:\s*var\(--hit\)/u, '手机端小签须保障 44px 触控热区');
});
