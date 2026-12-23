// 三角色运行中过程卡底线、首包前等待态与静默提醒、运行中三角色统一展开 3 章、LivePill 显隐，
// 以及负责人无声唤醒轮展开详情、房间子话题 1s 秒表和瘦身停止轮模型/记忆入口回归测试。
// 跑：node --import ./scripts/alias.mjs --test scripts/live-process-unification.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as TT from '../client/src/cv/topicText.ts';
import * as FMT from '../client/src/cv/format.ts';
import * as PS from '../client/src/cv/processStream.ts';
import * as F from '../client/src/cv/scrollFollow.ts';
import { runningNow, turnView } from '../server/modules/workbench/workbench.snapshot.ts';
import { progressOf } from '../server/modules/workbench/workbench.shapes.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('首包前等待态与静默超 3 分钟提醒：实时态提示等待回应与静默时长，缓存态/停止态/有输出态/终态不误报', () => {
  assert.equal(typeof TT.liveCardPresentation, 'function', 'topicText.ts 须导出统一纯函数 liveCardPresentation');
  assert.equal(typeof TT.hasLiveTurnOutput, 'function', 'topicText.ts 须导出统一输出判定 hasLiveTurnOutput');
  assert.equal(typeof TT.resolveSnapshotSyncDelay, 'function', 'topicText.ts 须导出同步延迟判定 resolveSnapshotSyncDelay');

  // 1. 首包前 45 秒（0 步骤、0 进展、0 用量、无首包）：显示等待模型回应，不标卡住
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: false,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1045,
      snapLive: true,
      syncedAt: 1040,
    }),
    { headline: '正在等待模型回应', waitSub: '', stuck: false },
  );

  // 2. 同步新鲜且首包前真静默满 3 分钟（293 秒 = 4 分 53 秒）：向下取整为 4 分钟，不超实际总耗时
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: false,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1293,
      snapLive: true,
      syncedAt: 1290,
    }),
    { headline: '正在等待模型回应', waitSub: '已静默 4 分钟，仍未收到首包', stuck: true },
  );

  // 2b. 回归：9 分 54 秒（594 秒）向下取整为「已静默 9 分钟」，不四舍五入成 10 分钟与过程秒表 9 分 54 秒穿帮
  assert.equal(FMT.fmtDur(594), '9 分 54 秒');
  assert.equal(FMT.waitText(594), '9 分钟');
  assert.equal(FMT.waitText(300), '5 分钟');
  assert.equal(FMT.waitText(3590), '59 分钟');
  assert.equal(FMT.waitText(3600), '1 小时');
  assert.equal(FMT.waitText(86400), '1 天');
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: false,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1594,
      snapLive: true,
      syncedAt: 1590,
    }),
    { headline: '正在等待模型回应', waitSub: '已静默 9 分钟，仍未收到首包', stuck: true },
  );

  // 3. boot 缓存态（snapLive=false）不做基于旧时间戳的静默或同步延迟提醒
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: false,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1600,
      snapLive: false,
      syncedAt: 1000,
    }),
    { headline: '正在等待模型回应', waitSub: '', stuck: false },
  );

  // 4. 正在停止优先级最高，不叠加静默或延迟提醒
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: true,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: false,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1600,
      snapLive: true,
      syncedAt: 1000,
    }),
    { headline: '正在停…', waitSub: '', stuck: false },
  );

  // 5. 已有步骤在跑时保留步骤标题，不误报“仍未收到首包”
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '执行命令：pytest -q',
      note: null,
      phase: '',
      hasOutput: true,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1400,
      snapLive: true,
      syncedAt: 1398,
    }),
    { headline: '执行命令：pytest -q', waitSub: '', stuck: false },
  );

  // 6. 已收到首包或已有步骤但此刻无进行中工具步时显示“模型思考或生成回复中”，不误报“仍未收到首包”
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: true,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1594,
      snapLive: true,
      syncedAt: 1590,
    }),
    { headline: '模型思考或生成回复中', waitSub: '', stuck: false },
  );

  // 7. 任务已进入终态（done / stopped / failed / waiting）永不误报等待模型或未收到首包
  for (const status of ['done', 'stopped', 'failed', 'waiting']) {
    assert.deepEqual(
      TT.liveCardPresentation({
        stopping: false,
        stepHeadline: '',
        note: null,
        phase: '',
        hasOutput: false,
        startedAt: 1000,
        lastActivityAt: 1000,
        now: 1600,
        snapLive: true,
        syncedAt: 1595,
        turnStatus: status,
      }),
      { headline: '', waitSub: '', stuck: false },
      `终态 ${status} 不得误报未收到首包`,
    );
  }
});

