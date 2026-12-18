// 手机暖石纸感两标签大厅、二级纯净全屏会话与 16px 两行无字纯图标输入栏回归单测。
// 跑：npm run test:mobile-v3
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  buildMobileLobby,
  computeMobileBoardCounts,
  formatTopicRulesSub,
  partitionLobbyFeed,
  resolveMobileProjectsEmptyState,
  shortModelLabel,
} from '../client/src/cv/mobileLobby.ts';
import { TOPIC_COLORS } from '../client/src/cv/look.gen.ts';
import { asks } from '../client/src/cv/projectData.ts';
import { hidePhoneTabs, motionOf } from '../client/src/cv/pageMotion.ts';
import { ANSWER_FAILURE_TOAST_OPTIONS, buildStaleToastOptions, MOBILE_TOAST_TOP_OFFSET, resolveToasterOffsets } from '../client/src/cv/toastConfig.ts';
import { resolvePhoneBootRoute } from '../client/src/cv/workTabs.ts';
import { applySideStoppedRetire, sideView } from '../client/src/cv/sideTree.ts';
import postcss from 'postcss';

const CV = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src', 'cv');
const readCv = (rel) => readFileSync(join(CV, rel), 'utf8');

function listCvCss(dir) {
  const out = [];
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = join(dir, entry.name);
    if (entry.isDirectory()) out.push(...listCvCss(full));
    else if (entry.name.endsWith('.css')) out.push(relative(CV, full));
  }
  return out.sort();
}

const NOW = 1_760_000_000;

function sampleSnap() {
  return {
    synced_at: new Date(NOW * 1000).toISOString(),
    butler_key: 'butler-1',
    projects: [
      { key: 'p-live', title: '产品打磨', status: '进行中', avatar: 'fox', updated_at: NOW - 120, lead_key: 'lead-live' },
      { key: 'p-ended', title: '历史专项', status: '做完', avatar: 'owl', updated_at: NOW - 9000, lead_key: 'lead-ended' },
    ],
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: NOW - 60, latest: '你好，我在听' },
      { key: 'lead-live', kind: 'lead', number: null, project_key: 'p-live', title: '产品打磨 · 负责人', tone: 'running', updated_at: NOW - 30, latest: '正在排查进度', running: { step_label: '核对', step_kind: 'tool', plan_done: 2, plan_total: 5, started_at: NOW - 90 } },
      { key: 'lead-ended', kind: 'lead', number: null, project_key: 'p-ended', title: '历史专项 · 负责人', tone: 'done', updated_at: NOW - 9000, latest: '全部交付完毕' },
      { key: 't-pin-wait', kind: 'topic', number: 1566, project_key: 'p-live', title: '落地手机两标签大厅', tone: 'waiting', pinned_at: NOW - 500, updated_at: NOW - 100, latest: '等你拍板方案' },
      { key: 't-stop', kind: 'topic', number: 1560, project_key: 'p-live', title: '修复构建分层异常', tone: 'stopped', board: 'stopped', latest_status: 'failed', updated_at: NOW - 200, latest: '构建中断' },
      { key: 't-stuck', kind: 'topic', number: 1559, project_key: 'p-live', title: '长任务耗时检查', tone: 'stuck', state: '可能卡住', updated_at: NOW - 300, progress: { maybe_stuck: true, last_activity_at: NOW - 3600 }, running: { step_label: '等待日志', step_kind: 'tool', plan_done: 1, plan_total: 4, started_at: NOW - 3700 } },
      { key: 't-res', kind: 'topic', number: 1558, project_key: 'p-live', title: '输入栏快停撤回', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 250, latest: '已通过全部检查' },
      { key: 't-run', kind: 'topic', number: 1561, project_key: 'p-live', title: '分屏焦点修复', tone: 'running', updated_at: NOW - 80, latest: '正在跑单测', running: { step_label: '跑单测', step_kind: 'tool', plan_done: 3, plan_total: 6, started_at: NOW - 120 } },
      { key: 't-grp', kind: 'topic', number: 1500, title: '群里同步需求', tone: 'idle', updated_at: NOW - 400, chat: { key: 'c-grp', name: '前端组', space: 'internal' } },
    ],
    questions: [
      { key: 'q-1', topic_key: 't-pin-wait', token: 'tok-1', state: 'open', questions: [{ id: 'a', question: '确认暖石方案？', options: [{ label: '确认（推荐）' }, { label: '再议' }] }] },
    ],
  };
}

test('computeMobileBoardCounts 与 buildMobileLobby：全端计数 100% 自洽，置顶在全部流内严格去重，已结束专项归入折叠区', () => {
  const snap = sampleSnap();
  const counts = computeMobileBoardCounts(snap, NOW, true);
  assert.equal(counts.waitingCount, 1);
  assert.equal(counts.stoppedCount, 1);
  assert.equal(counts.stuckCount, 1);
  assert.equal(counts.stoppedAndStuckCount, 2);
  assert.equal(counts.actTotal, 3);
  assert.equal(counts.unreadResults, 1);
  assert.equal(counts.runningCount, 2);
  assert.equal(counts.lobbyUnread, 1, '消息角标只计与看板互斥的未读新结果，不再重复计入等你/停住项');

  // 冷启缓存态（live=false）不误报 stuck
  const bootCounts = computeMobileBoardCounts(snap, NOW, false);
  assert.equal(bootCounts.stuckCount, 0);
  assert.equal(bootCounts.actTotal, 2);
  assert.equal(bootCounts.lobbyUnread, 1);

  // 「全部」筛选：置顶话题 t-pin-wait 只出现在 pinned，绝不在 feed 重复出现
  const allView = buildMobileLobby(snap, NOW, true, 'all');
  assert.deepEqual(allView.pinned.map((x) => x.key), ['t-pin-wait']);
  assert.ok(!allView.feed.some((x) => x.topic?.key === 't-pin-wait'), '置顶项不得在下方会话流重复出现');
  assert.equal(allView.feed[0]?.kind, 'butler', '管家固定在流首');
  assert.equal(allView.feed[0]?.avatar, 'butler');
  assert.ok(allView.feed.some((x) => x.kind === 'project' && x.project?.key === 'p-live' && x.avatar === 'fox'));
  assert.deepEqual(allView.earlierProjects.map((x) => x.project?.key), ['p-ended']);
  assert.equal(allView.groups.length, 1);
  assert.equal(allView.groups[0]?.name, '前端组');

  // 「要处理」「在做」「有结果」筛选精准命中
  const waitView = buildMobileLobby(snap, NOW, true, 'waiting');
  assert.ok(waitView.feed.some((x) => x.topic?.key === 't-pin-wait'), '筛选视图下置顶的待处理话题正常出现');
  const resView = buildMobileLobby(snap, NOW, true, 'result');
  assert.ok(resView.feed.some((x) => x.topic?.key === 't-res'));
});

