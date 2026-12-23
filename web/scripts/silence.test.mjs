// 首包长静默的展示：什么时候画、画什么、什么时候能点「切备用重试」，以及自动备用卡的「补上可用备用」。
// 跑：node --import ./scripts/alias.mjs --test scripts/silence.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as TT from '../client/src/cv/topicText.ts';
import * as S from '../client/src/cv/silence.ts';
import * as W from '../client/src/cv/workerFailover.ts';
import * as K from '../client/src/cv/opTrack.ts';
import { progressOf } from '../server/modules/workbench/workbench.shapes.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

const wire = {
  job_id: 7, since: 1000, stage: 'retrying', label: '上游报错，重试中', words: '上游在报错，正在自动重试', switchable: true,
  detail: '已重试 3 次，上游返回：503', code: 'server_fault', code_words: '上游服务出错', code_at: '10:02', route: 'Codex · GPT 5.4',
  backup: 'Claude Code · Opus 5.5', extra: 'x',
};
const silence = (over = {}) => progressOf({ job_id: 7, silence: { ...wire, ...over } }).silence;
const draw = (over = {}) => TT.liveCardPresentation({
  stopping: false, stepHeadline: '', note: null, phase: '', hasOutput: false, startedAt: 900, lastActivityAt: 1290, now: 1300,
  snapLive: true, syncedAt: 1295, silence: silence(), ...over,
});

test('网页服务端只放行认识的字段；阶段不认识或缺时刻的整份丢掉', () => {
  const { extra, ...kept } = wire;
  assert.deepEqual(silence(), kept);
  assert.equal(silence({ stage: 'napping' }), undefined);
  assert.equal(silence({ since: 0 }), undefined);
  assert.equal(progressOf({ job_id: 7 }).silence, undefined);
  assert.equal(silence({ switching: true }).switching, true);
});

test('满 3 分钟才画：写停在哪一步和静默多久；重试提示刷新了最近动静也照画', () => {
  assert.deepEqual(draw(), { headline: '上游报错，重试中', waitSub: '已静默 5 分钟', stuck: true, silence: silence() });
  assert.equal(draw({ now: 1000 + TT.PRE_OUTPUT_QUIET_WARN_SEC - 1, syncedAt: 1170 }).silence, undefined);
  assert.equal(draw({ note: { text: '5 分钟没有动静，可能卡住了', stuck: true } }).headline, '上游报错，重试中');
});

test('有输出、在停、同步延迟、缓存数据、已结束的轮次都不画', () => {
  for (const over of [{ hasOutput: true }, { stepHeadline: '跑测试' }, { stopping: true }, { syncedAt: 1000, now: 1300 }, { snapLive: false },
    { turnStatus: 'done' }]) {
    assert.equal(draw(over).silence, undefined, JSON.stringify(over));
  }
});

test('模型在思考：照实写，不标黄，也不给切备用', () => {
  const thinking = silence({ stage: 'thinking', label: '模型在思考，还没输出', words: '模型已经在思考，还没有输出文字', switchable: false });
  assert.equal(draw({ silence: thinking }).stuck, false);
  assert.equal(S.silenceCanSwitch(thinking), false);
  assert.equal(S.silenceNeedsBackup(thinking), false);
  assert.match(S.silenceRows(thinking, 1300).at(-1).text, /不用切/u);
});

test('点过「切备用重试」以后只说在切，不再给按钮', () => {
  const switching = silence({ switching: true });
  assert.deepEqual(draw({ silence: switching, now: 1010, syncedAt: 1005 }).headline, TT.SWITCHING_BACKUP_LABEL);
  assert.equal(S.silenceCanSwitch(switching), false);
});

test('上游重试的提示不算模型输出；Covey 没说静默时进展照旧算', () => {
  const turn = { status: 'running', job_id: '7', progress_notes: [{ text: '上游 503，5 秒后重试' }] };
  assert.equal(TT.hasLiveTurnOutput({ turn, progress: { job_id: 7, silence: silence() } }), false);
  assert.equal(TT.hasLiveTurnOutput({ turn, progress: { job_id: 7 } }), true);
  assert.equal(TT.hasLiveTurnOutput({ turn: { ...turn, body: '好的' }, progress: { job_id: 7, silence: silence() } }), true);
});

test('诊断一行一条：停在哪、静默多久、线路、最近报错、备用；没有备用时说原因并带去设置', () => {
  const rows = S.silenceRows(silence(), 1300);
  assert.deepEqual(rows.map((r) => r.key), ['stage', 'quiet', 'route', 'error', 'backup']);
  assert.equal(rows[0].text, '上游在报错，正在自动重试。已重试 3 次，上游返回：503');
  assert.equal(rows[3].text, '上游服务出错（10:02）');
  assert.match(rows[4].text, /Claude Code · Opus 5\.5/u);
  const none = silence({ backup: '', backup_why: '自动备用没开，没有备用模型可以切' });
  assert.equal(S.silenceCanSwitch(none), false);
  assert.equal(S.silenceNeedsBackup(none), true);
  assert.match(S.silenceRows(none, 1300).at(-1).text, /自动备用没开/u);
});

test('切备用算办好：看到在切或跑的已是新一轮；原来那轮还在跑不算', () => {
  const done = K.expectation({ op_id: 'o', kind: 'recover', topic_key: 't', payload: { action: 'backup', job_id: '7' } }, new Set());
  const seen = (progress) => done({ snap: { topics: [{ key: 't', state: '在做', tone: 'running', progress }] } });
  assert.equal(seen({ job_id: 7, silence: silence() }), false);
  assert.equal(seen({ job_id: 7, silence: silence({ switching: true }) }), true);
  assert.equal(seen({ job_id: 8 }), true);
});

test('补上可用备用：接在最后；排满时只换掉管家和负责人用不上的最后一条', () => {
  const suggest = { harness: 'codex', model: 'gpt-5.4', effort: 'default' };
  const added = { harness: 'codex', model: 'gpt-5.4', effort: '' };
  const noTools = { harness: 'acp', model: 'demo/gemini-4-neon', effort: '', scheduler_why: '接不了 Bridge 工具' };
  const other = { harness: 'claude', model: 'opus', effort: 'high' };
  assert.deepEqual(W.chainWithSuggested([noTools], suggest, 8), [noTools, added]);
  assert.deepEqual(W.chainWithSuggested([noTools, other], suggest, 2), [added, other]);
  assert.equal(W.chainWithSuggested([other], suggest, 1), null);
  assert.equal(W.chainWithSuggested([noTools], undefined, 8), null);
});

test('过程卡、活动行和运行胶囊都从同一份诊断画按钮', () => {
  for (const file of ['chatTurn.tsx', 'ActRow.tsx', 'ConvBits.tsx']) {
    const src = readCv(file);
    assert.match(src, /silence: (turnProgress|alignedProgress)\?\.silence/u, file);
    assert.match(src, /<SilenceActions/u, file);
  }
  const card = readCv('settings/WorkerFailoverCard.tsx');
  assert.match(card, /data-testid="wf-scheduler-fix-btn"/u);
  assert.match(card, /item\.scheduler_why && !item\.notice \?/u); // 已失效的一条已经写了 notice，不再说一遍
  assert.match(readCv('SilenceBits.tsx'), /<PopoverContent side="bottom"/u); // 朝下开，不盖住过程卡的状态行
});