test('hasLiveTurnOutput 统一入口覆盖有步骤数无正文、真实首包已到无正文、匹配 job_id 进度与纯等待态', () => {
  const baseTurn = {
    status: 'running',
    job_id: '23506',
    started_at: 1000,
    body: '',
    steps: [],
  };

  // 纯等待态（无首包、无步骤、无进展、无用量）→ false
  assert.equal(TT.hasLiveTurnOutput({ turn: baseTurn }), false);

  // 真实 TaskMonitor 在首包前会写 last_activity（“在等模型回复”/“更新了进度”），不得被当成已有输出，5 分钟仍应告警
  for (const preFirstWords of ['在等模型回复', '更新了进度']) {
    const monitorProg = { job_id: 23506, last_activity: preFirstWords, last_activity_at: 1004, maybe_stuck: false };
    assert.equal(TT.hasLiveTurnOutput({ turn: baseTurn, progress: monitorProg }), false, `${preFirstWords} 不得误判为已有输出`);
    assert.deepEqual(
      TT.liveCardPresentation({
        stopping: false,
        stepHeadline: '',
        note: null,
        phase: '',
        hasOutput: TT.hasLiveTurnOutput({ turn: baseTurn, progress: monitorProg }),
        startedAt: 1000,
        lastActivityAt: TT.latestLiveActivityAt({ turn: baseTurn, progress: monitorProg }),
        now: 1304,
        snapLive: true,
        syncedAt: 1300,
        turnStatus: 'running',
      }),
      { headline: '正在等待模型回应', waitSub: '已静默 5 分钟，仍未收到首包', stuck: true },
    );
  }

  // 场景 A：有步骤数（total_steps / steps_count / has_steps）但无正文与步骤明细 → true
  assert.equal(TT.hasLiveTurnOutput({ turn: { ...baseTurn, total_steps: 49 } }), true);
  assert.equal(TT.hasLiveTurnOutput({ turn: { ...baseTurn, steps_count: 12 } }), true);
  assert.equal(TT.hasLiveTurnOutput({ turn: { ...baseTurn, has_steps: true } }), true);

  // 场景 B：真实 first_output 已到但正文未下发（第 18 秒出首包后的长思考/生成段）→ true
  assert.equal(TT.hasLiveTurnOutput({ turn: { ...baseTurn, first_output: 1018 } }), true);
  assert.equal(TT.hasLiveTurnOutput({ turn: baseTurn, progress: { job_id: 23506, first_output: 1018 } }), true);
  assert.equal(TT.hasLiveTurnOutput({ turn: baseTurn, running: { step_label: '', step_kind: '', plan_done: 0, plan_total: 0, started_at: 1000, job_id: '23506', first_output: 1018 } }), true);

  // 场景 C：匹配 job_id 的运行进度与 running 摘要 → true，并驱动 liveCardPresentation 展示真实阶段或步骤
  const alignedProg = TT.resolveTurnLiveProgress(baseTurn, { job_id: 23506, phase: '生成画板脚本', last_activity_at: 1560 });
  assert.ok(alignedProg);
  assert.equal(TT.hasLiveTurnOutput({ turn: baseTurn, progress: alignedProg }), true);
  const pres = TT.liveCardPresentation({
    stopping: false,
    stepHeadline: '',
    note: null,
    phase: alignedProg.phase,
    hasOutput: TT.hasLiveTurnOutput({ turn: baseTurn, progress: alignedProg }),
    startedAt: 1000,
    lastActivityAt: TT.latestLiveActivityAt({ turn: baseTurn, progress: alignedProg }),
    now: 1594,
    snapLive: true,
    syncedAt: 1590,
    turnStatus: 'running',
  });
  assert.deepEqual(pres, { headline: '生成画板脚本', waitSub: '', stuck: false });

  // 场景 D：LivePill 仅持有 topic.running（当前无 running 步骤，但 has_steps/has_output 为 true）→ true，不误报未收到首包
  const pillHasOutput = TT.hasLiveTurnOutput({
    progress: { job_id: 23506, first_output: 1018, has_steps: true, last_activity_at: 1560 },
    running: { step_label: '', step_kind: '', plan_done: 0, plan_total: 0, started_at: 1000, job_id: '23506', has_steps: true, has_output: true },
  });
  assert.equal(pillHasOutput, true);
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: pillHasOutput,
      startedAt: 1000,
      lastActivityAt: 1560,
      now: 1594,
      snapLive: true,
      syncedAt: 1590,
    }),
    { headline: '模型思考或生成回复中', waitSub: '', stuck: false },
  );
});