test('shortModelLabel：压缩长模型名为短模型签且不丢关键版本', () => {
  assert.equal(shortModelLabel('Claude Opus 4.5'), 'Opus 4.5');
  assert.equal(shortModelLabel('Antigravity · Gemini 3.1 Pro'), 'Gemini 3.1 Pro');
  assert.equal(shortModelLabel('gpt-5.2-codex'), 'GPT-5.2');
  assert.equal(shortModelLabel(''), '模型');
});

test('冷启落页与两标签层级：默认停留首页 /，/lobby 兼容跳 /，仅 / 与 /projects 显底栏，专项内三段子页签无动效', () => {
  assert.equal(resolvePhoneBootRoute('/', '', '', null), null);
  assert.equal(resolvePhoneBootRoute('/lobby', '', '', null), '/');
  assert.equal(resolvePhoneBootRoute('/lobby', '?f=waiting', '', null), '/?f=waiting');
  assert.equal(resolvePhoneBootRoute('/topics/t1', '', '', null), null);
  assert.equal(hidePhoneTabs('/'), false);
  assert.equal(hidePhoneTabs('/projects'), false);
  assert.equal(hidePhoneTabs('/lobby'), false);
  for (const p of ['/butler', '/topics/t1', '/projects/p1', '/projects/p1/topics', '/settings', '/new', '/search']) {
    assert.equal(hidePhoneTabs(p), true, p);
    assert.equal(motionOf('/', p, false, true), 'push', p);
    assert.equal(motionOf(p, '/', false, true), 'back', p);
  }
  assert.equal(motionOf('/', '/projects', false, true), 'none');
  assert.equal(motionOf('/projects', '/', false, true), 'none');
  assert.equal(motionOf('/projects/p1/topics', '/projects/p1', false, true), 'none');
  assert.equal(motionOf('/projects/p1', '/projects/p1/brief', false, true), 'none');
  assert.equal(motionOf('/projects/p1', '/projects/p1/memory', false, true), 'push');
  assert.equal(motionOf('/settings/config', '/settings', false, true), 'back');
});

