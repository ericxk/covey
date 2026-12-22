// 设置页「辅助模型」最近一次与健康条（消费后端结构化 last_result / current_gate / attention）。跑：npm run test:assist
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as A from '../client/src/cv/assistRecent.ts';

const NOW = 1_800_000_000;
const WEB_ROOT = join(dirname(fileURLToPath(import.meta.url)), '..');

const NO_GATE = { kind: 'none', code: '', until: 0, words: '' };

const R = (extra = {}) => {
  const base = {
    feature: 'tidy',
    label: '整理专项',
    harness: 'codex',
    name: 'Codex',
    model: 'gpt-6-astra',
    via: '',
    ok: true,
    code: '',
    words: '',
    ms: 8400,
    at: NOW - 180,
    manual: false,
    current: true,
    until: 0,
    ...extra,
  };
  return {
    ...base,
    last_result: extra.last_result ?? {
      ok: base.ok,
      code: base.code,
      words: base.words,
      kind: base.ok ? 'ok' : 'one_off',
      ms: base.ms,
      at: base.at,
      manual: base.manual,
      via: base.via,
    },
    current_gate: extra.current_gate ?? (
      !base.ok && base.current !== false && base.until > 0
        ? { kind: 'broken', code: base.code || 'broken', until: base.until, words: '刚失败过，15 分钟内后台先不用它' }
        : NO_GATE
    ),
    attention: extra.attention ?? (
      base.current === false || base.ok || base.code === 'none' || base.code === 'not_enabled'
        ? 'none'
        : ['timeout', 'rate_limited', 'server_fault', 'request_hung', 'cooling'].includes(base.code)
          ? 'notice'
          : 'error'
    ),
  };
};

test('成了：用了谁带可读模型名，耗时到 0.1 秒，几分钟前', () => {
  assert.deepEqual(A.recentLine(R(), NOW), {
    key: 'tidy',
    feature: '整理专项',
    who: 'Codex · GPT-6 Astra',
    stale: false,
    attention: 'none',
    pause: '',
    result: '正常',
    tone: 'ok',
    why: '',
    took: '8.4 秒',
    when: '3 分钟前',
  });
  assert.equal(A.recentLine(R({ via: 'Codex · Flux · gpt-6-astra', model: 'flux/gpt-6-astra' }), NOW).who, 'Codex · Flux · GPT-6 Astra');
  assert.equal(A.recentLine(R({ name: 'Antigravity', model: 'gemini-4-neon', via: 'Antigravity · gemini-4-neon' }), NOW).who, 'Antigravity · Gemini 4 Neon');
});

test('调了没成：红字带原因；没调模型（不用模型）灰字无耗时；超时/限流橙字写出兜底', () => {
  const bad = A.recentLine(R({ ok: false, code: 'authentication_error', words: '登录失效或没有权限', ms: 900, attention: 'error' }), NOW);
  assert.deepEqual([bad.result, bad.tone, bad.why, bad.took, bad.attention], ['出错：登录失效或没有权限', 'bad', '登录失效或没有权限', '900 毫秒', 'error']);

  const none = A.recentLine(R({ ok: false, harness: '', name: '', model: '', code: 'none', words: '', ms: 0, attention: 'none' }), NOW);
  assert.deepEqual([none.who, none.result, none.tone, none.took], ['—', '未调用', 'off', '—']);

  const track = A.recentLine(R({ feature: 'track', label: '分流', ok: false, code: 'timeout', words: '超时了', ms: 20482, attention: 'notice' }), NOW);
  assert.deepEqual([track.result, track.tone, track.took], ['超时，按新开处理', 'warn', '20 秒']);

  const polish = A.recentLine(R({ feature: 'reply_polish', label: '白话精修', ok: false, code: 'timeout', words: '超时了', ms: 60604, attention: 'notice' }), NOW);
  assert.deepEqual([polish.result, polish.tone, polish.took], ['超时，已用原稿', 'warn', '61 秒']);

  const tidy = A.recentLine(R({ ok: false, code: 'rate_limited', words: '模型服务限流', ms: 3000, attention: 'notice' }), NOW);
  assert.deepEqual([tidy.result, tidy.tone], ['限流，下次再整理', 'warn']);

  const learn = A.recentLine(R({ feature: 'learn', label: '自动记记忆', ok: false, code: 'server_fault', words: '服务临时故障', attention: 'notice' }), NOW);
  assert.equal(learn.result, '服务临时故障，本轮跳过');
});

