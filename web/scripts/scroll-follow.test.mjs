// 对话区跟随到底的防回归检查（T603：在做的话题持续刷新时，滚轮往上滑失败）。跑：npm run test:scroll
// 模拟一个滚动区：在做的一轮每次刷新多出一段内容，跟随时程序拉到底；你在中间往上滚，断言不被拉回、总览不被程序的滚动收起。
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as F from '../client/src/cv/scrollFollow.ts';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');

/** 一个滚动区，照 Conversation.tsx 的接法驱动 scrollFollow：浏览器的滚动事件是异步的，这里在每次改 top 后立刻派发 */
class Feed {
  constructor({ height, client, follow = true }) {
    this.height = height;
    this.client = client;
    this.top = follow ? Math.max(0, height - client) : 0;
    this.s = F.start(follow, this.top);
    this.userAt = -1e9;
    this.now = 0;
    this.overview = 'expanded';
  }
  get m() { return { top: this.top, height: this.height, client: this.client }; }
  get distance() { return F.distance(this.m); }
  apply(step) {
    this.s = step.s;
    if (step.overview) this.overview = step.overview === 'compact' ? 'compact' : 'expanded';
  }
  setTop(v) {
    const t = Math.max(0, Math.min(v, this.height - this.client));
    const changed = t !== this.top;
    this.top = t;
    return changed;
  }
  fire() { this.apply(F.scrolled(this.s, this.m, this.now - this.userAt < 800)); }
  /** 在做的一轮刷新：内容变长，跟随时程序拉到底（Conversation.tsx 的 pull） */
  grow(by) {
    this.now += 2000;
    this.height += by;
    if (!this.s.follow) return;
    const before = this.top;
    if (this.setTop(this.height)) {
      this.s = F.pulled(this.s, before, this.top);
      this.fire();
    }
  }
  /** 滚轮：先有 wheel 事件（intent），浏览器再分几帧平滑滚过去，每帧一个滚动事件；中途可能插进一次刷新 */
  wheel(dy, { frames = 4, refreshAt = -1, refreshBy = 40 } = {}) {
    this.now += 16;
    this.userAt = this.now;
    this.apply(F.intent(this.s, dy < 0 ? 'up' : 'down', this.m));
    for (let i = 0; i < frames; i += 1) {
      this.now += 16;
      if (i === refreshAt) this.grow(refreshBy), (this.userAt = this.now);
      if (this.setTop(this.top + dy / frames)) this.fire();
    }
  }
  /** 拖滚动条：没有 wheel 事件，只有按下和一串滚动事件 */
  drag(to) {
    this.now += 16;
    this.userAt = this.now;
    const step = (to - this.top) / 5;
    for (let i = 0; i < 5; i += 1) {
      this.now += 16;
      this.userAt = this.now;
      if (this.setTop(this.top + step)) this.fire();
    }
  }
}

test('在做的话题持续刷新时往上滚：位置不被拉回，出现「回到最新」', () => {
  const f = new Feed({ height: 2400, client: 500 });
  for (let i = 0; i < 3; i += 1) f.grow(60);
  assert.equal(f.distance, 0, '跟随时新内容贴底');
  // 一格滚轮只有 60px，还在 NEAR_BOTTOM 里：旧代码这里仍算“在底部”，下一次刷新就拉回去
  f.wheel(-60, { refreshAt: 1 });
  const top = f.top;
  assert.equal(f.s.follow, false, '往上滚马上停止跟随');
  for (let i = 0; i < 10; i += 1) f.grow(80);
  assert.equal(f.top, top, '持续刷新不改你的位置');
  assert.ok(F.showLatest(f.s, f.m), '离开底部有「回到最新」');
});