test('手机输入栏与二级页关键边界：负责人零 @、16px 两行无字纯图标、44px 触控热区、已结束只读条与水印局部避让', () => {
  const comp = readCv('Composer.tsx');
  assert.match(comp, /const allowMention: boolean = Boolean\(route\?\.onTrigger\);/u, '@ 按钮由 route.onTrigger 严格门控');
  assert.match(comp, /allowMention \? \(\s*<button[^>]*data-testid="btn-mention"/u, '负责人无 route.onTrigger 时不露 @ 按钮');
  assert.match(comp, /data-testid="mobile-composer-row1"/u);
  assert.match(comp, /data-testid="mobile-composer-bar"/u);
  assert.match(comp, /data-testid="composer-stop-recall-btn"/u, '手机保留快停撤回纯图标按钮');

  const convRoute = readCv('useConvRoute.tsx');
  assert.match(convRoute, /const fixedLead: string = room\?\.lead\?\.key \?\? '';/u, '负责人页固定交给 room.lead');
  assert.match(convRoute, /const canPick: boolean = room \? !fixedLead :/u, '负责人页不提供 @ 路由触发');

  const convCss = readCv('m/conversation.css');
  assert.match(convCss, /\.cv\.m\.has-plat-badge \.mcomp \.mcomp-row2\s*\{[^}]*padding-right:\s*var\(--wm-clear\)/u, '托管水印仅在次行右端统一走 --wm-clear 避让');
  assert.match(convCss, /\.cv\.m \.stopped-slim-toggle,\s*\.cv\.m \.stopped-resend,\s*\.cv\.m \.um-fail-btn\s*\{[^}]*min-height:\s*var\(--hit\)/u, '已停止瘦身行与失败恢复按钮在手机端保 44px 热区');
  assert.match(convCss, /\.cv\.m \.qb-bubble\s*\{[^}]*border-left:\s*2px dashed var\(--accent-t\)/u, '排队气泡改左虚线无四边套框');

  const v4Css = readCv('m/mobile-v4.css');
  assert.match(v4Css, /\.cv\.m \.app\s*\{[^}]*flex-direction:\s*column/u, '手机 .app 须为纵排，防止底栏挤占主区右侧');
  assert.match(v4Css, /\.cv\.m\.light\s*\{[^}]*-webkit-font-smoothing:\s*auto/u, '浅色模式关闭 antialiased 防发虚');
  assert.match(v4Css, /\.cv\.m \.m-tab-badge\s*\{[^}]*background:\s*var\(--badge-wait-bg\);[^}]*color:\s*var\(--badge-wait-fg\)/u, '角标采用高对比度令牌');
  assert.match(v4Css, /\.cv\.m\.has-plat-badge \.m-tabbar\s*\{[^}]*padding-right:\s*var\(--wm-clear\)/u, '两标签底栏局部避让水印');
  assert.match(v4Css, /\.cv\.m\.has-plat-badge \.pj-ended-bar \.pj-ended-acts\s*\{[^}]*padding-right:\s*var\(--wm-clear\)/u, '已结束专项只读条局部避让水印');
  assert.match(v4Css, /\.cv\.m\.kb-open \.mtop\.m-hdr-conv\s*\{[^}]*height:\s*var\(--hit\)/u, '键盘态二级页头收矮至 44px');
  const shellTsx = readCv('Shell.tsx');
  assert.match(shellTsx, /useEffect\(\(\) => \{\s*if \(desktop \|\| initDesktop\.current \|\| phoneBootDone\) return;[\s\S]*resolvePhoneBootRoute\(/u, '手机冷启重定向必须在 useEffect 执行，避免早于 BrowserRouter 注册 history.listen');
});

test('整理建议回流待处理（1A）与「有结果」精准筛选（#25）：全端口径一致且角标严格对齐列表条数', () => {
  const snap = sampleSnap();
  // 给等待、停住、卡住话题都标 unseen: true，核验「有结果」绝不把它们混进来
  for (const t of snap.topics) {
    if (t.key === 't-pin-wait' || t.key === 't-stop' || t.key === 't-stuck') t.unseen = true;
  }
  const tidy = {
    proposals: [
      { id: 'tp-1', state: 'open', headline: '归并 3 个同类话题进产品打磨', detail: '建议归并', action: 'merge' },
      { id: 'tp-2', state: 'open', headline: '把历史杂项收进归档', detail: '建议归档', action: 'archive' },
      { id: 'tp-3', state: 'applied', headline: '已处理的旧建议', detail: '不计入待处理', action: 'archive' },
    ],
  };

  const counts = computeMobileBoardCounts(snap, NOW, true, tidy);
  assert.equal(counts.proposals.length, 2);
  assert.equal(counts.waitingCount, 3, '等你回复(1) + 整理建议(2) = 3');
  assert.equal(counts.actTotal, 5, '待处理总数应包含整理建议');
  assert.equal(counts.lobbyUnread, 1, '消息角标严格去重：只计 1 条未读结果，不把看板里的等你/停住/整理建议重复算进来');

  const askRes = asks(snap, NOW, tidy);
  assert.equal(askRes.proposals.length, 2, '侧栏/看板共用 asks() 必须同步计入整理建议');

  // 核验「有结果」只留已完成结果项，不混入等待/停住/卡住项，且三档角标与实际列表长度严格一致
  const resView = buildMobileLobby(snap, NOW, true, 'result', undefined, tidy);
  assert.deepEqual(resView.feed.map((x) => x.key), ['topic:t-res'], '有结果筛选绝不混入 waiting/stopped/stuck');
  assert.equal(resView.filterCounts.result, resView.feed.length);

  const waitView = buildMobileLobby(snap, NOW, true, 'waiting', undefined, tidy);
  assert.equal(waitView.filterCounts.waiting, waitView.feed.length);
  assert.equal(waitView.filterCounts.waiting, counts.actTotal, '「要处理」标签和顶上、底栏「看板」同一个数');
  assert.deepEqual(waitView.feed.filter((x) => x.kind === 'proposal').map((x) => [x.key, x.to]), [['proposal:tp-1', '/'], ['proposal:tp-2', '/']], '整理建议在「要处理」里各一行，点进看板');

  const runView = buildMobileLobby(snap, NOW, true, 'running', undefined, tidy);
  assert.equal(runView.filterCounts.running, runView.feed.length);
});

test('手机两标签去重（首页 + 专项）与统一首页 / 子话题页结构守卫', () => {
  // 1. 仅有 1 件等你处理且无未读新结果：首页挂 1，互斥未读结果为 0
  const onlyWaitSnap = {
    synced_at: new Date(NOW * 1000).toISOString(),
    butler_key: 'butler-1',
    projects: [
      { key: 'p-live', title: '当前专项', status: '在做', avatar: 'fox', updated_at: NOW - 100, lead_key: 'lead-live' },
      { key: 'p-done', title: '已做完专项', status: '做完', avatar: 'owl', updated_at: NOW - 5000, lead_key: 'lead-done' },
      { key: 'p-folded', title: '已收起专项', status: '收起', avatar: 'cat', updated_at: NOW - 6000, lead_key: 'lead-folded' },
      { key: 'p-cancelled', title: '已取消专项', status: '已取消', avatar: 'bear', updated_at: NOW - 7000, lead_key: 'lead-cancelled' },
      { key: 'p-stopped', title: '手动停用专项', status: '停住', status_reason: '主人停止', avatar: 'deer', updated_at: NOW - 8000, lead_key: 'lead-stopped' },
    ],
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: NOW - 50, latest: '在听' },
      { key: 'lead-live', kind: 'lead', number: null, project_key: 'p-live', title: '当前专项 · 负责人', tone: 'running', updated_at: NOW - 60, latest: '推进中' },
      { key: 't-wait-only', kind: 'topic', number: 1627, project_key: 'p-live', title: '等你拍板项', tone: 'waiting', unseen: true, updated_at: NOW - 30, latest: '请确认' },
    ],
    questions: [
      { key: 'q-only', topic_key: 't-wait-only', token: 'tok-only', state: 'open', questions: [{ id: 'a', question: '确认？', options: [{ label: '确认（推荐）' }] }] },
    ],
  };
  const dedup = computeMobileBoardCounts(onlyWaitSnap, NOW, true);
  assert.equal(dedup.actTotal, 1);
  assert.equal(dedup.unreadResults, 0);
  assert.equal(dedup.lobbyUnread, 0, '仅有待处理事项时互斥未读新结果数必须为 0');

  // 2. 全部 4 类历史状态（做完/收起/已取消/主人停止）完整归入 earlierProjects 且文案准确
  const allView = buildMobileLobby(onlyWaitSnap, NOW, true, 'all');
  assert.deepEqual(
    allView.earlierProjects.map((x) => [x.project?.key, x.word]),
    [
      ['p-done', '做完'],
      ['p-folded', '收起'],
      ['p-cancelled', '已取消'],
      ['p-stopped', '已停止'],
    ],
  );
  assert.equal(allView.recentTopics.length, 0, '已在待处理里的话题不在首页最近对话重复出现');
  assert.equal(allView.butlerItem?.to, '/butler');
  assert.equal(allView.activityItem?.to, '/activity');

  // 3. 对齐电脑端层级的新手机首页、两标签底栏、离线槽与子话题/专项页关键结构守卫
  const lobbySrc = readCv('MobileLobbyPage.tsx');
  assert.match(lobbySrc, /data-screen="mobile-home"/u);
  assert.match(lobbySrc, /data-testid="home-rail-btn"/u, '运行状态收敛为顶栏按需图标按钮');
  assert.doesNotMatch(lobbySrc, /data-testid="mobile-home-quick-strip"/u, '去掉首页外露快捷条');
  assert.doesNotMatch(lobbySrc, /data-testid="home-running-section"/u, '首页默认视图不再外露大块「在做」卡片区');
  assert.doesNotMatch(lobbySrc, /view\.recentTopics/u, '首页不再平铺全量 recentTopics 历史墙');
  assert.match(lobbySrc, /data-testid="home-projects-section"/u, '首页按电脑端层级展示活跃专项树');
  assert.match(lobbySrc, /data-testid="home-butler-section"/u, '首页在专项下方展示管家与独立话题树');
  assert.match(lobbySrc, /data-testid="home-archive-section"/u, '群聊/历史专项/全部动态/全部话题收进底部折叠归档区');
  assert.ok(
    lobbySrc.indexOf('data-testid="lobby-pinned"') < lobbySrc.indexOf('data-testid="home-projects-section"')
      && lobbySrc.indexOf('data-testid="home-projects-section"') < lobbySrc.indexOf('data-testid="home-butler-section"')
      && lobbySrc.indexOf('data-testid="home-butler-section"') < lobbySrc.indexOf('data-testid="home-archive-section"'),
    '手机首页顺序须为：置顶 → 专项 → 管家 → 更多归档',
  );
  assert.match(lobbySrc, /<MobileOfflineSlot \/>/u);
  assert.doesNotMatch(lobbySrc, /ThemeToggle/u, '手机首页顶栏不保留 ThemeToggle');
  assert.doesNotMatch(lobbySrc, /lobby-go-board/u, '统一首页去掉黄色「去看板」横幅');
  assert.match(lobbySrc, /ref=\{scrollRef\}[^>]*data-testid="mobile-lobby-scroll"/u, '首页滚动容器须绑定 scrollRef');
  assert.match(lobbySrc, /if \(scrollRef\.current\) scrollRef\.current\.scrollTop = 0;/u, '切筛选标签时须将列表容器 scrollTop 归零');
  assert.match(lobbySrc, /useEffect\(\(\) => \{\s*if \(scrollRef\.current\) scrollRef\.current\.scrollTop = 0;\s*\},\s*\[filter\]\)/u, '路由参数 filter 变更时须复位滚动条');

  const treeSrc = readCv('MobileTreeGroup.tsx');
  assert.match(treeSrc, /to=\{base\}[\s\S]{0,120}data-testid=\{`projects-card-head-\$\{p\.key\}`\}/u, '点专项卡头直达负责人对话 /projects/:key，不落进话题列表');
  assert.doesNotMatch(treeSrc, /to=\{`\$\{base\}\/topics`\}[\s\S]{0,120}projects-card-head-/u, '专项卡头绝不再跳 /projects/:key/topics');
  assert.match(treeSrc, /to="\/butler"[\s\S]{0,120}data-testid="projects-butler-chat-link"/u, '点管家头直达 /butler 对话');
  assert.match(treeSrc, /to=\{`\/topics\/\$\{encodeURIComponent\(topic\.key\)\}`\}/u, '点任意子话题直达 /topics/:key 对话');
  assert.match(treeSrc, /selectGroupTopics\(\{/u, '手机树形分组复用电脑端 selectGroupTopics 折叠上限');

  const projPageSrc = readCv('ProjectPage.tsx');
  assert.ok(
    projPageSrc.indexOf('data-testid="project-subtab-chat"') < projPageSrc.indexOf('data-testid="project-subtab-topics"')
      && projPageSrc.indexOf('data-testid="project-subtab-topics"') < projPageSrc.indexOf('data-testid="project-subtab-brief"'),
    '手机专项详情三段栏须为对话优先：负责人 | 话题 | 简报',
  );

  const tabSrc = readCv('TabBar.tsx');
  assert.match(tabSrc, /label="首页"/u);
  assert.match(tabSrc, /label="专项"/u);
  assert.match(tabSrc, /badgeTone="wait"/u);
  assert.doesNotMatch(tabSrc, /badgeTone="unread"/u, '「专项」Tab 不挂重复角标，仅「首页」保留唯一待处理角标');

  const topicSrc = readCv('TopicPage.tsx');
  assert.match(topicSrc, /data-testid="mobile-proj-topics-jump"/u, '子话题顶栏展开须提供「同专项话题」胶囊');
  assert.match(topicSrc, /data-testid="mobile-proj-jump"/u, '子话题顶栏展开须提供「专项负责人」胶囊');
  assert.ok(
    topicSrc.indexOf('data-testid="mobile-proj-jump"') < topicSrc.indexOf('data-testid="mobile-proj-topics-jump"'),
    '子话题展开区须把「专项负责人」排在「同专项话题」之前',
  );
  assert.match(topicSrc, /const mobileBackFallback: string = t\.project_key \? `\/projects\/\$\{encodeURIComponent\(t\.project_key\)\}` : '\/';/u, '子话题直达外链返回兜底直进专项负责人对话而非话题列表');
  assert.match(topicSrc, /data-testid="topic-more-move-open"/u, '子话题 ⋯ 抽屉专项归属收进二级选择器');
  assert.match(topicSrc, /useV43TopicEntries\(topicKey, !desktop\)/u, '手机端进入子话题页即拉取话题规矩以保 ⋯ 角标计数');
});

function stuckChildSnap() {
  // 线上截图的样子：负责人上一轮早已做完，名下一个话题可能卡住；另一个专项的负责人和两个话题在做
  const running = (started) => ({ step_label: '跑单测', step_kind: 'tool', plan_done: 1, plan_total: 3, started_at: started });
  return {
    synced_at: new Date(NOW * 1000).toISOString(),
    butler_key: 'butler-1',
    projects: [
      { key: 'p-plugin', title: '插件与多端接入', status: '进行中', avatar: 'dog', updated_at: NOW - 30, lead_key: 'lead-plugin' },
      { key: 'p-ux', title: '产品体验优化', status: '进行中', avatar: 'cat', updated_at: NOW - 20, lead_key: 'lead-ux' },
    ],
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: NOW - 900, latest: '在听' },
      { key: 'lead-plugin', kind: 'lead', number: null, project_key: 'p-plugin', title: '插件与多端接入 · 负责人', tone: 'done', state: '做完', updated_at: NOW - 600, latest: '负责人调度：已核对上一轮结论与报告' },
      { key: 'lead-ux', kind: 'lead', number: null, project_key: 'p-ux', title: '产品体验优化 · 负责人', tone: 'running', updated_at: NOW - 20, latest: '正在派活', running: running(NOW - 60) },
      { key: 't-stuck', kind: 'topic', number: 1867, project_key: 'p-plugin', title: '线上实测验收', tone: 'stuck', state: '可能卡住', updated_at: NOW - 10, progress: { maybe_stuck: true, last_activity_at: NOW - 6000 }, running: running(NOW - 9000) },
      { key: 't-run-a', kind: 'topic', number: 1869, project_key: 'p-ux', title: '产物刷新急修', tone: 'running', updated_at: NOW - 15, running: running(NOW - 300) },
      { key: 't-run-b', kind: 'topic', number: 1871, project_key: 'p-ux', title: '卡住误显排查', tone: 'running', updated_at: NOW - 12, running: running(NOW - 200) },
    ],
    questions: [],
  };
}

test('专项行只代表负责人和专项自己：子话题卡住或在做不让筛选标签多算一遍，三处数字一致', () => {
  const snap = stuckChildSnap();
  const counts = computeMobileBoardCounts(snap, NOW, true);
  assert.equal(counts.actTotal, 1, '要处理只有那个可能卡住的话题');
  assert.equal(counts.runningCount, 3, '在做：负责人 1 个 + 话题 2 个');
  for (const f of ['all', 'waiting', 'running', 'result']) {
    const v = buildMobileLobby(snap, NOW, true, f);
    assert.deepEqual(
      v.filterCounts,
      { waiting: counts.actTotal, running: counts.runningCount, result: counts.unreadResults },
      `${f}：筛选标签和顶上副标题、底栏「首页」同一个数`,
    );
  }
  const wait = buildMobileLobby(snap, NOW, true, 'waiting');
  assert.deepEqual(wait.feed.map((x) => x.key), ['topic:t-stuck'], '专项行不再因为子话题卡住也进「要处理」');
  const run = buildMobileLobby(snap, NOW, true, 'running');
  assert.deepEqual(run.feed.map((x) => x.key).sort(), ['project:p-ux', 'topic:t-run-a', 'topic:t-run-b'], '在做：负责人在做的专项行和在做的话题，各一行');
});

test('专项胶囊来自子话题的异常时，预览点名是哪个话题，不配负责人已结束的旧摘要', () => {
  const snap = stuckChildSnap();
  const row = buildMobileLobby(snap, NOW, true, 'all').feed.find((x) => x.key === 'project:p-plugin');
  assert.equal(row?.tone, 'stuck');
  assert.equal(row?.preview, 'T1867 可能卡住 · 线上实测验收');

  snap.topics.push({ key: 't-stuck-2', kind: 'topic', number: 1868, project_key: 'p-plugin', title: '另一个卡住的', tone: 'stuck', state: '可能卡住', updated_at: NOW - 8, progress: { maybe_stuck: true, last_activity_at: NOW - 6000 }, running: { step_label: '等', step_kind: 'tool', plan_done: 0, plan_total: 1, started_at: NOW - 9000 } });
  const two = buildMobileLobby(snap, NOW, true, 'all').feed.find((x) => x.key === 'project:p-plugin');
  assert.equal(two?.preview, 'T1868、T1867 可能卡住');

  // 负责人自己在等你：胶囊说的是负责人，预览照旧是负责人的话
  snap.topics.find((t) => t.key === 'lead-plugin').tone = 'waiting';
  snap.questions.push({ key: 'q-lead', topic_key: 'lead-plugin', token: 'tok-lead', state: 'open', questions: [{ id: 'a', question: '先修哪个？', options: [{ label: 'A（推荐）' }] }] });
  const leadAsks = buildMobileLobby(snap, NOW, true, 'all').feed.find((x) => x.key === 'project:p-plugin');
  assert.equal(leadAsks?.tone, 'waiting');
  assert.equal(leadAsks?.preview, '负责人调度：已核对上一轮结论与报告');
  const wait = buildMobileLobby(snap, NOW, true, 'waiting');
  assert.ok(wait.feed.some((x) => x.key === 'project:p-plugin'), '负责人有题在等时专项行进「要处理」');
  assert.equal(wait.filterCounts.waiting, wait.feed.length);
});

test('手机通知条避让详情页顶部控件与新版提示可关闭配置', () => {
  const phoneOffsets = resolveToasterOffsets(false);
  assert.equal(phoneOffsets.position, 'top-center');
  assert.equal(phoneOffsets.offset.top, MOBILE_TOAST_TOP_OFFSET);
  assert.equal(phoneOffsets.mobileOffset.top, 'calc(var(--sa-t) + 8px)', '手机通知条贴近顶部安全区，避免向下遮挡详情页开关与更多按钮');

  const desktopOffsets = resolveToasterOffsets(true);
  assert.equal(desktopOffsets.position, 'bottom-center');
  assert.equal(desktopOffsets.offset.bottom, 136);
  assert.equal(desktopOffsets.offset.top, 64, '桌面顶部通知条需留出页头高度，供答题失败条顶部居中展示');
  assert.equal(ANSWER_FAILURE_TOAST_OPTIONS.position, 'top-center', '答题失败提示条改放顶部居中，避免压住底部问题卡提交按钮');
  const sendOpSrc = readCv('sendOp.ts');
  assert.match(sendOpSrc, /ANSWER_FAILURE_TOAST_OPTIONS/u, 'sendOp 答题失败提示必须使用顶部居中配置');

  let reloaded = 0;
  let dismissed = 0;
  const staleOpts = buildStaleToastOptions(() => { reloaded += 1; }, () => { dismissed += 1; });
  assert.equal(staleOpts.closeButton, true, '旧版提示条必须提供关闭按钮');
  assert.equal(staleOpts.action.label, '现在刷新');
  assert.equal(staleOpts.cancel.label, '稍后');
  staleOpts.action.onClick();
  staleOpts.cancel.onClick();
  assert.equal(reloaded, 1);
  assert.equal(dismissed, 1);
});

test('tokens.css 与 shadcn 中性 --accent 零冲突（#21）：骨架屏保持暖石中性灰不发蓝', () => {
  // shadcn 名字的基础色并进了 tokens.css（core/tokens.py 生成）：--accent 只在那两块里、是中性灰，工作台 .cv 的令牌块不覆写它
  const tokensRoot = postcss.parse(readCv('tokens.css'));
  const shadcnAccent = {};
  tokensRoot.walkDecls('--accent', (d) => {
    shadcnAccent[(d.parent?.selector ?? '').replace(/\s+/gu, ' ')] = d.value.trim();
  });
  assert.deepEqual(shadcnAccent, { ':root': '#292B30', 'html[data-theme="light"], .cv.light': '#EAECEF' }, 'shadcn --accent 深浅都是方案 A v2 中性灰，.cv 的块不覆写它，防止 Skeleton 与排版代码块变蓝');
  const themeRoot = postcss.parse(readFileSync(join(CV, '..', 'tailwind-theme.css'), 'utf8'));
  const themeAccent = [];
  themeRoot.walkDecls('--accent', (d) => themeAccent.push(d.value));
  assert.deepEqual(themeAccent, [], 'tailwind-theme.css 不再另存一份色板');

  const cssFiles = listCvCss(CV);
  assert.ok(cssFiles.length > 0, '应扫描到 cv 目录下的样式表');
  for (const rel of cssFiles) {
    const css = readCv(rel);
    assert.doesNotMatch(css, /var\(\s*--accent\s*(?:,|\))/u, `${rel} 应使用 var(--accent-t) 而非中性灰 var(--accent)`);
  }
});

test('手机话题 12 色无框柔底彩字、双端用户气泡与底部输入区对比度及看板耗时不截断守卫', () => {
  // 1. 手机端所有 T 号渲染位置统一接入 TopicBadge / --ui-tid-* 降饱和轻彩令牌，不再写死灰字 .m-tcode
  for (const rel of ['MobileLobbyPage.tsx', 'Board.tsx', 'TopicPage.tsx', 'OwnerSendCard.tsx', 'BgCommandBits.tsx']) {
    const tsx = readCv(rel);
    assert.doesNotMatch(tsx, /className="m-tcode[^"]*">T\{/u, `${rel} 不得继续用无色 .m-tcode 渲染 T 号`);
  }
  const lobbyTsx = readCv('MobileLobbyPage.tsx');
  assert.match(lobbyTsx, /topicTidStyle\(item\.number\)|TopicBadge/u, '手机消息大厅话题项必须接入降饱和轻彩 T 号令牌');

  // 2. 核验方案 A v2 12 色降饱和轻彩令牌（--ui-tid-*-bg/fg）与双端用户气泡在亮暗双色下全过 WCAG AA >= 4.5:1
  const hexRgb = (hex) => {
    const m = /^#([0-9a-fA-F]{6})$/u.exec(hex.trim());
    assert.ok(m, `期望 6 位十六进制颜色，实际为 ${hex}`);
    return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16));
  };
  const lum = (rgb) => {
    const ch = (v) => {
      const n = v / 255;
      return n <= 0.03928 ? n / 12.92 : ((n + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * ch(rgb[0]) + 0.7152 * ch(rgb[1]) + 0.0722 * ch(rgb[2]);
  };
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };

  const tokensRoot = postcss.parse(readCv('tokens.css'));
  const dark = {};
  const light = {};
  tokensRoot.walkRules((rule) => {
    if (rule.selector === '.cv') rule.walkDecls((d) => { dark[d.prop] = d.value.trim(); });
    if (rule.selector === '.cv.light') rule.walkDecls((d) => { light[d.prop] = d.value.trim(); });
  });

  for (let i = 0; i < TOPIC_COLORS.length; i += 1) {
    const rLight = ratio(hexRgb(light[`--ui-tid-${i}-fg`]), hexRgb(light[`--ui-tid-${i}-bg`]));
    assert.ok(rLight >= 4.5, `浅色轻彩 T 号 #${i} 对比度仅 ${rLight.toFixed(2)} < 4.5`);
    const rDark = ratio(hexRgb(dark[`--ui-tid-${i}-fg`]), hexRgb(dark[`--ui-tid-${i}-bg`]));
    assert.ok(rDark >= 4.5, `深色轻彩 T 号 #${i} 对比度仅 ${rDark.toFixed(2)} < 4.5`);
  }

  // 3. 方案 A v2 柔灰无框用户气泡（--owner-bubble / --room-um-bg / --d-um-bg）与底部输入区对比度全过 AA
  for (const [label, tk] of [['深色', dark], ['浅色', light]]) {
    for (const k of ['--owner-bubble', '--room-um-bg', '--d-um-bg']) {
      const rgb = hexRgb(tk[k]);
      for (const fgKey of ['--ink', '--t2', '--t3', '--accent-t', '--fail']) {
        const cr = ratio(hexRgb(tk[fgKey]), rgb);
        assert.ok(cr >= 4.5, `${label} ${k} 上 ${fgKey} 对比度仅 ${cr.toFixed(2)} < 4.5`);
      }
    }
    assert.ok(tk['--dock-shadow'] && tk['--mcomp-bg'] && tk['--mcomp-btn-bg'] && tk['--d-dock-bg'] && tk['--d-um-line'], `${label} 缺少输入区/气泡层次令牌`);
    assert.ok(ratio(hexRgb(tk['--ink']), hexRgb(tk['--mcomp-bg'])) >= 12, `${label} 手机输入卡正文对比度不足`);
  }

  // 4. 话题页与房间用户气泡双端统一读语义令牌，且保留失败红边；手机输入区为托盘 + 卡片双层分界
  const convC = readCv('conversation-c.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(convC, /\.cv\s+\.conv\s+\.feed\s+\.um\s*\{[^}]*background:\s*var\(--owner-bubble\)/u, '普通话题页用户气泡必须读 --owner-bubble');
  assert.match(convC, /\.cv:not\(\.m\)\s+\.conv\.conv-room\s+\.feed\s+\.um,\s*\.cv:not\(\.m\)\s+\.conv\.conv-topic\s+\.feed\s+\.um\s*\{[^}]*background:\s*var\(--d-um-bg\)/u, '桌面房间与话题页用户气泡须共用 --d-um-bg');

  const mConv = readCv('m/conversation.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(mConv, /\.cv\.m\s+\.mdock\s*\{[^}]*border-top:\s*1px solid var\(--hairline-strong\)[^}]*background:\s*var\(--bg-tabbar\)[^}]*box-shadow:\s*var\(--dock-shadow\)/u, '手机 .mdock 应带暖石托盘底色、加强顶线与轻阴影');
  assert.match(mConv, /\.cv\.m\s+\.mcomp\s*\{[^}]*border:\s*1px solid var\(--hairline-strong\)[^}]*border-radius:\s*var\(--r-lg\)[^}]*background:\s*var\(--mcomp-bg\)/u, '手机 .mcomp 应呈现清晰圆角输入卡片');

  // 5. 手机看板「在做」右侧步数与用时禁止被压缩截断
  const bsCss = readCv('m/board-settings.css').replace(/\/\*[\s\S]*?\*\//gu, '');
  assert.match(bsCss, /\.cv\.m\s+\.nb-mrs\s*\{[^}]*flex:\s*1\s+1\s+0%/u, '手机看板「在做」左侧步骤说明应让出空间优先省略');
  assert.match(bsCss, /\.cv\.m\s+\.nb-mrp\s*\{[^}]*flex:\s*0\s+0\s+auto/u, '手机看板「在做」右侧步数与耗时必须 flex: 0 0 auto 防止截断');

  // 6. 手机 /new 居中输入框不吃右下角妙搭水印 108px 右边距
  assert.match(
    mConv,
    /\.cv\.m\.has-plat-badge\s+\.lx-newbox\s+\.mcomp\s+\.mcomp-row2\s*\{[^}]*padding-right:\s*0/u,
    '手机 /new 中部输入框不与底部水印重叠，须清零 108px 右边距',
  );
  assert.match(
    mConv,
    /\.cv\.m\.kb-open\s+\.lx-newbox\s+\.mdock\s*\{[^}]*padding:\s*0/u,
    '手机 /new 键盘态下中部输入底座不套用贴底栏额外 padding',
  );
});

test('手机消息页三层分层：要处理拆待拍板/报错停住，有结果拆已生效可用/排队上线中并保留阶段与非实测提示，四态与未读计数不变', () => {
  const snap = {
    synced_at: new Date(NOW * 1000).toISOString(),
    butler_key: 'butler-1',
    projects: [
      { key: 'p-live', title: '产品体验', status: '在做', avatar: 'fox', updated_at: NOW - 100, lead_topic_key: 'lead-live' },
      { key: 'p-halt', title: '暂停专项', status: '停住', status_reason: '连续 3 次构建超限', avatar: 'owl', updated_at: NOW - 90, lead_topic_key: 'lead-halt' },
    ],
    topics: [
      { key: 'butler-1', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: NOW - 60, latest: '在听' },
      { key: 'lead-live', kind: 'lead', number: null, project_key: 'p-live', title: '产品体验 · 负责人', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 40, latest: '子话题已提交' },
      { key: 'lead-halt', kind: 'lead', number: null, project_key: 'p-halt', title: '暂停专项 · 负责人', tone: 'idle', updated_at: NOW - 95, latest: '已停住' },
      { key: 't-wait', kind: 'topic', number: 2010, project_key: 'p-live', title: '确认配色方向', tone: 'waiting', updated_at: NOW - 50, latest: '请拍板', delivery_state: { layer: 'decide', label: '待拍板', kind: 'doc' } },
      { key: 't-stop', kind: 'topic', number: 2011, project_key: 'p-live', title: '修复发布报错', tone: 'stopped', board: 'stopped', latest_status: 'failed', updated_at: NOW - 70, latest: '报错停住', delivery_state: { layer: 'error', label: '报错停住', kind: 'doc' } },
      { key: 't-live-doc', kind: 'topic', number: 2012, project_key: null, title: '竞品调研报告', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 80, latest: '报告已写好', delivery_state: { layer: 'live', label: '已生效可用', kind: 'doc' } },
      { key: 't-live-claimed', kind: 'topic', number: 2013, project_key: null, title: '远端服务升级', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 85, latest: '已部署到远端', delivery_state: { layer: 'live', label: '已生效可用', kind: 'code', stage: 'claimed', phase: '已部署', measured: false } },
      { key: 't-ship-held', kind: 'topic', number: 2014, project_key: null, title: '自动上线卡住', tone: 'result', state: '做完', board: 'result', unseen: true, updated_at: NOW - 88, latest: '已合主干', delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'held', phase: '自动上线暂停', measured: true, held: true } },
      { key: 't-proj-ship', kind: 'topic', number: 2015, project_key: 'p-live', title: '专项子话题在审批', tone: 'done', state: '做完', board: 'result', unseen: false, updated_at: NOW - 45, latest: '网页待审批', delivery_state: { layer: 'shipping', label: '排队上线中', kind: 'code', stage: 'bridge_live', phase: '网页待审批', measured: true } },
    ],
    questions: [
      { key: 'q-wait', topic_key: 't-wait', token: 'tok-w', state: 'open', questions: [{ id: 'a', question: '确认吗？', options: [{ label: '确认（推荐）' }] }] },
    ],
  };
  const tidy = { proposals: [{ id: 'pr-1', state: 'open', headline: '归并 2 个旧话题', detail: '', action: 'merge' }] };

  const waitView = buildMobileLobby(snap, NOW, true, 'waiting', undefined, tidy);
  assert.equal(waitView.filterCounts.waiting, waitView.counts.actTotal);
  assert.equal(waitView.feed.length, waitView.counts.actTotal);
  const waitSecs = partitionLobbyFeed(waitView.feed, 'waiting');
  assert.deepEqual(waitSecs.map((s) => [s.key, s.label, s.items.map((x) => x.key)]), [
    ['decide', '待拍板', ['topic:t-wait', 'proposal:pr-1']],
    ['error', '报错停住', ['project:p-halt', 'topic:t-stop']],
  ]);

  const resView = buildMobileLobby(snap, NOW, true, 'result', undefined, tidy);
  assert.equal(resView.filterCounts.result, resView.counts.unreadResults);
  assert.equal(resView.feed.length, resView.counts.unreadResults);
  const resSecs = partitionLobbyFeed(resView.feed, 'result');
  assert.deepEqual(resSecs.map((s) => [s.key, s.label, s.heldCount]), [
    ['live', '已生效可用', 0],
    ['shipping', '排队上线中', 1],
  ]);
  assert.deepEqual(resSecs[0].items.map((x) => x.key), ['topic:t-live-doc', 'topic:t-live-claimed']);
  assert.deepEqual(resSecs[1].items.map((x) => x.key), ['topic:t-ship-held', 'project:p-live'], '排队组内 held 停住项排最前');
  const claimedItem = resSecs[0].items.find((x) => x.key === 'topic:t-live-claimed');
  assert.equal(claimedItem?.deliveryPhase, '已部署');
  assert.equal(claimedItem?.deliveryMeasured, false);
  assert.match(claimedItem?.deliveryTip ?? '', /按话题自述，非本机实测/u);
  const projItem = resSecs[1].items.find((x) => x.key === 'project:p-live');
  assert.equal(projItem?.deliveryPhase, '网页待审批');
  const heldItem = resSecs[1].items.find((x) => x.key === 'topic:t-ship-held');
  assert.equal(heldItem?.deliveryHeld, true);
  assert.equal(heldItem?.deliveryPhaseTone, 'err');

  // M3：旧后端整份快照都缺 delivery_state 时，partitionLobbyFeed('result') 返回空数组供页面照旧平铺，不硬猜已生效
  const legacyRes = buildMobileLobby(sampleSnap(), NOW, true, 'result');
  assert.deepEqual(partitionLobbyFeed(legacyRes.feed, 'result'), []);
});

test('专项「活跃」空态防误报（P1-1）与子话题「⋯」规矩读取态（P1-2）及体验对齐回归', () => {
  // P1-1：确实有专项但全部安静/已结束时，走 quiet-only 提示并提供切看历史专项，不误报 truly-empty
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '',
      matchedLooseCount: 0,
      tab: 'all',
      totalProjects: 3,
      historyCount: 3,
    }),
    'quiet-only',
  );
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '',
      matchedLooseCount: 0,
      tab: 'all',
      totalProjects: 0,
      historyCount: 0,
    }),
    'truly-empty',
  );
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '找不到',
      matchedLooseCount: 0,
      tab: 'all',
      totalProjects: 3,
      historyCount: 3,
    }),
    'search',
  );
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '管家命中',
      matchedLooseCount: 2,
      tab: 'all',
      totalProjects: 3,
      historyCount: 3,
    }),
    'none',
  );
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '',
      matchedLooseCount: 0,
      tab: 'active',
      totalProjects: 3,
      historyCount: 1,
    }),
    'attention',
  );
  assert.equal(
    resolveMobileProjectsEmptyState({
      shownCount: 0,
      query: '',
      matchedLooseCount: 0,
      tab: 'history',
      totalProjects: 2,
      historyCount: 0,
    }),
    'history',
  );

  // P1-2：规矩拉取中返回「读取中…」，到达后才显示条数或空文案；TopicPage 恢复进页拉取以保 ⋯ 角标计入规矩数
  assert.equal(formatTopicRulesSub(undefined, 0), '读取中…');
  assert.equal(formatTopicRulesSub([], 0), '当前还没有针对这个话题记下的规矩');
  assert.equal(formatTopicRulesSub([{ id: 'r1' }], 2), '已生效 2 条');

  const topicTsx = readCv('TopicPage.tsx');
  assert.match(topicTsx, /useV43TopicEntries\(topicKey,\s*!desktop\)/u, '子话题页须在进入时即拉取话题规矩以保留 ⋯ 角标计数');
  assert.match(topicTsx, /formatTopicRulesSub\(v43,\s*ruleCount\)/u, '子话题页 ⋯ 规矩副文须区分加载态与空态');

  const projectsTsx = readCv('ProjectsPage.tsx');
  assert.match(projectsTsx, /data-testid="projects-quiet-empty"/u, '专项页须渲染安静空态分支');
  assert.match(projectsTsx, /data-testid="projects-empty-view-history"/u, '专项页安静空态须提供一键切看历史专项');
  assert.doesNotMatch(projectsTsx, /:\s*'暂无'/u, '专项页管家折叠条不写“暂无”');

  const briefTsx = readCv('ProjectBriefOne.tsx');
  const briefLinesTsx = readCv('BriefLines.tsx');
  assert.match(briefTsx, /nav\(`\$\{base\}\/chat`,\s*\{\s*replace:\s*true\s*\}\)/u, '简报跳转负责人对话须用 replace');
  assert.doesNotMatch(briefTsx, /brief-assign-btn/u, '手机简报头不再放与三段页签重复的派活大胶囊');
  assert.match(briefLinesTsx, /to=\{chatUrl\}\s+replace\s+className="btn sm pri bl-empty-btn"/u, '空专项引导「给负责人派活」链接须带 replace');

  const lobbyTsx = readCv('MobileLobbyPage.tsx');
  assert.match(lobbyTsx, /data-testid="home-tidy-section"/u, '手机首页无待办时仍须展示整理专项进行中或失败提示');
});