test('超龄旧硬错（attention=stale）：显示“历史失败，待本功能复验”，退出红条异常数且绝不洗绿', () => {
  const agedQuip = R({
    feature: 'report_quip',
    label: '战报短评',
    harness: 'claude',
    name: 'Claude Code',
    model: 'super-relay/kimi-k3.1-pro',
    via: 'Claude Code · SuperRelay · kimi-k3.1-pro',
    ok: false,
    code: 'model_unavailable',
    words: '所选模型在账号里用不了',
    ms: 2770,
    at: NOW - 75600,
    current: true,
    until: 0,
    current_gate: NO_GATE,
    attention: 'stale',
  });
  const line = A.recentLine(agedQuip, NOW);
  assert.equal(line.tone, 'off');
  assert.equal(line.attention, 'stale');
  assert.equal(line.pause, '');
  assert.equal(line.result, '历史失败，待本功能复验（上次：所选模型在账号里用不了）');

  // 仅有超龄旧硬错：不标红、不自动展开、也不标绿“运行正常”
  const onlyStale = A.assistHealthSummary([agedQuip], NOW);
  assert.deepEqual(onlyStale, {
    hasLines: true,
    abnormal: false,
    abnormalKey: '',
    tone: 'off',
    label: '战报短评历史失败，待本功能复验',
  });

  // 单功能成功只更新本功能：别的功能正常时，不能把战报短评洗绿成全正常
  const learnOk = R({
    feature: 'learn',
    label: '自动记记忆',
    harness: 'claude',
    name: 'Claude Code',
    via: 'Claude Code · SuperRelay · kimi-k3.1-pro',
    ok: true,
    at: NOW - 60,
    attention: 'none',
  });
  const mixed = A.assistHealthSummary([learnOk, agedQuip], NOW);
  assert.equal(mixed.abnormal, false);
  assert.equal(mixed.tone, 'off');
  assert.equal(mixed.label, '1 项运行正常 · 1 项待复验 · 最近 1 分钟前');
});

test('单次超时保留橙色不混进红条、按 U14 自动展开；与超龄旧错并存时只显示橙条+待复验数', () => {
  const agedQuip = R({
    feature: 'report_quip',
    label: '战报短评',
    ok: false,
    code: 'model_unavailable',
    words: '所选模型在账号里用不了',
    ms: 2770,
    at: NOW - 75600,
    attention: 'stale',
  });
  const polishTimeout = R({
    feature: 'reply_polish',
    label: '白话精修',
    ok: false,
    code: 'timeout',
    words: '超时了',
    ms: 60604,
    at: NOW - 180,
    attention: 'notice',
  });
  const switchedTrack = R({
    feature: 'track',
    label: '分流',
    harness: 'agy',
    name: 'Antigravity',
    model: '',
    via: 'Antigravity',
    ok: false,
    code: 'unusable',
    words: '当时不可用',
    ms: 0,
    at: NOW - 172800,
    current: false,
    attention: 'none',
  });

  // 还原 12-22 21:52 截图三行组合：修复后不再是红条“等 2 项异常”，而是橙色提示 + 1 项待复验，且按 U14 自动展开
  const sum = A.assistHealthSummary([switchedTrack, agedQuip, polishTimeout], NOW);
  assert.equal(sum.tone, 'warn');
  assert.equal(sum.abnormal, true);
  assert.ok(sum.abnormalKey.length > 0);
  assert.equal(sum.label, '白话精修超时，已用原稿 · 3 分钟前 · 1 项待复验');

  // 单超时场景：橙条且按 U14 自动展开
  const singleTimeout = A.assistHealthSummary([polishTimeout], NOW);
  assert.equal(singleTimeout.tone, 'warn');
  assert.equal(singleTimeout.abnormal, true);
  assert.ok(singleTimeout.abnormalKey.length > 0);
  assert.equal(singleTimeout.label, '白话精修超时，已用原稿 · 3 分钟前');
});