test('往下滚回底部附近恢复跟随', () => {
  const f = new Feed({ height: 2400, client: 500 });
  f.wheel(-400);
  f.grow(100);
  assert.equal(f.s.follow, false);
  f.wheel(f.distance - 30);
  assert.ok(f.distance < F.NEAR_BOTTOM);
  assert.equal(f.s.follow, true, '回到底部附近恢复跟随');
  f.grow(100);
  assert.equal(f.distance, 0, '恢复后新内容又贴底');
  assert.equal(F.showLatest(f.s, f.m), false);
});

test('拖滚动条往上：停止跟随；拖回底：恢复', () => {
  const f = new Feed({ height: 3000, client: 600 });
  f.drag(1000);
  assert.equal(f.s.follow, false);
  f.grow(200);
  assert.equal(f.top, 1000);
  f.drag(f.height - f.client);
  assert.equal(f.s.follow, true);
});

test('跟随拉到底不算你往下滚：总览不被收起（T603 的根因）', () => {
  // 内容只比滚动区高一点：总览一收起，滚动区就滚不动了
  const f = new Feed({ height: 487, client: 456 });
  f.top = 0;
  f.s = F.start(true, 0);
  f.userAt = f.now; // 你刚动过滚轮
  f.grow(40); // 刷新，程序拉到底（71px）
  assert.equal(f.overview, 'expanded', '程序的滚动不能收起总览');
  assert.equal(f.s.downBy, 0);
});

test('总览收起后滚动区滚不动了，往上滚仍能展开', () => {
  const f = new Feed({ height: 600, client: 600 });
  f.overview = 'compact';
  f.wheel(-100); // 滚不动，没有滚动事件
  assert.equal(f.overview, 'expanded');
});

test('你往下滚才收起总览，滚回顶上展开', () => {
  const f = new Feed({ height: 3000, client: 500, follow: false });
  f.wheel(200);
  assert.equal(f.overview, 'compact');
  f.wheel(-300);
  assert.equal(f.top, 0);
  assert.equal(f.overview, 'expanded');
});

test('内容只多出一点时不收起总览（收起后滚不动会被夹回顶上又展开，来回跳）', () => {
  const f = new Feed({ height: 487, client: 316, follow: false });
  f.wheel(171);
  assert.equal(f.distance, 0);
  assert.equal(f.overview, 'expanded');
});

test('点「回到最新」：平滑滚动途中不断跟随，到了继续贴底', () => {
  const f = new Feed({ height: 3000, client: 500 });
  f.wheel(-1500);
  assert.equal(f.s.follow, false);
  f.s = F.home(f.s);
  const to = f.height - f.client;
  for (let i = 1; i <= 6; i += 1) {
    f.now += 50;
    if (f.setTop(f.top + (to - f.top) / (7 - i))) f.fire(); // 不是你的输入
    assert.equal(f.s.follow, true, `平滑滚动第 ${i} 帧仍在跟随`);
  }
  f.grow(100);
  assert.equal(f.distance, 0);
  // 途中你又往上滚：打断
  f.wheel(-300);
  f.s = F.home(f.s);
  f.wheel(-100);
  assert.equal(f.s.follow, false);
  assert.equal(f.s.homing, false);
});

test('到底了还往下滚：恢复跟随（不会再有滚动事件）', () => {
  const f = new Feed({ height: 3000, client: 500 });
  f.wheel(-30);
  assert.equal(f.s.follow, false);
  f.wheel(30);
  assert.equal(f.distance, 0);
  f.wheel(100);
  assert.equal(f.s.follow, true);
});

test('点开一轮让内容变长：不在底部附近就停止跟随', () => {
  const f = new Feed({ height: 2000, client: 500 });
  f.height += 900; // 点开第 1 轮
  f.s = F.clickedResize(f.s, f.m);
  assert.equal(f.s.follow, false);
  f.grow(100);
  assert.notEqual(f.distance, 0);
});