test('收紧空 job_id 与跨轮进度匹配：空 job_id、显式 null 与过期旧进度均不串到新一轮', () => {
  const oldProgress = { job_id: 19167, phase: '上一轮阶段', first_output: 1010, has_steps: true, last_activity_at: 1050 };
  const oldRunning = { step_label: '上一轮步骤', step_kind: 'command', plan_done: 1, plan_total: 2, started_at: 1000, job_id: '19167', has_steps: true };

  // 1. 新轮空 job_id / null / 非法字符串一律拒接快照 progress 与 running
  for (const emptyJobId of ['', null, undefined, 'fallback-key', '0']) {
    const turn = { job_id: emptyJobId, stopping: false, started_at: 2000 };
    assert.equal(TT.resolveTurnLiveProgress(turn, oldProgress), undefined, `turn.job_id=${String(emptyJobId)} 不得串用旧 progress`);
    assert.equal(TT.resolveTurnLiveProgress(turn, { phase: '无 job_id 的旧进度' }), undefined, `turn.job_id=${String(emptyJobId)} 不得串用无 job_id 进度`);
    assert.equal(TT.resolveTurnLiveRunning(turn, oldRunning), undefined, `turn.job_id=${String(emptyJobId)} 不得串用旧 running`);
  }

  // 2. 快照显式 job_id=null 或与新轮不一致时丢弃
  const newTurn = { job_id: '23507', stopping: false, started_at: 2000 };
  assert.equal(TT.resolveTurnLiveProgress(newTurn, oldProgress), undefined);
  assert.equal(TT.resolveTurnLiveProgress(newTurn, { job_id: null, phase: '脏进度' }), undefined);
  assert.equal(TT.resolveTurnLiveRunning(newTurn, oldRunning), undefined);
  assert.equal(TT.resolveTurnLiveRunning(newTurn, { ...oldRunning, job_id: null }), undefined);

  // 3. 缺 progress.job_id 的旧版快照，若活动/首包时刻早于新轮启动 >10s 也拒接；running.started_at 偏差 >15s 也拒接
  assert.equal(TT.resolveTurnLiveProgress(newTurn, { phase: '旧轮残余', last_activity_at: 1950 }), undefined);
  assert.equal(TT.resolveTurnLiveProgress(newTurn, { phase: '旧轮首包', first_output: 1920 }), undefined);
  assert.equal(
    TT.resolveTurnLiveRunning(newTurn, { step_label: '旧步骤', step_kind: 'read', plan_done: 0, plan_total: 0, started_at: 1900 }),
    undefined,
  );

  // 4. 两侧 job_id 一致时正常命中
  const matched = TT.resolveTurnLiveProgress(newTurn, { job_id: 23507, phase: '当前轮次', first_output: 2015, has_steps: true });
  assert.equal(matched?.phase, '当前轮次');
  assert.equal(matched?.first_output, 2015);
  assert.equal(TT.resolveTurnLiveRunning(newTurn, { ...oldRunning, job_id: '23507', started_at: 2000 })?.step_label, '上一轮步骤');
});