test('双端共享 sideTree：活跃/历史专项、管家独立话题、未编号、置顶与群聊切分与电脑侧栏 100% 同源', () => {
  const now = 1_780_000_000;
  const snap = {
    synced_at: new Date(now * 1000).toISOString(),
    butler_key: 'b-main',
    projects: [
      { key: 'p-live', title: '活跃专项', status: '进行中', avatar: 'fox', updated_at: now - 120, lead_topic_key: 'l-live' },
      { key: 'p-quiet', title: '四天未动专项', status: '进行中', avatar: 'cat', updated_at: now - 4 * 86400, lead_topic_key: 'l-quiet' },
      { key: 'p-done', title: '已结束专项', status: '做完', avatar: 'dog', updated_at: now - 60, lead_topic_key: 'l-done' },
    ],
    topics: [
      { key: 'b-main', kind: 'butler', number: null, title: '管家', tone: 'idle', updated_at: now - 30 },
      { key: 'l-live', kind: 'lead', number: null, project_key: 'p-live', title: '活跃负责人', tone: 'done', updated_at: now - 100 },
      { key: 'l-quiet', kind: 'lead', number: null, project_key: 'p-quiet', title: '静默负责人', tone: 'done', updated_at: now - 4 * 86400 },
      { key: 'l-done', kind: 'lead', number: null, project_key: 'p-done', title: '已结束负责人', tone: 'done', updated_at: now - 60 },
      { key: 't-wait', kind: 'topic', number: 201, project_key: 'p-live', title: '等你拍板', tone: 'waiting', state: '等你', updated_at: now - 50, pinned_at: now - 500 },
      { key: 't-loose-1', kind: 'topic', number: 202, title: '管家独立话题', tone: 'done', state: '做完', updated_at: now - 80 },
      { key: 't-unnum', kind: 'topic', number: null, title: '无编号散落', tone: 'done', state: '做完', updated_at: now - 90 },
      { key: 't-grp', kind: 'topic', number: 203, title: '群聊话题', tone: 'running', state: '在做', updated_at: now - 40, chat: { key: 'c_demo', name: '核心群' } },
    ],
    questions: [
      { key: 'q-1', topic_key: 't-wait', token: 'tok-1', state: 'open', questions: [{ id: 'a', question: '确认？' }] },
    ],
  };
  const base = sideView(snap, now, null, true);
  const tree = applySideStoppedRetire(base, now, true, {});
  assert.deepEqual(tree.live.map((g) => g.p.key), ['p-live']);
  assert.deepEqual(tree.old.map((g) => g.p.key), ['p-done', 'p-quiet']);
  assert.deepEqual(tree.pins.map((t) => t.key), ['t-wait']);
  assert.deepEqual(tree.looseMain.map((t) => t.key), ['t-loose-1']);
  assert.deepEqual(tree.looseUnnumbered.map((t) => t.key), ['t-unnum']);
  assert.equal(tree.chats.length, 1);
  assert.equal(tree.chats[0].name, '核心群');
  assert.equal(tree.chats[0].topics[0].key, 't-grp');
});