test('真熔断加超时：红条仅计硬错异常数，同通道单次超时仍保持橙字 notice 绝不变成红字“出错：超时了”', () => {
  const activeGate = { kind: 'broken', code: 'authentication_error', until: NOW + 780, words: '刚失败过，15 分钟内后台先不用它' };
  const oneErrOneTimeout = [
    R({
      feature: 'reply_polish',
      label: '白话精修',
      ok: false,
      code: 'timeout',
      words: '超时了',
      ms: 60604,
      at: NOW - 180,
      until: NOW + 780,
      current_gate: activeGate,
      attention: 'notice',
    }),
    R({
      feature: 'tidy',
      label: '整理专项',
      ok: false,
      code: 'authentication_error',
      words: '登录失效或没有权限',
      ms: 900,
      at: NOW - 120,
      until: NOW + 780,
      current_gate: activeGate,
      attention: 'error',
    }),
  ];
  const lines = A.recentLines(oneErrOneTimeout, NOW);
  const polishLine = lines.find((l) => l.key === 'reply_polish');
  assert.equal(polishLine?.tone, 'warn');
  assert.equal(polishLine?.result, '超时，已用原稿');
  assert.notEqual(polishLine?.result, '出错：超时了');

  const sum1 = A.assistHealthSummary(oneErrOneTimeout, NOW);
  assert.equal(sum1.abnormal, true);
  assert.equal(sum1.tone, 'bad');
  assert.equal(sum1.label, '整理专项出错：登录失效或没有权限 · 另有 1 项提示');
  assert.doesNotMatch(sum1.label, /2 项异常/u);

  const twoErrOneTimeout = [
    ...oneErrOneTimeout,
    R({ feature: 'report_quip', label: '战报短评', ok: false, code: 'model_unavailable', words: '所选模型在账号里用不了', ms: 2000, at: NOW - 60, until: NOW + 840, current_gate: activeGate, attention: 'error' }),
  ];
  const sum2 = A.assistHealthSummary(twoErrOneTimeout, NOW);
  assert.equal(sum2.abnormal, true);
  assert.equal(sum2.tone, 'bad');
  assert.equal(sum2.label, '整理专项出错：登录失效或没有权限 等 2 项异常 · 另有 1 项提示');
  assert.doesNotMatch(sum2.label, /3 项异常/u);
});

test('通道此刻不可用与闸门组合：一律写当下原因，彻底消灭任何组合下的“现在用不了”与过期用语', () => {
  // 1) 此刻没登录 + 上次超时 -> 写当下原因“暂不可用：没登录”，而非“出错：超时了”
  const unavailAfterTimeout = R({
    feature: 'reply_polish',
    label: '白话精修',
    ok: false,
    code: 'timeout',
    words: '超时了',
    ms: 60604,
    at: NOW - 180,
    current_gate: { kind: 'unavailable', code: 'not_signed_in', until: 0, words: '没登录' },
    attention: 'error',
  });
  const l1 = A.recentLine(unavailAfterTimeout, NOW);
  assert.equal(l1.tone, 'bad');
  assert.equal(l1.result, '暂不可用：没登录');
  assert.equal(l1.why, '没登录');

  // 2) 此刻没登录 + 3 天前“回答看不懂” -> 写当下原因“暂不可用：没登录”
  const unavailAfterOldHard = R({
    feature: 'tidy',
    label: '整理专项',
    ok: false,
    code: 'bad_output',
    words: '回答看不懂',
    ms: 1400,
    at: NOW - 259200,
    current_gate: { kind: 'unavailable', code: 'not_signed_in', until: 0, words: '没登录' },
    attention: 'error',
  });
  assert.equal(A.recentLine(unavailAfterOldHard, NOW).result, '暂不可用：没登录');

  // 3) unusable 行遇通道熔断 -> 写闸门原因，绝不再写“现在用不了”
  const unusableOnBroken = R({
    feature: 'track',
    label: '分流',
    ok: false,
    code: 'unusable',
    words: '现在用不了',
    ms: 0,
    at: NOW - 300,
    until: NOW + 600,
    current_gate: { kind: 'broken', code: 'authentication_error', until: NOW + 600, words: '刚失败过，15 分钟内后台先不用它' },
    attention: 'error',
  });
  const l3 = A.recentLine(unusableOnBroken, NOW);
  assert.equal(l3.result, '未调用：刚失败过，15 分钟内后台先不用它');
  assert.ok(!l3.result.includes('现在用不了'));

  // 4) 超龄 broken / cooling / refusal_gate 过去式用语
  const staleBroken = R({
    feature: 'report_quip',
    label: '战报短评',
    ok: false,
    code: 'broken',
    words: '当时在熔断，没调用',
    ms: 0,
    at: NOW - 7200,
    current_gate: NO_GATE,
    attention: 'stale',
  });
  assert.equal(A.recentLine(staleBroken, NOW).result, '历史失败，待本功能复验（上次：当时在熔断，没调用）');
  assert.ok(!A.recentLine(staleBroken, NOW).result.includes('15 分钟内'));

  const oldRefusal = R({
    feature: 'tidy',
    label: '整理专项',
    ok: false,
    code: 'refusal_gate',
    words: '当天被拦次数到上限，没调用',
    ms: 0,
    at: NOW - 90000,
    current: false,
    attention: 'none',
  });
  assert.equal(A.recentLine(oldRefusal, NOW).result, '旧配置未调用：当天被拦次数到上限，没调用');
  assert.ok(!A.recentLine(oldRefusal, NOW).result.includes('今天'));
});