test('快照同步停滞（syncedAt 或 snapshotUpdatedAt 超 3 分钟）显示状态同步延迟，不再累加“仍未收到首包”', () => {
  // 2026-12-22 21:41:00 CST = 1797946860；最后同步于 21:31:00 CST（10 分钟前）
  const now = 1797946860;
  const lastSyncSec = now - 600;
  const lastSyncIso = new Date(lastSyncSec * 1000).toISOString();

  const delay = TT.resolveSnapshotSyncDelay({ snapLive: true, syncedAt: lastSyncIso, snapshotUpdatedAt: now * 1000, now });
  assert.equal(delay.delayed, true);
  assert.match(delay.text, /^状态同步延迟，最后更新于 \d{2}:\d{2}$/u);

  // 1. 即使前端还没拿到首包（hasOutput=false），同步延迟时也不得误报“仍未收到首包”或变橙卡住
  const resNoOutput = TT.liveCardPresentation({
    stopping: false,
    stepHeadline: '',
    note: null,
    phase: '',
    hasOutput: false,
    startedAt: lastSyncSec,
    lastActivityAt: lastSyncSec,
    now,
    snapLive: true,
    syncedAt: lastSyncIso,
    snapshotUpdatedAt: now * 1000,
  });
  assert.equal(resNoOutput.headline, '正在等待模型回应');
  assert.match(resNoOutput.waitSub, /^状态同步延迟，最后更新于 \d{2}:\d{2}$/u);
  assert.doesNotMatch(resNoOutput.waitSub, /仍未收到首包/u);
  assert.equal(resNoOutput.stuck, false);

  // 2. 浏览器自身拉取快照停滞（snapshotUpdatedAt 6 分钟前）同样报同步延迟，且压制基于旧时间戳算出的可能卡住告警
  const staleFetchMs = (now - 360) * 1000;
  const resStaleFetch = TT.liveCardPresentation({
    stopping: false,
    stepHeadline: '',
    note: { text: '40 分钟没有动静，可能卡住了', stuck: true },
    phase: '',
    hasOutput: true,
    startedAt: lastSyncSec,
    lastActivityAt: lastSyncSec,
    now,
    snapLive: true,
    syncedAt: new Date((now - 10) * 1000).toISOString(),
    snapshotUpdatedAt: staleFetchMs,
  });
  assert.equal(resStaleFetch.headline, '模型思考或生成回复中');
  assert.match(resStaleFetch.waitSub, /^状态同步延迟，最后更新于 \d{2}:\d{2}$/u);
  assert.equal(resStaleFetch.stuck, false);
});

