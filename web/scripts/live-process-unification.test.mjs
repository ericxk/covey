// 三角色运行中过程卡底线、首包前等待态与静默提醒、运行中三角色统一展开 3 章、LivePill 显隐，
// 以及负责人无声唤醒轮展开详情、房间子话题 1s 秒表和瘦身停止轮模型/记忆入口回归测试。
// 跑：node --import ./scripts/alias.mjs --test scripts/live-process-unification.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as TT from '../client/src/cv/topicText.ts';
import * as PS from '../client/src/cv/processStream.ts';
import * as F from '../client/src/cv/scrollFollow.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (name) => readFileSync(join(CV, name), 'utf8');

test('首包前等待态与静默超 3 分钟提醒：实时态提示等待回应与静默时长，缓存态/停止态/有输出态不误报', () => {
  assert.equal(typeof TT.liveCardPresentation, 'function', 'topicText.ts 须导出统一纯函数 liveCardPresentation');

  // 1. 首包前 45 秒（0 步骤、0 进展、0 用量）：显示等待模型回应，不标卡住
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
    }),
    { headline: '正在等待模型回应', waitSub: '', stuck: false },
  );

  // 2. 首包前静默满 3 分钟（293 秒）：保留等待提示 + 柔和静默提醒 + stuck=true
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
    }),
    { headline: '正在等待模型回应', waitSub: '已静默 5 分钟，仍未收到首包', stuck: true },
  );

  // 3. boot 缓存态（snapLive=false）不做基于旧时间戳的静默提醒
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
    }),
    { headline: '正在等待模型回应', waitSub: '', stuck: false },
  );

  // 4. 正在停止优先级最高，不叠加静默提醒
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
    }),
    { headline: '执行命令：pytest -q', waitSub: '', stuck: false },
  );

  // 6. 已有进展/用量但无工具步时显示“正在做”，不误报“仍未收到首包”
  assert.deepEqual(
    TT.liveCardPresentation({
      stopping: false,
      stepHeadline: '',
      note: null,
      phase: '',
      hasOutput: true,
      startedAt: 1000,
      lastActivityAt: 1000,
      now: 1400,
      snapLive: true,
    }),
    { headline: '正在做', waitSub: '', stuck: false },
  );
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