test('手机端受控展开、归档直达、去双入口、/topics 分批加载与性能优化守卫', async () => {
  const { paginatePhoneTopics, PHONE_TOPICS_PAGE_SIZE } = await import('../client/src/cv/topicsList.ts');
  const mkRow = (i) => ({ key: `t-${i}`, to: `/topics/t-${i}`, kind: 'topic', tone: 'done', title: `任务 ${i}`, sub: '', number: i });
  const sec1 = { key: 'act', label: '要你处理', rows: [mkRow(1), mkRow(2)] };
  const sec2 = { key: 'recent', label: '其余话题', rows: Array.from({ length: 120 }, (_, i) => mkRow(i + 10)) };
  const older = Array.from({ length: 60 }, (_, i) => mkRow(i + 200));

  // 1. 首屏只露 40 条（优先全露靠前活跃分组），剩余含未展近期与全部更早
  const p1 = paginatePhoneTopics([sec1, sec2], older, 500, PHONE_TOPICS_PAGE_SIZE);
  assert.equal(p1.shownTotal, 40);
  assert.equal(p1.sections.length, 2);
  assert.equal(p1.sections[0].rows.length, 2);
  assert.equal(p1.sections[1].rows.length, 38);
  assert.equal(p1.sections[1].totalCount, 120);
  assert.equal(p1.olderRows.length, 0);
  assert.equal(p1.hiddenRecent, 82);
  assert.equal(p1.hiddenOlder, 500);
  assert.equal(p1.totalHidden, 582);

  // 2. 加载到超过近期总数后，才开始消耗更早目录预算并准确扣减剩余数
  const p2 = paginatePhoneTopics([sec1, sec2], older, 500, 150);
  assert.equal(p2.hiddenRecent, 0);
  assert.equal(p2.olderRows.length, 28);
  assert.equal(p2.hiddenOlder, 472);
  assert.equal(p2.shownTotal, 150);

  // 3. 历史专项卡不再传死回调、展开中途可收起、限 2 步并打通归档、关卡片复位、去首页双入口
  const lobbySrc = readCv('MobileLobbyPage.tsx');
  assert.doesNotMatch(lobbySrc, /onExpandMore=\{\(\) => undefined\}/u, '首页历史专项卡不得传空回调造死按钮');
  assert.match(lobbySrc, /toggleHistCardOpen/u, '首页历史专项卡关卡片须清零展开深度');
  assert.match(lobbySrc, /data-testid="home-unnumbered-collapse"/u, '首页未编号区展开后须可收起');
  assert.doesNotMatch(lobbySrc, /className="m-home-more-btn"/u, '首页不再在标题入口与底部重复摆双按钮');

  const treeSrc = readCv('MobileTreeGroup.tsx');
  assert.match(treeSrc, /MOBILE_INLINE_EXPAND_MAX = GROUP_EXPAND_STEP \* 2/u, '卡片内联展开上限为 2 步（50 条）');
  assert.match(treeSrc, /sortSideTopics\(/u, '手机端组内话题排序复用电脑端 sortSideTopics');
  assert.match(treeSrc, /applySavedOrder\(/u, '手机端组内话题排序尊重电脑端手排顺序');
  assert.match(treeSrc, /const showAllLink: boolean = !trimmedQ && !canInlineMore && remainingAll > 0;/u, '归档更早话题与超步上限均提供直达专项列表入口');
  assert.match(treeSrc, /const showCollapse: boolean = !trimmedQ && Boolean\(onCollapseMore\) && extraShown > 0;/u, '展开中途只要 extraShown > 0 即可随时收起');
  assert.match(treeSrc, /useMemo\(\s*\(\) => groups\.map/u, 'MobileGroupChatList 须用 useMemo 缓存群聊排序');

  const projSrc = readCv('ProjectsPage.tsx');
  assert.ok(
    projSrc.indexOf('if (!desktop) {') < projSrc.indexOf('const views: View[] ='),
    'ProjectsPage 手机分支须提前返回，跳过电脑端 views 全量计算',
  );
  assert.match(projSrc, /const isCardDefaultOpen = \(g: SideProject\): boolean => !historyOnly && g\.topics\.length > 0;/u, 'estimateCard 与真实渲染须共用同一 defaultOpen 判断');

  const topicsSrc = readCv('TopicsPage.tsx');
  assert.match(topicsSrc, /paginatePhoneTopics\(/u, '手机端全部话题页须分批呈现');
  assert.match(topicsSrc, /data-testid="topics-phone-load-more"/u, '手机端全部话题页底部须提供加载更多按钮');
  assert.match(topicsSrc, /data-testid="topics-phone-collapse"/u, '手机端全部话题页加载更多后须可收起');
});