test('服务端 turnView / runningNow / progressOf 白名单透传 first_output、last_activity_at、has_steps 并过滤脏值', () => {
  const tv = turnView({
    key: 't:2',
    seq: 2,
    role: 'agent',
    status: 'running',
    body: '',
    data: {
      job_id: 23506,
      started_at: 1000,
      first_output: 1018,
      last_activity_at: 1560,
      has_steps: true,
      total_steps: 49,
    },
  });
  assert.equal(tv.first_output, 1018);
  assert.equal(tv.last_activity_at, 1560);
  assert.equal(tv.has_steps, true);
  assert.equal(tv.total_steps, 49);

  const dirtyTv = turnView({
    key: 't:3',
    seq: 3,
    role: 'agent',
    status: 'running',
    body: '',
    data: { first_output: -1, last_activity_at: 0, has_steps: 'yes' },
  });
  assert.equal(dirtyTv.first_output, undefined);
  assert.equal(dirtyTv.last_activity_at, undefined);
  assert.equal(dirtyTv.has_steps, undefined);

  // runningNow 在 steps=[]（此刻没有 status=running 的步骤）时仍保留 has_steps / has_output / first_output / job_id
  const rn = runningNow({
    job_id: '23506',
    started_at: 1000,
    first_output: 1018,
    last_activity_at: 1560,
    has_steps: true,
    has_output: true,
    steps: [],
    plan: [],
  });
  assert.equal(rn.step_label, '');
  assert.equal(rn.job_id, '23506');
  assert.equal(rn.first_output, 1018);
  assert.equal(rn.last_activity_at, 1560);
  assert.equal(rn.has_steps, true);
  assert.equal(rn.has_output, true);

  const pg = progressOf({ job_id: 23506, first_output: 1018, last_activity_at: 1560, has_steps: true });
  assert.deepEqual(pg, { job_id: 23506, first_output: 1018, last_activity_at: 1560, has_steps: true });
  assert.deepEqual(progressOf({ first_output: 0, has_steps: false, phase: 'x' }), { phase: 'x' });
});

test('三入口（chatTurn / ActRow / ConvBits）统一走 hasLiveTurnOutput 与 liveCardPresentation，禁止未对齐回退与私写 hasOutput', () => {
  const ct = readCv('chatTurn.tsx');
  const act = readCv('ActRow.tsx');
  const bits = readCv('ConvBits.tsx');
  for (const [name, src] of [['chatTurn.tsx', ct], ['ActRow.tsx', act], ['ConvBits.tsx', bits]]) {
    assert.match(src, /hasLiveTurnOutput\(/u, `${name} 须通过统一公共函数 hasLiveTurnOutput 判断是否已有输出`);
    assert.match(src, /latestLiveActivityAt\(/u, `${name} 须通过统一公共函数 latestLiveActivityAt 取活动时刻`);
    assert.match(src, /liveCardPresentation\(/u, `${name} 须通过统一公共函数 liveCardPresentation 推导文案`);
    assert.match(src, /useSyncedAt\(/u, `${name} 须透传同步时刻 syncedAt 以识别同步延迟`);
    assert.match(src, /useSnapshotUpdatedAt\(/u, `${name} 须透传拉取时刻 snapshotUpdatedAt 以识别快照停滞`);
  }
  assert.match(ct, /resolveTurnLiveRunning\(/u, 'chatTurn 须按 job_id 对齐 liveTopic.running');
  assert.match(act, /resolveTurnLiveRunning\(/u, 'ActRow 须按 job_id 对齐 liveTopic.running');
  assert.doesNotMatch(act, /turnProgress\?\.phase\s*\?\?\s*liveTopic\?\.progress\?\.phase/u, 'ActRow 不得在 job_id 失配后回落到未对齐的 liveTopic.progress.phase');
  assert.doesNotMatch(act, /turnProgress\?\.last_activity_at\s*\?\?\s*liveTopic\?\.progress\?\.last_activity_at/u, 'ActRow 不得回落到未对齐的 liveTopic.progress.last_activity_at');
  assert.doesNotMatch(bits, /hasOutput:\s*Boolean\(stepLabel\)/u, 'LivePill 不得只按 stepLabel 猜是否已有输出');
  assert.match(bits, /liveEtaDisplay\(alignedProgress,\s*\{ live, running: true \}\)/u, 'LivePill 预计耗时须使用按 job_id 对齐后的 alignedProgress');
});

test('运行中三角色默认一致展开最近 3 章，不再因 brief 压缩为 1 章', () => {
  const chs = Array.from({ length: 10 }, (_, i) => ({
    id: `c${i}`,
    at: 1000 + i * 10,
    text: `第 ${i + 1} 章进展`,
    steps: [],
    toolSec: 0,
    slowestSec: 0,
    hasRunning: false,
    hasSlow: false,
    hasFailed: false,
  }));
  const normal = PS.sliceChapters(chs, { live: true, brief: false, expandedEarlier: false, slowOnly: false });
  const briefMode = PS.sliceChapters(chs, { live: true, brief: true, expandedEarlier: false, slowOnly: false });
  assert.equal(normal.shown.length, 3);
  assert.equal(briefMode.shown.length, 3, '负责人与管家运行中应与普通话题一致展开最近 3 章');
  const wf = readCv('Waterfall.tsx');
  assert.doesNotMatch(wf, /brief\s*\?\s*1\s*:\s*3/u, 'Waterfall.tsx 不得按 brief 把运行中默认章节数压回 1');
});

test('底栏 LivePill 不在过程卡不可见时过早隐藏，且 useFeedScroll 识别所有运行中轮次', () => {
  // 只要 live-process-card 不在视口内（含贴底未挂出、房间有未读上翻、历史回看上翻），LivePill 都应显示
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'none', liveCardVisible: false }), true);
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'unread', liveCardVisible: false }), true);
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'latest', liveCardVisible: false }), true);
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: false, stage: 'none', liveCardVisible: false }), true);
  // 仅当过程卡确实在视口内可见时才隐藏 LivePill 防重复挤压
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'none', liveCardVisible: true }), false);
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'latest', liveCardVisible: true }), false);

  const scrollSrc = readCv('useFeedScroll.ts');
  assert.match(scrollSrc, /useState<boolean>\(false\)/u);
  assert.doesNotMatch(scrollSrc, /const \[liveCardSeen, setLiveCardSeen\] = useState<boolean>\(true\)/u, 'liveCardSeen 初始值不得为 true');
  assert.match(scrollSrc, /t\.status === 'running'/u, 'hasLiveCardHint 须覆盖所有运行中轮次而非仅检查 lastTurn 有步骤/正文');
});

