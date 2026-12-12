// 设置页「辅助模型」下面常开的最近一次（T884、T1001）：一行说什么、什么颜色。跑：npm run test:assist
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as A from '../client/src/cv/assistRecent.ts';

const NOW = 1_800_000_000;
const R = (extra = {}) => ({ feature: 'tidy', label: '整理专项', harness: 'codex', name: 'Codex', model: 'gpt-6-astra', ok: true,
  code: '', words: '', ms: 8400, at: NOW - 180, manual: false, ...extra });

test('成了：用了谁带模型，耗时到 0.1 秒，几分钟前', () => {
  assert.deepEqual(A.recentLine(R(), NOW), { key: 'tidy', feature: '整理专项', who: 'Codex · gpt-6-astra', result: '正常', tone: 'ok',
    why: '', took: '8.4 秒', when: '3 分钟前' });
});

test('调了没成：红字，结果带原因；没调模型（不用模型、刚失败过）灰字、没有耗时', () => {
  const bad = A.recentLine(R({ ok: false, code: 'authentication_error', words: '登录失效或没有权限', ms: 900 }), NOW);
  assert.deepEqual([bad.result, bad.tone, bad.why, bad.took], ['出错：登录失效或没有权限', 'bad', '登录失效或没有权限', '900 毫秒']);
  const off = A.recentLine(R({ ok: false, code: 'broken', words: '刚失败过，15 分钟内后台先不用它', ms: 0 }), NOW);
  assert.deepEqual([off.result, off.tone, off.took], ['未调用：刚失败过，15 分钟内后台先不用它', 'off', '—']);
  const none = A.recentLine(R({ ok: false, harness: '', name: '', model: '', code: 'none', words: '', ms: 0 }), NOW);
  assert.deepEqual([none.who, none.result], ['—', '未调用']);
});

test('T1001：超时、限流这类过一会儿就好、又有兜底的没成是橙字，写出兜底（分流按新开处理）', () => {
  const track = A.recentLine(R({ feature: 'track', label: '分流', ok: false, code: 'timeout', words: '超时了', ms: 20482 }), NOW);
  assert.deepEqual([track.result, track.tone, track.took], ['超时，按新开处理', 'warn', '20 秒']);
  const tidy = A.recentLine(R({ ok: false, code: 'rate_limited', words: '模型服务限流', ms: 3000 }), NOW);
  assert.deepEqual([tidy.result, tidy.tone], ['限流，下次再整理', 'warn']);
  const learn = A.recentLine(R({ feature: 'learn', label: '自动记记忆', ok: false, code: 'server_fault', words: '服务临时故障' }), NOW);
  assert.equal(learn.result, '服务临时故障，本轮跳过');
});

test('主人点的写明；没有时间写 —；旧版 Covey 没有 recent 是空表', () => {
  assert.equal(A.recentLine(R({ manual: true, at: NOW - 30 }), NOW).when, '刚刚 · 手动');
  assert.equal(A.recentLine(R({ at: 0 }), NOW).when, '—');
  assert.deepEqual(A.recentLines(undefined, NOW), []);
  assert.equal(A.tookWords(12500), '13 秒');
});

test('只列分流、整理专项、自动记记忆三行（T898）：旧版 Covey 的补话题要点并进整理专项取较新的一次，已下线的几项不列', () => {
  const rows = [R({ feature: 'patrol', label: '巡逻' }), R({ feature: 'learn', label: '记忆自己长', at: NOW - 60 }),
    R({ feature: 'backfill', label: '补话题要点', at: NOW - 10, ms: 5200 }), R({ feature: 'tidy', at: NOW - 600 }),
    R({ feature: 'track', label: '分流', ms: 1900 }), R({ feature: 'tidy_realtime', label: '实时归并' }), R({ feature: 'look', label: '看看' })];
  const lines = A.recentLines(rows, NOW);
  assert.deepEqual(lines.map((l) => [l.key, l.feature]), [['track', '分流'], ['tidy', '整理专项'], ['learn', '自动记记忆']]);
  assert.equal(lines[1].took, '5.2 秒');
  assert.deepEqual(A.SHOWN, ['track', 'tidy', 'learn']);
});

test('辅助模型行内轻状态摘要：全正常折成 1 行（取最近时间）、全未调用不展开、存在 warn/bad 自动展开且 bad 优先', () => {
  assert.deepEqual(A.assistHealthSummary([]), {
    hasLines: false,
    abnormal: false,
    tone: 'off',
    label: '还没调过模型',
  });

  const okRows = [
    R({ feature: 'track', label: '分流', at: NOW - 3600 }),
    R({ feature: 'tidy', label: '整理专项', at: NOW - 10800 }),
    R({ feature: 'learn', label: '自动记记忆', at: NOW - 46800 }),
  ];
  const okSum = A.assistHealthSummary(A.recentLines(okRows, NOW), okRows, NOW);
  assert.deepEqual(okSum, {
    hasLines: true,
    abnormal: false,
    tone: 'ok',
    label: '3 项运行正常 · 最近 1 小时前',
  });

  const mixedOffRows = [
    R({ feature: 'track', label: '分流', at: NOW - 180 }),
    R({ feature: 'tidy', label: '整理专项', ok: false, code: 'none', words: '不用模型', at: NOW - 600 }),
  ];
  const mixedOffSum = A.assistHealthSummary(A.recentLines(mixedOffRows, NOW), mixedOffRows, NOW);
  assert.equal(mixedOffSum.abnormal, false);
  assert.equal(mixedOffSum.tone, 'ok');
  assert.equal(mixedOffSum.label, '1 项运行正常 · 1 项未调用 · 最近 3 分钟前');

  const warnRows = [
    R({ feature: 'track', label: '分流', ok: false, code: 'timeout', words: '超时了', ms: 30000, at: NOW - 180 }),
    R({ feature: 'tidy', label: '整理专项', at: NOW - 10800 }),
    R({ feature: 'learn', label: '自动记记忆', at: NOW - 46800 }),
  ];
  const warnSum = A.assistHealthSummary(A.recentLines(warnRows, NOW), warnRows, NOW);
  assert.deepEqual(warnSum, {
    hasLines: true,
    abnormal: true,
    tone: 'warn',
    label: '分流超时，按新开处理 · 3 分钟前',
  });

  const badAndWarnRows = [
    R({ feature: 'track', label: '分流', ok: false, code: 'timeout', words: '超时了', ms: 30000, at: NOW - 180 }),
    R({ feature: 'tidy', label: '整理专项', ok: false, code: 'authentication_error', words: '登录失效', ms: 900, at: NOW - 120 }),
  ];
  const badSum = A.assistHealthSummary(A.recentLines(badAndWarnRows, NOW), badAndWarnRows, NOW);
  assert.equal(badSum.abnormal, true);
  assert.equal(badSum.tone, 'bad');
  assert.equal(badSum.label, '整理专项出错：登录失效 等 2 项异常');
});