test('Conversation.tsx 接法：用 scrollFollow，不再自己按 800ms 窗口判断收起，也没有旧的 atBottom', () => {
  // 滚动跟随的那段搬进了 useFeedScroll.ts（T1171），两份一起读
  const src = ['Conversation.tsx', 'useFeedScroll.ts'].map((f) => readFileSync(join(CV, f), 'utf8')).join('\n');
  assert.match(src, /from '\.\/scrollFollow'/u);
  assert.doesNotMatch(src, /atBottom/u);
  assert.match(src, /F\.pulled\(/u, '程序拉到底要记进 ownTop');
  assert.match(src, /onWheel=\{onWheel\}/u);
  assert.match(src, /回到最新/u);
  // 全站：别处不能再写“设 scrollTop 到 scrollHeight”的自动贴底
  for (const name of ['TopicPage.tsx', 'ButlerPage.tsx', 'ProjectPage.tsx', 'Timeline.tsx', 'Waterfall.tsx', 'TopicOverview.tsx']) {
    assert.doesNotMatch(readFileSync(join(CV, name), 'utf8'), /scrollTop\s*=\s*[^=;]*scrollHeight/u, `${name} 自己贴底`);
  }
});

test('键盘方向', () => {
  assert.equal(F.keyDir('PageUp'), 'up');
  assert.equal(F.keyDir(' ', true), 'up');
  assert.equal(F.keyDir(' '), 'down');
  assert.equal(F.keyDir('a'), null);
});

test('专项负责人待答顶部单行跳转条（U5）：仅在底部问题卡已挂载且滚出可视区时显示', () => {
  assert.equal(F.shouldShowAskJump({ isLeadRoom: true, hasAsking: true, hold: false, mounted: true, questionVisible: true }), false);
  assert.equal(F.shouldShowAskJump({ isLeadRoom: true, hasAsking: true, hold: false, mounted: true, questionVisible: false }), true);
  assert.equal(F.shouldShowAskJump({ isLeadRoom: false, hasAsking: true, hold: false, mounted: true, questionVisible: false }), false);
  assert.equal(F.shouldShowAskJump({ isLeadRoom: true, hasAsking: false, hold: false, mounted: true, questionVisible: false }), false);
  assert.equal(F.shouldShowAskJump({ isLeadRoom: true, hasAsking: true, hold: true, mounted: true, questionVisible: false }), false);
  assert.equal(F.shouldShowAskJump({ isLeadRoom: true, hasAsking: true, hold: false, mounted: false, questionVisible: false }), false);
});

test('问题卡露在可视区里（哪怕只露上沿一截）不画「回到最新」：窄屏话题页按钮会压住问题卡上沿', () => {
  const view = { top: 52, bottom: 660 };
  assert.equal(F.questionInView(null, view), false, '没有问题卡照旧');
  assert.equal(F.questionInView({ top: 640, bottom: 980 }, view), true, '只露出上沿 20px');
  assert.equal(F.questionInView({ top: 100, bottom: 500 }, view), true, '整块在可视区里');
  assert.equal(F.questionInView({ top: -400, bottom: 300 }, view), true, '长问题卡，看着中间一段');
  assert.equal(F.questionInView({ top: 700, bottom: 1000 }, view), false, '还在可视区下面：按钮照常，浮在别的对话上');
  assert.equal(F.questionInView({ top: 660, bottom: 1000 }, view), false, '上沿正好贴着可视区底边不算露出');
  assert.equal(F.questionInView({ top: -300, bottom: 52 }, view), false, '已经滚到上面去了');
  const conv = readFileSync(join(CV, 'useFeedScroll.ts'), 'utf8');
  assert.match(conv, /setAskSeen\(F\.questionInView\(panel \? panel\.getBoundingClientRect\(\) : null, el\.getBoundingClientRect\(\)\)\)/u);
  assert.match(readFileSync(join(CV, 'Conversation.tsx'), 'utf8'), /\{askSeen \|\| queueEditing \? null : stage === 'unread' \?/u, '两种浮动按钮（回到最新、N 条未读）在问题卡可见或排队编辑时都让开');
});

test('运行中过程卡仍在可视区时不重复弹出底部运行提示胶囊，仅在未出轮次或上翻离场后显示', () => {
  const view = { top: 46, bottom: 760 };
  assert.equal(F.liveCardInView(null, view), false);
  assert.equal(F.liveCardInView({ top: 120, bottom: 680 }, view), true, '过程卡完全在可视区内');
  assert.equal(F.liveCardInView({ top: -120, bottom: 520 }, view), true, '微上滑时过程卡仍在视口中');
  assert.equal(F.liveCardInView({ top: 760, bottom: 1100 }, view), false, '上翻历史后过程卡已完全滚到视口下方');
  assert.equal(F.liveCardInView({ top: -600, bottom: 46 }, view), false, '滚出视口上方');

  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'latest', liveCardVisible: true }), false, '微微上滑、过程卡就在眼前时不重复弹出 LivePill');
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'latest', liveCardVisible: false }), true, '上翻看远历史把过程卡滚出视口后显示 LivePill');
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: false, stage: 'none', liveCardVisible: false }), true, '尚未同步出运行轮次时显示 LivePill');
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'none', liveCardVisible: true }), false, '过程卡就在可视区内时不重复弹出 LivePill');
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'none', liveCardVisible: false }), true, '贴底但过程卡未挂出或不在视口内时保留 LivePill 兜底');
  assert.equal(F.shouldShowLivePill({ hasRunningTurn: true, stage: 'unread', liveCardVisible: false }), true, '未读阶段只要过程卡不可见也保留 LivePill 兜底');

  const scrollSrc = readFileSync(join(CV, 'useFeedScroll.ts'), 'utf8');
  assert.match(scrollSrc, /querySelector<HTMLElement>\('\[data-testid="live-process-card"\]'\)/u);
  assert.match(scrollSrc, /setLiveCardSeen\(F\.liveCardInView\(/u);
  assert.match(readFileSync(join(CV, 'Conversation.tsx'), 'utf8'), /shouldShowLivePill\(\{/u);
});

test('长待答问题卡首屏对齐顶部锚点，短问题卡维持原有滚底体验', () => {
  // 手机长问题卡：滚到底部时题干被推到 -230px（视口上方），须对齐问题卡顶部并保留安全间距
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 133, panelHeight: 897, scrollHeight: 1094, clientHeight: 731 }),
    121,
    '长问题卡高度超过视口时返回顶部锚点减去安全顶距',
  );
  // 问题卡本身就在对话最顶部：不出现负 scrollTop
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 6, panelHeight: 880, scrollHeight: 920, clientHeight: 731 }),
    0,
    '贴顶的长问题卡夹紧到 0',
  );
  // 卡片高度接近视口、滚底后顶部只剩 4px（小于默认安全间距 12px）：同样顶对齐
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 204, panelHeight: 720, scrollHeight: 931, clientHeight: 731 }),
    192,
  );
  // 短问题卡：滚到底部后顶部仍在视口内 190px 处，返回 null 维持滚底
  assert.equal(
    F.tallQuestionLandingTop({ panelTop: 294, panelHeight: 477, scrollHeight: 835, clientHeight: 731 }),
    null,
    '短问题卡维持原有滚底',
  );
  // 空容器或未挂载面板直接返回 null
  assert.equal(F.tallQuestionLandingTop({ panelTop: 100, panelHeight: 0, scrollHeight: 800, clientHeight: 731 }), null);
  assert.equal(F.tallQuestionLandingTop({ panelTop: 100, panelHeight: 500, scrollHeight: 800, clientHeight: 0 }), null);

  const scrollSrc = readFileSync(join(CV, 'useFeedScroll.ts'), 'utf8');
  assert.match(scrollSrc, /F\.tallQuestionLandingTop\(/u, 'useFeedScroll 须调用 tallQuestionLandingTop 处理长问题卡首屏对齐');
  assert.match(scrollSrc, /isOpenQuestion\(question\)/u, '仅对待答状态问题卡触发首屏顶对齐');
});