test('仍在熔断与冷却：熔断标红自动展开并写暂停分钟；冷却为橙色提示且按 U14 自动展开', () => {
  const brokenRow = R({
    feature: 'reply_polish',
    label: '白话精修',
    harness: 'claude',
    name: 'Claude Code',
    model: 'super-relay/kimi-k3.1-pro',
    via: 'Claude Code · SuperRelay · kimi-k3.1-pro',
    ok: false,
    code: 'model_unavailable',
    words: '所选模型在账号里用不了',
    ms: 3784,
    at: NOW - 540,
    until: NOW - 540 + 900,
    current_gate: { kind: 'broken', code: 'model_unavailable', until: NOW - 540 + 900, words: '刚失败过，15 分钟内后台先不用它' },
    attention: 'error',
  });
  const line = A.recentLine(brokenRow, NOW);
  assert.equal(line.tone, 'bad');
  assert.equal(line.pause, '后台暂停调用，约 6 分钟后再试');
  assert.equal(A.recentLine(brokenRow, NOW + 400).pause, '');

  const sumBroken = A.assistHealthSummary([brokenRow], NOW);
  assert.equal(sumBroken.abnormal, true);
  assert.equal(sumBroken.tone, 'bad');
  assert.equal(sumBroken.label, '白话精修出错：所选模型在账号里用不了 · 9 分钟前');

  const coolingRow = R({
    feature: 'tidy',
    label: '整理专项',
    ok: false,
    code: 'cooling',
    words: '这一项刚被官方内容安全拦过，6 小时内不再送给它',
    ms: 0,
    at: NOW - 60,
    current_gate: { kind: 'cooling', code: 'cooling', until: NOW + 3540, words: '这一项刚被官方内容安全拦过，6 小时内不再送给它' },
    attention: 'notice',
  });
  const sumCooling = A.assistHealthSummary([coolingRow], NOW);
  assert.equal(sumCooling.abnormal, true);
  assert.ok(sumCooling.abnormalKey.length > 0);
  assert.equal(sumCooling.tone, 'warn');
  assert.match(A.recentLine(coolingRow, NOW).pause, /本项暂停调用，约 59 分钟后再试/u);
});

test('切换前旧配置行：淡化排在后面、标明旧配置、绝不再写“现在用不了”；切回旧通道后按现态重新评估', () => {
  const switched = [
    R({
      feature: 'track',
      label: '分流',
      harness: 'agy',
      name: 'Antigravity',
      model: '',
      via: 'Antigravity',
      ok: false,
      code: 'unusable',
      words: '现在用不了', // 即使旧后端发来“现在用不了”，前端旧配置行也绝不再渲染它
      ms: 0,
      at: NOW - 172800,
      current: false,
      attention: 'none',
    }),
    R({
      feature: 'tidy',
      label: '整理专项',
      harness: 'agy',
      name: 'Antigravity',
      model: 'flux/gemini-4-neon',
      via: 'Antigravity · Flux · gemini-4-neon',
      ok: false,
      code: 'quota_exhausted',
      words: '额度用完了',
      ms: 1180,
      at: NOW - 840,
      current: false,
      attention: 'none',
    }),
  ];
  const lines = A.recentLines(switched, NOW);
  assert.equal(lines[0].stale, true);
  assert.equal(lines[0].tone, 'off');
  assert.equal(lines[0].result, '旧配置未调用（当时不可用）');
  assert.ok(!lines[0].result.includes('现在用不了'));
  assert.equal(lines[1].result, '旧配置曾出错：额度用完了');

  const fresh = A.assistHealthSummary(switched, NOW);
  assert.deepEqual(fresh, { hasLines: true, abnormal: false, abnormalKey: '', tone: 'off', label: '新设置还没调过模型' });

  // 切回旧通道且此刻确实仍不可用：标红展开
  const switchedBackBad = R({
    feature: 'track',
    label: '分流',
    harness: 'agy',
    name: 'Antigravity',
    via: 'Antigravity',
    ok: false,
    code: 'unusable',
    words: '现在用不了',
    ms: 0,
    at: NOW - 172800,
    current: true,
    current_gate: { kind: 'unavailable', code: 'quota_exhausted', until: 0, words: '额度用完了' },
    attention: 'error',
  });
  const backSum = A.assistHealthSummary([switchedBackBad], NOW);
  assert.equal(backSum.abnormal, true);
  assert.equal(backSum.tone, 'bad');
  assert.match(backSum.label, /分流未调用：额度用完了/u);
});