test('chatTurn 彻底消除首包前 ••• 在做… 退化分支，并在瘦身停止轮保留模型与记忆入口', () => {
  const ct = readCv('chatTurn.tsx');
  assert.doesNotMatch(ct, /className="typing"/u, '运行中轮次不得再退化为裸 typing 占位');
  assert.match(ct, /const hasLiveCard: boolean = live;/u, '运行中轮次一律挂载轻量 ProcessStream 顶栏');
  assert.match(ct, /liveCardPresentation\(/u, 'chatTurn 须使用统一首包等待与静默提醒推导');
  assert.match(ct, /data-testid="stopped-slim-turn"/u);
  assert.match(ct, /TurnRuntimeMeta/u, '瘦身停止轮须保留 ran_with 与 memory 查看入口');
  assert.match(ct, /stopped-slim-meta/u);
});

test('ActRow 补齐负责人无声唤醒轮展开后的过程流/模型/用量与房间运行中子话题行 1s 秒表', () => {
  const act = readCv('ActRow.tsx');
  const wakeIdx = act.indexOf("if (item.actKind === 'wake')");
  const relayIdx = act.indexOf("if (item.actKind === 'relay' || item.actKind === 'lead_auto')");
  assert.ok(wakeIdx > 0 && relayIdx > wakeIdx);
  const wakeSection = act.slice(wakeIdx, relayIdx);
  assert.match(wakeSection, /<ProcessStream/u, '无声唤醒轮展开后须接入 ProcessStream');
  assert.match(wakeSection, /<TurnFigures/u, '无声唤醒轮展开后须展示 token/速度/上下文用量');
  assert.match(wakeSection, /lead-wake-meta/u, '无声唤醒轮展开后须展示模型配置与耗时摘要');

  assert.match(act, /useTick\(isRowRunning \? 1000 : 0\)/u, 'ActRow 仅对运行中子话题/负责人行开启 1s 秒表');
  const relaySection = act.slice(relayIdx);
  assert.match(relaySection, /data-testid="act-live-elapsed"/u, '房间运行中子话题行须实时显示每秒计时');
  assert.match(relaySection, /liveHeadline=\{liveMeta\?\.headline\}/u, '运行中子话题展开过程流须传实时阶段标题');
});
