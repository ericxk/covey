// 手机暖石纸感两标签大厅、二级纯净全屏会话与 16px 两行无字纯图标输入栏回归单测。
// 跑：npm run test:mobile-v3
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildMobileLobby, computeMobileBoardCounts, shortModelLabel } from '../client/src/cv/mobileLobby.ts';
import { asks } from '../client/src/cv/projectData.ts';
import { hidePhoneTabs, motionOf } from '../client/src/cv/pageMotion.ts';
import { buildStaleToastOptions, MOBILE_TOAST_TOP_OFFSET, resolveToasterOffsets } from '../client/src/cv/toastConfig.ts';
import { resolvePhoneBootRoute } from '../client/src/cv/workTabs.ts';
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

test('冷启落页与两标签层级：默认落消息大厅 /lobby，仅 / 与 /lobby 显底栏，二级全屏隐藏底栏', () => {
  assert.equal(resolvePhoneBootRoute('/', '', '', null), '/lobby');
  assert.equal(resolvePhoneBootRoute('/', '', '', '/'), null);
  assert.equal(resolvePhoneBootRoute('/topics/t1', '', '', null), null);
  assert.equal(hidePhoneTabs('/lobby'), false);
  assert.equal(hidePhoneTabs('/'), false);
  for (const p of ['/butler', '/topics/t1', '/projects/p1', '/settings', '/new', '/search']) {
    assert.equal(hidePhoneTabs(p), true, p);
    assert.equal(motionOf('/lobby', p, false, true), 'push', p);
    assert.equal(motionOf(p, '/lobby', false, true), 'back', p);
  }
  assert.equal(motionOf('/lobby', '/', false, true), 'none');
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
  assert.match(convCss, /\.cv\.m\.has-plat-badge \.mcomp \.mcomp-row2\s*\{[^}]*padding-right:\s*108px/u, '托管水印仅在次行右端避让');
  assert.match(convCss, /\.cv\.m \.stopped-slim-toggle,\s*\.cv\.m \.stopped-resend,\s*\.cv\.m \.um-fail-btn\s*\{[^}]*min-height:\s*var\(--hit\)/u, '已停止瘦身行与失败恢复按钮在手机端保 44px 热区');
  assert.match(convCss, /\.cv\.m \.qb-bubble\s*\{[^}]*border-left:\s*2px dashed var\(--accent-t\)/u, '排队气泡改左虚线无四边套框');

  const v3Css = readCv('m/mobile-v3.css');
  assert.match(v3Css, /\.cv\.m \.app\s*\{[^}]*flex-direction:\s*column/u, '手机 .app 须为纵排，防止底栏挤占主区右侧');
  assert.match(v3Css, /\.cv\.m\.light\s*\{[^}]*-webkit-font-smoothing:\s*auto/u, '浅色模式关闭 antialiased 防发虚');
  assert.match(v3Css, /\.cv\.m \.m-tab-badge\s*\{[^}]*background:\s*var\(--badge-wait-bg\);[^}]*color:\s*var\(--badge-wait-fg\)/u, '角标采用高对比度令牌');
  assert.match(v3Css, /\.cv\.m\.has-plat-badge \.m-tabbar\s*\{[^}]*padding-right:\s*124px/u, '两标签底栏局部避让水印');
  assert.match(v3Css, /\.cv\.m\.has-plat-badge \.pj-ended-bar \.pj-ended-acts\s*\{[^}]*padding-right:\s*120px/u, '已结束专项只读条局部避让水印');
  assert.match(v3Css, /\.cv\.m\.kb-open \.mtop\.m-hdr-conv\s*\{[^}]*height:\s*var\(--hit\)/u, '键盘态二级页头收矮至 44px');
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

  const runView = buildMobileLobby(snap, NOW, true, 'running', undefined, tidy);
  assert.equal(runView.filterCounts.running, runView.feed.length);
});