test('平静未调用（none / not_enabled）、主界面顺序与旧版无结构化字段兼容', () => {
  assert.deepEqual(A.assistHealthSummary([], NOW), {
    hasLines: false,
    abnormal: false,
    abnormalKey: '',
    tone: 'off',
    label: '还没调过模型',
  });

  const okRows = [
    R({ feature: 'track', label: '分流', at: NOW - 3600 }),
    R({ feature: 'tidy', label: '整理专项', at: NOW - 10800 }),
    R({ feature: 'learn', label: '自动记记忆', at: NOW - 46800 }),
  ];
  assert.deepEqual(A.assistHealthSummary(okRows, NOW), {
    hasLines: true,
    abnormal: false,
    abnormalKey: '',
    tone: 'ok',
    label: '3 项运行正常 · 最近 1 小时前',
  });

  const quietOffRows = [
    R({ feature: 'track', label: '分流', ok: false, code: 'none', words: '设置里选了不用模型', ms: 0, at: NOW - 180, attention: 'none' }),
    R({ feature: 'tidy', label: '整理专项', ok: false, code: 'not_enabled', words: '这台机器上没启用', ms: 0, at: NOW - 600, attention: 'none' }),
  ];
  assert.deepEqual(A.assistHealthSummary(quietOffRows, NOW), {
    hasLines: true,
    abnormal: false,
    abnormalKey: '',
    tone: 'off',
    label: '2 项未调用',
  });

  // 折叠状态机：仅红色异常触发自动展开，异常变化重置手动收起，消除后自动收起
  let state = A.INITIAL_ASSIST_FOLD;
  assert.equal(A.isAssistFoldOpen(state, ''), false);
  state = A.toggleAssistFoldState(state, '');
  assert.equal(A.isAssistFoldOpen(state, ''), true);

  const errKey1 = A.assistHealthSummary([R({ ok: false, code: 'authentication_error', words: '登录失效', attention: 'error' })], NOW).abnormalKey;
  assert.ok(errKey1.length > 0);
  state = A.syncAssistFoldState(state, errKey1);
  assert.equal(A.isAssistFoldOpen(state, errKey1), true);
  state = A.toggleAssistFoldState(state, errKey1);
  assert.equal(A.isAssistFoldOpen(state, errKey1), false);
  const errKey2 = A.assistHealthSummary([R({ ok: false, code: 'quota_exhausted', words: '额度用完了', attention: 'error' })], NOW).abnormalKey;
  assert.notEqual(errKey2, errKey1);
  state = A.syncAssistFoldState(state, errKey2);
  assert.equal(A.isAssistFoldOpen(state, errKey2), true);
  state = A.syncAssistFoldState(state, '');
  assert.equal(A.isAssistFoldOpen(state, ''), false);

  // 旧版后端不发 attention / current 字段时的兼容
  const legacyRow = {
    feature: 'tidy', label: '整理专项', harness: 'codex', name: 'Codex', model: 'gpt-6-astra',
    ok: false, code: 'authentication_error', words: '登录失效或没有权限', ms: 900, at: NOW - 60, manual: false,
  };
  assert.equal(A.assistHealthSummary([legacyRow], NOW).tone, 'bad');
  assert.equal(A.recentLines([legacyRow], NOW)[0].stale, false);
});

test('结构守卫：前端只消费结构化 attention / current_gate / last_result 且旧配置标签为“旧配置”', () => {
  const recentSrc = readFileSync(join(WEB_ROOT, 'client/src/cv/assistRecent.ts'), 'utf8');
  const recentCode = recentSrc.replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gmu, '');
  const configSrc = readFileSync(join(WEB_ROOT, 'client/src/cv/settings/ConfigTab.tsx'), 'utf8');
  assert.match(recentCode, /r\.attention/u);
  assert.match(recentCode, /r\.current_gate/u);
  assert.match(recentCode, /r\.last_result/u);
  assert.doesNotMatch(recentCode, /现在用不了/u, '前端代码逻辑不得再拼写或反解“现在用不了”');
  assert.match(configSrc, />旧配置</u);
  assert.match(configSrc, /data-attention=/u);
});