test('手机底栏两标签互斥去重与手机端历史专项入口：全状态历史专项不漏不截断、排在普通话题前并直达 /projects', () => {
  // 1. 仅有 1 件等你处理且无未读新结果：看板挂 1，消息挂 0（彻底消除双 1）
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
  assert.equal(dedup.lobbyUnread, 0, '仅有待处理事项时消息页签角标必须为 0，不再与看板双挂 1');

  // 2. 手机「专项」筛选与历史专项：全部 4 类历史状态（做完/收起/已取消/主人停止）完整归入 earlierProjects 且文案准确
  const projView = buildMobileLobby(onlyWaitSnap, NOW, true, 'projects');
  assert.equal(projView.filterCounts.projects, 5);
  assert.deepEqual(projView.feed.map((x) => x.project?.key), ['p-live']);
  assert.deepEqual(
    projView.earlierProjects.map((x) => [x.project?.key, x.word]),
    [
      ['p-done', '做完'],
      ['p-folded', '收起'],
      ['p-cancelled', '已取消'],
      ['p-stopped', '已停止'],
    ],
  );

  // 3. 页面排布与样式分工守卫：历史专项入口排在普通话题前，提供 /projects 直达，且消息角标使用 is-unread 与看板区分
  const lobbySrc = readCv('MobileLobbyPage.tsx');
  const histIdx = lobbySrc.indexOf('data-testid="lobby-earlier-projects"');
  const topicIdx = lobbySrc.indexOf('topicFeed.map(');
  assert.ok(histIdx > 0 && topicIdx > 0 && histIdx < topicIdx, '消息大厅全部视图中历史专项入口须排在普通话题流之前');
  assert.match(lobbySrc, /to="\/projects"[^>]*data-testid="lobby-all-projects-link"/u, '手机大厅须提供直达 /projects 的入口');
  assert.match(readCv('TabBar.tsx'), /badgeTone="unread"/u);
  assert.match(readCv('TabBar.tsx'), /badgeTone="wait"/u);
  assert.match(readCv('m/lobby-history.css'), /\.cv\.m \.m-tab-badge\.is-unread/u);
});

test('手机通知条避让顶栏与新版提示可关闭配置', () => {
  const phoneOffsets = resolveToasterOffsets(false);
  assert.equal(phoneOffsets.position, 'top-center');
  assert.equal(phoneOffsets.offset.top, MOBILE_TOAST_TOP_OFFSET);
  assert.equal(phoneOffsets.mobileOffset.top, 'calc(var(--sa-t) + 56px)', '手机通知条必须让出 52px 顶栏');

  const desktopOffsets = resolveToasterOffsets(true);
  assert.equal(desktopOffsets.position, 'bottom-center');
  assert.equal(desktopOffsets.offset.bottom, 136);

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
  const tokensRoot = postcss.parse(readCv('tokens.css'));
  const hasAccent = [];
  tokensRoot.walkDecls('--accent', (d) => hasAccent.push(`${d.parent?.selector}: ${d.value}`));
  assert.deepEqual(hasAccent, [], 'tokens.css 不得覆写 shadcn 中性 --accent，防止 Skeleton 与排版代码块变蓝');

  const themeRoot = postcss.parse(readFileSync(join(CV, '..', 'tailwind-theme.css'), 'utf8'));
  const shadcnAccent = {};
  themeRoot.walkDecls('--accent', (d) => {
    shadcnAccent[d.parent?.selector ?? ''] = d.value.trim();
  });
  assert.equal(shadcnAccent[':root'], '#2A2823', '深色 shadcn --accent 保持暖石中性灰');
  assert.equal(shadcnAccent['html[data-theme="light"],\n  .cv.light'] ?? Object.values(shadcnAccent).find((v) => v === '#E6E2D9'), '#E6E2D9', '浅色 shadcn --accent 保持暖石中性灰');

  const cssFiles = listCvCss(CV);
  assert.ok(cssFiles.length > 0, '应扫描到 cv 目录下的样式表');
  for (const rel of cssFiles) {
    const css = readCv(rel);
    assert.doesNotMatch(css, /var\(\s*--accent\s*(?:,|\))/u, `${rel} 应使用 var(--accent-t) 而非中性灰 var(--accent)`);
  }
});
