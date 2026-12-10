import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  AUTO_MINI_SIDE_MAX_W,
  MIN_PANE_H,
  MIN_PANE_W,
  MIN_SPLIT_VIEWPORT_W,
  canUseMode,
  clampCols3,
  clampSplitRatio,
  closeBatchTabsAcrossPanesPure,
  closePanePure,
  closeTabAcrossPanesPure,
  collectFetchingTopicKeys,
  createInitialSplitState,
  dockTargetToPanePure,
  effectiveModeForViewport,
  matchSplitShortcut,
  moveFocusByDirectionPure,
  nextMenuFocusIndex,
  openInNewSplitPure,
  openInPanePure,
  paneCornerOf,
  paneGridPlacement,
  paneMoreCapabilities,
  paneSlotKey,
  paneTargetHash,
  paneTargetId,
  paneTargetPath,
  paneTargetSearch,
  parsePaneTarget,
  parseStoredSplitPref,
  parseStoredSplitState,
  parseTargetObj,
  pruneSplitPanesPure,
  resetRatiosPure,
  resolveDropZone,
  resolvePaneLocation,
  resolveShortcutActiveTabId,
  setSplitModePure,
  shouldAutoMiniSideForSplit,
  smartFillTargets,
  smartRefillOtherPanesPure,
  toggleMaximizePanePure,
} from '../client/src/cv/splitLayout.ts';
import { createPreviewScrollTracker, isInModalOverlay, matchTabShortcut, pruneTabs } from '../client/src/cv/workTabs.ts';
import { stripOneShotSearchParams } from '../client/src/cv/topicSlot.ts';
import { shouldAdvanceReadCursor, shouldAutoFollowPull } from '../client/src/cv/scrollFollow.ts';
import {
  clearMentionEnv,
  getMentionEnv,
  onMentionRequest,
  requestMention,
  setMentionEnv,
} from '../client/src/cv/mentionEnv.ts';
import {
  FOREGROUND_STAGGER_MS,
  UNFOCUSED_POLL_MS,
  changedTopicSignals,
  panePollInterval,
  pickPollPage,
  planStaggeredRefetch,
} from '../client/src/data/snapshotMerge.ts';
import { JUMP_RAIL_MIN_OVERFLOW, JUMP_RAIL_MIN_WIDTH, shouldShowJumpRail } from '../client/src/cv/jumpMarks.ts';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', 'client', 'src');
const read = (rel) => readFileSync(join(SRC, rel), 'utf8');

function makeTopic(key, overrides = {}) {
  return {
    key,
    kind: 'topic',
    title: `话题 ${key}`,
    state: '静着',
    tone: 'idle',
    round: 1,
    number: 100,
    updated_at: 1000,
    started_at: 900,
    project_key: null,
    ver: 1,
    ...overrides,
  };
}

function makeSnap(overrides = {}) {
  return {
    butler_key: 'butler-1',
    topics: [
      makeTopic('butler-1', { kind: 'butler', title: '管家', updated_at: 900 }),
      makeTopic('t-wait', { state: '等你', tone: 'waiting', updated_at: 2000, number: 101 }),
      makeTopic('t-run', { state: '在做', tone: 'running', updated_at: 1900, number: 102 }),
      makeTopic('t-idle', { state: '静着', tone: 'idle', updated_at: 1500, number: 103 }),
      makeTopic('t-done', { state: '完成', tone: 'done', updated_at: 1200, number: 104 }),
    ],
    projects: [
      { key: 'p-alpha', title: '专项 Alpha', updated_at: 2100, lead_topic_key: 'lead-alpha', counts: { topics: 2, waiting: 0, running: 1 } },
    ],
    questions: [{ token: 'q1', topic_key: 't-wait', state: 'open', questions: [] }],
    asks: [],
    synced_at: null,
    ...overrides,
  };
}

test('路由解析与规范标识：覆盖看板、管家、话题（含 query）与专项子视图', () => {
  assert.deepEqual(parsePaneTarget('/'), { kind: 'board' });
  assert.deepEqual(parsePaneTarget('/butler'), { kind: 'butler' });
  assert.deepEqual(parsePaneTarget('/topics/t-1', '?seq=3'), { kind: 'topic', key: 't-1', search: '?seq=3' });
  assert.deepEqual(parsePaneTarget('/projects/p1/brief'), { kind: 'project', key: 'p1', sub: '/brief' });
  assert.equal(parsePaneTarget('/settings'), null);
  assert.equal(parsePaneTarget('/search'), null);

  assert.equal(paneTargetPath({ kind: 'project', key: 'p1', sub: '/memory' }), '/projects/p1/memory');
  assert.equal(paneTargetId({ kind: 'topic', key: 't-1' }), 'topic:t-1');
  assert.equal(paneSlotKey({ kind: 'board' }), '/');
  assert.equal(paneSlotKey({ kind: 'butler' }), '/butler');
  assert.equal(paneSlotKey({ kind: 'topic', key: 't-1' }), 'dyn:topic:t-1');
  assert.equal(paneSlotKey({ kind: 'project', key: 'p1', sub: '/brief' }), 'dyn:project:p1');
});

test('模式切换与空槽智能填充：单/双/三(主次1+2)/三列/四开去重，优先级严格遵循未上屏标签→看板→活跃话题→管家→专项', () => {
  const snap = makeSnap();
  const tabs = [
    { type: 'topic', key: 't-idle' },
    { type: 'topic', key: 't-done', preview: true },
  ];
  const s1 = createInitialSplitState({ kind: 'topic', key: 't-idle' });

  // 单→双：优先补未上屏工作标签 t-done
  const s2 = setSplitModePure(s1, 'split-2', tabs, snap);
  assert.equal(s2.mode, 'split-2');
  assert.equal(s2.panes.length, 2);
  assert.equal(paneTargetId(s2.panes[1].target), 'topic:t-done');

  // 双→三（主次 1+2）：默认左列 0.52，补看板
  const s3 = setSplitModePure(s2, 'split-3', tabs, snap);
  assert.equal(s3.mode, 'split-3');
  assert.equal(s3.panes.length, 3);
  assert.equal(s3.ratios.col, 0.52);
  assert.equal(paneTargetId(s3.panes[2].target), 'board');

  // 三→四（2×2）：补最紧急话题 t-wait（等你优先于在做）
  const s4 = setSplitModePure(s3, 'split-4', tabs, snap);
  assert.equal(s4.mode, 'split-4');
  assert.equal(s4.panes.length, 4);
  assert.equal(paneTargetId(s4.panes[3].target), 'topic:t-wait');
  const uniqueIds = new Set(s4.panes.map((p) => paneTargetId(p.target)));
  assert.equal(uniqueIds.size, 4, '四开各格目标互不重复');

  // 聚焦第 4 格时缩回双开：优先保留聚焦格
  const focused4 = { ...s4, focusedPaneId: s4.panes[3].id };
  const back2 = setSplitModePure(focused4, 'split-2', tabs, snap);
  assert.equal(back2.panes.length, 2);
  assert.ok(back2.panes.some((p) => p.id === s4.panes[3].id), '减格时必须保留当前聚焦格');

  // 智能填充其余格
  const refilled = smartRefillOtherPanesPure(s2, [], snap);
  assert.equal(paneTargetId(refilled.panes[0].target), 'topic:t-idle');
  assert.equal(paneTargetId(refilled.panes[1].target), 'board');

  // smartFillTargets 独立顺序验证
  const fills = smartFillTargets(new Set(['topic:t-idle']), 4, [], snap);
  assert.deepEqual(fills.map(paneTargetId), ['board', 'topic:t-wait', 'topic:t-run', 'topic:t-done']);
});

test('右下角唯一叶子窗格判定（托管水印避让依据）与平铺 CSS Grid 定位', () => {
  // single
  assert.equal(paneCornerOf('single', 'row', 0, null, 'p1'), 'bottom-right');
  // split-2 row & col：仅索引 1 为 bottom-right
  assert.equal(paneCornerOf('split-2', 'row', 0, null, 'p1'), 'other');
  assert.equal(paneCornerOf('split-2', 'row', 1, null, 'p2'), 'bottom-right');
  assert.equal(paneCornerOf('split-2', 'col', 0, null, 'p1'), 'other');
  assert.equal(paneCornerOf('split-2', 'col', 1, null, 'p2'), 'bottom-right');
  // split-3 (1+2)：仅右下格（索引 2）为 bottom-right
  assert.deepEqual([0, 1, 2].map((i) => paneCornerOf('split-3', 'row', i, null, `p${i + 1}`)), ['other', 'other', 'bottom-right']);
  // split-3-cols：仅最右列（索引 2）为 bottom-right
  assert.deepEqual([0, 1, 2].map((i) => paneCornerOf('split-3-cols', 'row', i, null, `p${i + 1}`)), ['other', 'other', 'bottom-right']);
  // split-4 (2×2)：仅右下格（索引 3）为 bottom-right
  assert.deepEqual([0, 1, 2, 3].map((i) => paneCornerOf('split-4', 'row', i, null, `p${i + 1}`)), ['other', 'other', 'other', 'bottom-right']);
  // 临时最大化：只有最大化那一格是 bottom-right
  assert.equal(paneCornerOf('split-4', 'row', 0, 'p1', 'p1'), 'bottom-right');
  assert.equal(paneCornerOf('split-4', 'row', 3, 'p1', 'p4'), 'other');

  // 平铺 CSS Grid 定位验证（三开左主跨两行）
  assert.deepEqual(paneGridPlacement('split-3', 'row', 0, false), { gridColumn: '1', gridRow: '1 / 3' });
  assert.deepEqual(paneGridPlacement('split-3', 'row', 1, false), { gridColumn: '2', gridRow: '1' });
  assert.deepEqual(paneGridPlacement('split-3', 'row', 2, false), { gridColumn: '2', gridRow: '2' });
  assert.deepEqual(paneGridPlacement('split-4', 'row', 3, false), { gridColumn: '2', gridRow: '2' });
});

test('分割比例夹紧（30%-70% 且 >=360x300px）、1024 自动 52px 图标轨与 <880 软退单屏保状态', () => {
  assert.equal(clampSplitRatio(0.1, 1200, MIN_PANE_W), 0.3);
  assert.equal(clampSplitRatio(0.95, 1200, MIN_PANE_W), 0.7);
  // 窄舞台 800px 下，360/800 = 0.45，夹紧范围收窄到 [0.45, 0.55]
  assert.equal(clampSplitRatio(0.32, 800, MIN_PANE_W), 0.45);
  assert.equal(clampSplitRatio(0.68, 800, MIN_PANE_W), 0.55);
  // 纵向 700px 下，300/700 ≈ 0.4286
  assert.ok(clampSplitRatio(0.31, 700, MIN_PANE_H) >= 300 / 700 - 1e-6);

  const [c1, c2] = clampCols3(0.05, 0.8, 1200);
  assert.ok(c1 >= 360 / 1200 - 1e-6);
  assert.ok(1 - c1 - c2 >= 360 / 1200 - 1e-6);

  assert.equal(canUseMode('split-3-cols', 1000, 800), false);
  assert.equal(canUseMode('split-3-cols', 1100, 800), true);
  assert.equal(canUseMode('split-4', 900, 620), true);
  assert.equal(canUseMode('split-4', 900, 560), false);

  const s2 = setSplitModePure(createInitialSplitState({ kind: 'board' }), 'split-2', [], makeSnap());
  assert.equal(effectiveModeForViewport(s2, 800), 'single', `<${MIN_SPLIT_VIEWPORT_W}px 软退单屏`);
  assert.equal(s2.mode, 'split-2', '软退不破坏底层分屏状态');
  assert.equal(effectiveModeForViewport(s2, 1024), 'split-2', '拉宽后自动恢复双开');
  assert.equal(shouldAutoMiniSideForSplit(s2, 1024), true, '1024 分屏自动收 52px 图标轨');
  assert.equal(shouldAutoMiniSideForSplit(s2, AUTO_MINI_SIDE_MAX_W + 1), false, '1200+ 保留正常侧栏');
  assert.equal(shouldAutoMiniSideForSplit(createInitialSplitState(), 1024), false, '1024 单屏不强制折叠侧栏');
});

test('去重切焦轻闪、Option+点击新开分屏与 28% 边缘拖拽停靠', () => {
  const s2 = openInNewSplitPure(createInitialSplitState({ kind: 'board' }), { kind: 'topic', key: 't1' });
  assert.equal(s2.mode, 'split-2');
  assert.equal(s2.focusedPaneId, 'p2');

  // 侧栏点中已在别格（p1）打开的看板 → 直接切焦并触发轻闪，绝不双开
  const res = openInPanePure(s2, { kind: 'board' });
  assert.equal(res.focusedExisting, true);
  assert.equal(res.state.focusedPaneId, 'p1');
  assert.equal(res.state.flashPaneId, 'p1');
  assert.equal(res.state.flashSeq, 1);
  assert.equal(res.state.panes.length, 2);

  // 28% 边缘热区与 44% 中央判定
  const box = { left: 100, top: 100, width: 500, height: 400 };
  assert.equal(resolveDropZone(120, 300, box), 'left');
  assert.equal(resolveDropZone(580, 300, box), 'right');
  assert.equal(resolveDropZone(350, 120, box), 'top');
  assert.equal(resolveDropZone(350, 480, box), 'bottom');
  assert.equal(resolveDropZone(350, 300, box), 'center');

  // 单屏拖到上边缘 → 上下双开；双开拖到中央互换位置
  const dockTop = dockTargetToPanePure(createInitialSplitState({ kind: 'board' }), { target: { kind: 'topic', key: 't2' } }, 'p1', 'top');
  assert.equal(dockTop.mode, 'split-2');
  assert.equal(dockTop.split2Dir, 'col');
  assert.equal(paneTargetId(dockTop.panes[0].target), 'topic:t2');

  const swapped = dockTargetToPanePure(dockTop, { target: { kind: 'topic', key: 't2' }, fromPaneId: dockTop.panes[0].id }, dockTop.panes[1].id, 'center');
  assert.equal(paneTargetId(swapped.panes[0].target), 'board');
  assert.equal(paneTargetId(swapped.panes[1].target), 'topic:t2');
});

test('Option+W 顺补未上屏标签、无候补收缩 4→3→2→1、固定看板不关、输入框聚焦关闭与分屏聚焦解析', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
    { type: 'topic', key: 't3' },
    { type: 'topic', key: 't4' },
    { type: 'topic', key: 't5' },
  ];
  let st = {
    ...createInitialSplitState({ kind: 'topic', key: 't1' }),
    mode: 'split-4',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 't1' } },
      { id: 'p2', target: { kind: 'topic', key: 't2' } },
      { id: 'p3', target: { kind: 'topic', key: 't3' } },
      { id: 'p4', target: { kind: 'topic', key: 't4' } },
    ],
    focusedPaneId: 'p2',
  };

  // 关 t2 时有未上屏相邻签 t5 → 自动顺补进 p2，保持四开
  let step = closeTabAcrossPanesPure(st, tabs, { type: 'topic', key: 't2' });
  assert.equal(step.state.mode, 'split-4');
  assert.equal(paneTargetId(step.state.panes[1].target), 'topic:t5');
  assert.equal(step.nextTabs.length, 4);

  // 继续关 t5：此时已无未上屏候补 → 自动收缩 4→3
  step = closeTabAcrossPanesPure(step.state, step.nextTabs, { type: 'topic', key: 't5' });
  assert.equal(step.state.mode, 'split-3');
  assert.equal(step.state.panes.length, 3);

  // 继续关 t3 → 3→2；再关 t4 → 2→1；最后关 t1 → 单屏回看板
  step = closeTabAcrossPanesPure(step.state, step.nextTabs, { type: 'topic', key: 't3' });
  assert.equal(step.state.mode, 'split-2');
  step = closeTabAcrossPanesPure(step.state, step.nextTabs, { type: 'topic', key: 't4' });
  assert.equal(step.state.mode, 'single');
  step = closeTabAcrossPanesPure(step.state, step.nextTabs, { type: 'topic', key: 't1' });
  assert.equal(step.state.mode, 'single');
  assert.equal(paneTargetId(step.state.panes[0].target), 'board');

  // 固定看板（activeId=''）按 Option+W 不触发关闭；输入框编辑态按 Option+W 直接关闭当前签，Option+方向键仍严格豁免
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  assert.equal(matchTabShortcut(wEvt, tabs, '', true, false), null, '看板不被 Option+W 关闭');
  assert.deepEqual(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true), { type: 'close', tab: { type: 'topic', key: 't1' } }, '输入框聚焦时 Option+W 关闭当前签');
  assert.equal(matchTabShortcut({ ...wEvt, isComposing: true }, tabs, 'topic:t1', true, true), null, '输入法组字期豁免');
  assert.equal(matchTabShortcut(wEvt, tabs, 'topic:t1', true, false)?.type, 'close');
  assert.equal(matchSplitShortcut({ key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false }, true), null, '输入框内 Option+方向键跳词保持豁免');

  // 单屏 / 分屏（含副窗格焦点、看板窗格）与专项子页的激活工作签解析
  const twoPanes = [
    { id: 'p1', target: { kind: 'topic', key: 't1' } },
    { id: 'p2', target: { kind: 'project', key: 'proj1', sub: '/brief' } },
  ];
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: false, visiblePanes: [], focusedPaneId: 'p1' }), 'topic:t1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/projects/proj1/brief', inSplitView: false, visiblePanes: [], focusedPaneId: 'p1' }), 'project:proj1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/', inSplitView: false, visiblePanes: [], focusedPaneId: 'p1' }), '');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/settings/general', inSplitView: false, visiblePanes: [], focusedPaneId: 'p1' }), '');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: twoPanes, focusedPaneId: 'p2' }), 'project:proj1');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: twoPanes, focusedPaneId: 'p1', targetPaneId: 'p2' }), 'project:proj1', '焦点落在副窗格输入框时按副窗格关闭');
  assert.equal(resolveShortcutActiveTabId({ pathname: '/topics/t1', inSplitView: true, visiblePanes: [{ id: 'p1', target: { kind: 'board' } }, { id: 'p2', target: { kind: 'topic', key: 't1' } }], focusedPaneId: 'p1' }), '', '分屏聚焦看板窗格时不误关其他工作签');

  const barSrc = read('cv/WorkTabBar.tsx');
  assert.match(barSrc, /window\.addEventListener\('keydown',\s*onKey,\s*true\)/u, 'WorkTabBar 必须在捕获阶段拦截 Option+W，防止输入框敲出 ∑');
  assert.match(barSrc, /if\s*\(act\.type === 'close' && editing\)\s*e\.stopPropagation\(\)/u, '输入框聚焦触发关闭时应阻止事件继续落进编辑区');
});

test('分屏快捷键全集、几何切焦、最大化、复位与持久化容错', () => {
  const base = { key: '', ctrlKey: false, metaKey: false, altKey: true, shiftKey: false };
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Digit1' }), { type: 'mode', mode: 'single' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Digit2' }), { type: 'mode', mode: 'split-2' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Digit3' }), { type: 'mode', mode: 'split-3' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Digit4' }), { type: 'mode', mode: 'split-4' });
  assert.deepEqual(matchSplitShortcut({ ...base, code: 'Backslash' }), { type: 'toggle-split-2' });
  assert.deepEqual(matchSplitShortcut({ ...base, code: 'ArrowRight' }), { type: 'focus-dir', dir: 'right' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'Enter' }), { type: 'toggle-maximize' });
  assert.deepEqual(matchSplitShortcut({ ...base, shiftKey: true, code: 'KeyW' }), { type: 'close-pane' });
  assert.equal(matchSplitShortcut({ ...base, shiftKey: true, code: 'Digit2' }, true), null, '编辑态豁免分屏快捷键');
  assert.equal(matchSplitShortcut({ ...base, code: 'Backslash', isComposing: true }, false), null, '组字态豁免');

  // 2×2 四开几何切焦
  const s4 = {
    ...createInitialSplitState(),
    mode: 'split-4',
    panes: [
      { id: 'p1', target: { kind: 'board' } },
      { id: 'p2', target: { kind: 'butler' } },
      { id: 'p3', target: { kind: 'topic', key: 'a' } },
      { id: 'p4', target: { kind: 'topic', key: 'b' } },
    ],
    focusedPaneId: 'p1',
  };
  const right = moveFocusByDirectionPure(s4, 'right');
  assert.equal(right.focusedPaneId, 'p2');
  const down = moveFocusByDirectionPure(right, 'down');
  assert.equal(down.focusedPaneId, 'p4');
  const left = moveFocusByDirectionPure(down, 'left');
  assert.equal(left.focusedPaneId, 'p3');

  // 最大化与复位比例、关格与快照裁剪
  const maxed = toggleMaximizePanePure(s4, 'p3');
  assert.equal(maxed.maximizedPaneId, 'p3');
  assert.equal(toggleMaximizePanePure(maxed, 'p3').maximizedPaneId, null);
  assert.equal(resetRatiosPure({ ...s4, ratios: { col: 0.65, row: 0.35, rowR: 0.4, cols3: [0.4, 0.3] } }).ratios.col, 0.5);
  assert.equal(closePanePure(s4, 'p2').mode, 'split-3');

  const pruned = pruneSplitPanesPure(s4, new Set(['a']), new Set(), undefined, true);
  assert.equal(pruned.panes.length, 3);
  assert.equal(pruned.mode, 'split-3');

  // 持久化反序列化去重与容错
  const restored = parseStoredSplitState(JSON.stringify({
    mode: 'split-2',
    split2Dir: 'col',
    panes: [
      { id: 'p1', target: { kind: 'board' } },
      { id: 'p2', target: { kind: 'board' } }, // 重复目标应被去重
      { id: 'p3', target: { kind: 'topic', key: 'a' } },
    ],
    focusedPaneId: 'p3',
    ratios: { col: 0.99, row: 0.12, rowR: 0.5, cols3: [0.33, 0.33] },
  }));
  assert.ok(restored);
  assert.equal(restored.panes.length, 2);
  assert.equal(restored.ratios.col, 0.7);
  assert.equal(restored.ratios.row, 0.3);
  assert.equal(parseStoredSplitPref(JSON.stringify({ lastSplitMode: 'split-3', split2Dir: 'row', ratios: { col: 0.55 } }))?.lastSplitMode, 'split-3');
});

test('mentionEnv 按 paneId 严格隔离：卸载或广播互不串扰', () => {
  const env1 = { info: new Map(), summarizer: 'a', canSet: true, setIntegrator: () => undefined, remove: () => undefined };
  const env2 = { info: new Map(), summarizer: 'b', canSet: false, setIntegrator: () => undefined, remove: () => undefined };
  setMentionEnv(env1, 'p1');
  setMentionEnv(env2, 'p2');
  assert.equal(getMentionEnv('p1').summarizer, 'a');
  assert.equal(getMentionEnv('p2').summarizer, 'b');

  const got1 = [];
  const got2 = [];
  const u1 = onMentionRequest((m) => got1.push(m.key), 'p1');
  const u2 = onMentionRequest((m) => got2.push(m.key), 'p2');
  requestMention({ key: 'k1', kind: 'topic', label: 'T1' }, 'p1');
  assert.deepEqual(got1, ['k1']);
  assert.deepEqual(got2, [], '向 p1 插 @ 绝不广播到 p2');

  clearMentionEnv('p1');
  assert.equal(getMentionEnv('p1').summarizer, null);
  assert.equal(getMentionEnv('p2').summarizer, 'b', '卸载 p1 不清空 p2 环境');
  clearMentionEnv('p2');
  u1();
  u2();
});

test('三级轮询控量、多窗格节拍合并、快照 diff 按需刷新与切回前台 150ms 错峰补拉', () => {
  // setPollPages 最紧急胜出
  assert.equal(pickPollPage(['/topics/a', '/']), 'board');
  assert.equal(pickPollPage(['/topics/a', '/settings']), 'conv');
  assert.equal(pickPollPage(['/settings', '/memory']), 'quiet');

  // 三级活跃度间隔
  assert.equal(panePollInterval('focused', true, false), 1000);
  assert.equal(panePollInterval('focused', false, false), 2000);
  assert.equal(panePollInterval('focused', true, true), 2000);
  assert.equal(panePollInterval('focused', false, true), 5000);
  assert.equal(panePollInterval('visible', true, false), UNFOCUSED_POLL_MS);
  assert.ok(UNFOCUSED_POLL_MS >= 2500 && UNFOCUSED_POLL_MS <= 3000);
  assert.equal(panePollInterval('visible', false, false), false, '非聚焦空闲窗格停定时轮询');
  assert.equal(panePollInterval('hidden', true, false), false, '隐藏窗格零轮询');

  // 快照 diff 识别变化话题、负责人与管家
  const prev = makeSnap();
  const next = makeSnap({
    topics: prev.topics.map((t) => (t.key === 't-idle' ? { ...t, updated_at: 9999, ver: 2 } : t)),
  });
  const diff = changedTopicSignals(prev, next);
  assert.deepEqual(diff.topicKeys, ['t-idle']);
  assert.deepEqual(diff.leadProjects, []);
  assert.equal(diff.butlerChanged, false);

  // 切回前台错峰补拉：聚焦格 0ms，其余可见格按 150ms 递增
  const plan = planStaggeredRefetch(['q-focus', 'q-bg1', 'q-bg2', 'q-bg3'], (x) => x === 'q-focus');
  assert.deepEqual(plan, [
    { item: 'q-focus', delayMs: 0 },
    { item: 'q-bg1', delayMs: FOREGROUND_STAGGER_MS },
    { item: 'q-bg2', delayMs: FOREGROUND_STAGGER_MS * 2 },
    { item: 'q-bg3', delayMs: FOREGROUND_STAGGER_MS * 3 },
  ]);
});

test('JumpRail 溢出与宽屏守卫：短对话或窄分屏不画悬空黑横线', () => {
  assert.equal(shouldShowJumpRail(2, { scrollHeight: 500, clientHeight: 500, clientWidth: 1100 }), false, '无溢出短对话不渲染左侧刻度条');
  assert.equal(shouldShowJumpRail(2, { scrollHeight: 500 + JUMP_RAIL_MIN_OVERFLOW, clientHeight: 500, clientWidth: 1100 }), false, '轻微误差不渲染');
  assert.equal(shouldShowJumpRail(4, { scrollHeight: 1600, clientHeight: 600, clientWidth: JUMP_RAIL_MIN_WIDTH - 20 }), false, '窄分屏窗格不渲染以免压正文');
  assert.equal(shouldShowJumpRail(1, { scrollHeight: 1600, clientHeight: 600, clientWidth: 1100 }), false, '少于 2 条不渲染');
  assert.equal(shouldShowJumpRail(3, { scrollHeight: 1600, clientHeight: 600, clientWidth: JUMP_RAIL_MIN_WIDTH }), true, '长对话宽屏正常显示');
});

test('7 类单例清理源码守卫与 split-pane.css 层序/零裸 hex/水印局部避让守卫', () => {
  const conv = read('cv/Conversation.tsx');
  assert.doesNotMatch(conv, /id="a-question"/u, '取消硬编码全局 id="a-question"');
  assert.match(conv, /data-question-anchor="1"/u);
  assert.match(conv, /!paneActive \|\| !pageVisible \|\| !topicUnread \|\| !paneFocused/u, 'seen 严格要求聚焦且前屏');

  const feedScroll = read('cv/useFeedScroll.ts');
  assert.match(feedScroll, /shouldAdvanceReadCursor\(/u, '读游标严格按聚焦门控纯函数判定');
  // 贴底走 followPull：它先按 shouldAutoFollowPull 判跟不跟（非焦点分屏也跟），再看手指按着、惯性没停就等停稳
  assert.match(feedScroll, /F\.followPull\(\{/u, '非焦点分屏贴底自动跟随走纯函数判定');
  assert.match(read('cv/scrollFollow.ts'), /if \(!shouldAutoFollowPull\(p\)\) return 'skip';/u, 'followPull 先过 shouldAutoFollowPull');

  const qs = read('cv/QuickSwitch.tsx');
  assert.match(qs, /data-testid="qs-split-btn"/u);
  assert.match(qs, /e\.altKey && !e\.metaKey/u);

  const css = read('cv/split-pane.css');
  assert.doesNotMatch(css, /#[0-9a-fA-F]{3,8}\b/u, 'split-pane.css 禁止裸 hex');
  assert.doesNotMatch(css, /--badge-lift|--badge-safe|usePlatformBadge/u);
  assert.doesNotMatch(css, /@media\b/u, 'split-pane.css 不新增 @media 断点，全用 @container pane');
  assert.match(css, /@layer desktop/u);
  assert.match(css, /\[data-corner="bottom-right"\][\s\S]*padding-right:\s*var\(--wm-clear\)/u);
  assert.match(css, /\[data-corner="other"\][\s\S]*padding-right:\s*0/u);
  assert.match(css, /\.side\.a-side\.mini\.split-mini[\s\S]*width:\s*52px/u);
  assert.match(css, /\.wt-tab\.in-pane:not\(\.on\)[\s\S]*background:\s*var\(--wt-tab-pane-bg\)[\s\S]*color:\s*var\(--wt-tab-pane-ink\)[\s\S]*font-weight:\s*var\(--fw-medium\)/u);
  assert.doesNotMatch(css, /\.wt-tab\.in-pane:not\(\.on\)\s*\{\s*color:\s*var\(--t1\)/u, '在屏未聚焦副窗格签不应与激活签同为 --t1');
  assert.match(css, /\.sp-hd\s*\{[^}]*background:\s*var\(--pane-head-idle\)[^}]*color:\s*var\(--pane-head-idle-ink\)/u);
  assert.match(css, /\.sp-hd\.is-focused\s*\{[^}]*background:\s*var\(--pane-head-focus\)/u);
  assert.match(css, /@container pane \(min-width:\s*500px\)/u, '分屏专项 3 签从 500px 起内联显示');
  assert.match(css, /\.sp-pdrop-wrap/u, '分屏窄于 500px 折叠为下拉菜单');
  const chrome = read('cv/SplitChrome.tsx');
  assert.match(chrome, /id: 'chat', sub: '', label: '对话'[\s\S]*id: 'brief', sub: '\/brief', label: '简报'[\s\S]*id: 'memory', sub: '\/memory', label: '记忆'/u);
  assert.doesNotMatch(chrome, /id: 'rail'/u, '分屏头统一为 3 页签，不再保留独立 rail 页签');
  assert.match(chrome, /data-testid=\{`split-pane-tab-drop-\$\{pane\.id\}`\}/u);
});

test('分屏窗格路由 1 帧过渡隔离：切焦或点顶栏标签时绝不把错配顶层 loc 传进另一页', async () => {
  const splitMod = await import('../client/src/cv/splitLayout.ts');
  assert.equal(typeof splitMod.resolvePaneLocation, 'function', 'splitLayout 必须导出 resolvePaneLocation');

  const p1 = { id: 'p1', target: { kind: 'topic', key: 't-demo' } };
  const p2 = { id: 'p2', target: { kind: 'project', key: 'p-alpha' } };
  const p2Brief = { id: 'p2', target: { kind: 'project', key: 'p-alpha', sub: '/brief' } };
  const p1Query = { id: 'p1', target: { kind: 'topic', key: 't-demo', search: '?seq=3' } };
  const cache = new Map();

  // 场景 A：点右格窗格 2，focusedPaneId 已切 p2，但顶层 loc 仍停留在 /topics/t-demo
  const staleTopicLoc = { pathname: '/topics/t-demo', search: '', hash: '', state: null, key: 'k-topic' };
  const locForP2 = splitMod.resolvePaneLocation(p2, 'p2', staleTopicLoc, cache);
  assert.equal(locForP2.pathname, '/projects/p-alpha', '点右格 1 帧过渡期内 p2 必须保持自己的专项路径');
  assert.notEqual(locForP2, staleTopicLoc);
  assert.equal(splitMod.resolvePaneLocation(p2, 'p2', staleTopicLoc, cache), locForP2, '同一目标必须复用缓存对象保持引用稳定');

  // 场景 B：点顶栏标签 2，顶层 loc 已切 /projects/p-alpha，但 focusedPaneId 仍在 p1
  const newProjLoc = { pathname: '/projects/p-alpha', search: '', hash: '', state: null, key: 'k-proj' };
  const locForP1 = splitMod.resolvePaneLocation(p1, 'p1', newProjLoc, cache);
  assert.equal(locForP1.pathname, '/topics/t-demo', '点顶栏标签 1 帧过渡期内 p1 必须保持自己的话题路径');
  assert.notEqual(locForP1, newProjLoc);

  // 场景 C：pathname 一致但 search 不一致时也不透传顶层 loc
  const otherSearchLoc = { pathname: '/topics/t-demo', search: '?seq=9', hash: '', state: null, key: 'k-q9' };
  const locForP1Q = splitMod.resolvePaneLocation(p1Query, 'p1', otherSearchLoc, cache);
  assert.equal(locForP1Q.pathname, '/topics/t-demo');
  assert.equal(locForP1Q.search, '?seq=3');
  assert.notEqual(locForP1Q, otherSearchLoc);

  // 场景 D：聚焦且 pathname/search 均一致时直接复用顶层 loc（保留 hash/key）
  const matchedBriefLoc = { pathname: '/projects/p-alpha/brief', search: '', hash: '#bo-timeline', state: null, key: 'k-brief' };
  assert.equal(splitMod.resolvePaneLocation(p2Brief, 'p2', matchedBriefLoc, cache), matchedBriefLoc);

  // 场景 E：非聚焦格不透传顶层 loc
  const nonFocusedLoc = splitMod.resolvePaneLocation(p2Brief, 'p1', matchedBriefLoc, cache);
  assert.notEqual(nonFocusedLoc, matchedBriefLoc);
  assert.equal(nonFocusedLoc.pathname, '/projects/p-alpha/brief');

  // Shell.tsx 必须接入 resolvePaneLocation，不能仅凭 pane.id === splitState.focusedPaneId 透传 loc
  const shell = read('cv/Shell.tsx');
  assert.doesNotMatch(shell, /if\s*\(\s*pane\.id\s*===\s*splitState\.focusedPaneId\s*\)\s*return\s+loc\s*;/u);
  assert.match(shell, /resolvePaneLocation\s*\(\s*pane,\s*splitState\.focusedPaneId,\s*loc,\s*paneLocCache\.current\s*\)/u);
});

test('ProjectPage 与 TopicPage 跨路由防御：非本页路径绝不误触发跳回看板 /', async () => {
  const projMod = await import('../client/src/cv/projectData.ts');
  const topicMod = await import('../client/src/cv/topicSlot.ts');
  assert.equal(typeof projMod.projectKeyOfPath, 'function', 'projectData 必须导出 projectKeyOfPath');
  assert.equal(typeof topicMod.shouldTreatTopicMissing, 'function', 'topicSlot 必须导出 shouldTreatTopicMissing');

  // 专项路径解析：仅 /projects/<非空key> 才解出 key，绝不把话题或根路径当作专项 key
  assert.equal(projMod.projectKeyOfPath('/projects/p-alpha'), 'p-alpha');
  assert.equal(projMod.projectKeyOfPath('/projects/p-alpha/brief'), 'p-alpha');
  assert.equal(projMod.projectKeyOfPath('/topics/t-demo'), '');
  assert.equal(projMod.projectKeyOfPath('/projects/'), '');
  assert.equal(projMod.projectKeyOfPath('/'), '');

  // 话题路径缺失判定
  const baseTopicCheck = {
    hasTopic: false,
    snapReady: true,
    snapLive: true,
    fetchWanted: false,
    turnsLoading: false,
    turnsError: false,
    hasTurnsTopic: false,
  };
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/projects/p-alpha' }), false, '专项路径传进话题页绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/' }), false, '看板路径传进话题页绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/' }), false, '空 key 话题路径绝不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/t-gone', fetchWanted: true }), false, '?fetch=1 取回归档话题时不判缺失');
  assert.equal(topicMod.shouldTreatTopicMissing({ ...baseTopicCheck, pathname: '/topics/t-gone' }), true, '线上确认话题不存在时才判缺失');

  // 源码守卫：ProjectPage 不再混入顶层 useParams().key，且在 !rawProj 跳转前以 !key 早返回拦截非专项路径
  const projSrc = read('cv/ProjectPage.tsx');
  assert.doesNotMatch(projSrc, /useParams\s*\(/u, 'ProjectPage 禁止读顶层 useParams 混入话题 key');
  assert.match(projSrc, /const key:\s*string\s*=\s*projectKeyOfPath\(loc\.pathname\);/u);
  const guardPos = projSrc.indexOf('if (!key) return null;');
  const navPos = projSrc.indexOf('if (!rawProj)');
  assert.ok(guardPos > 0 && navPos > guardPos, 'ProjectPage 必须在 !rawProj 跳转之前拦截空 key');

  const topicSrc = read('cv/TopicPage.tsx');
  assert.match(topicSrc, /shouldTreatTopicMissing\s*\(/u);
  assert.match(topicSrc, /if\s*\(\s*!key\s*\)\s*return\s+null\s*;/u);
});

test('WorkTabBar 分屏态点已在屏标签（含看板）直接切焦并同步地址栏，不绕路延迟导航', () => {
  const barSrc = read('cv/WorkTabBar.tsx');
  assert.match(barSrc, /focusSplitPane\s*\(/u, 'WorkTabBar 必须直接调用 focusSplitPane 切焦已在屏窗格');
  assert.match(barSrc, /paneId:\s*p\.id/u, 'paneBadgeMap 必须记录对应窗格 paneId');
  assert.match(barSrc, /data-target-pane=\{boardPaneBadge\?\.paneId\}/u, '顶栏看板按钮在分屏态也必须直切对应窗格焦点');
  assert.match(barSrc, /e\.currentTarget\.getAttribute\('data-target-pane'\)/u, '点击已在屏标签通过 data-target-pane 直接切焦');
});

test('分屏态双击关闭预览签与常驻签均走 closeTabSynced 自动补位或缩格', () => {
  const perm1 = { type: 'topic', key: 't1' };
  const preview2 = { type: 'topic', key: 't2', preview: true };
  const perm3 = { type: 'topic', key: 't3' };
  const split2 = {
    ...createInitialSplitState({ kind: 'topic', key: 't1' }),
    mode: 'split-2',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 't1' } },
      { id: 'p2', target: { kind: 'topic', key: 't2' } },
    ],
    focusedPaneId: 'p2',
  };

  // 关闭在屏预览签且有未上屏相邻签 t3：移除预览签并自动顺补进 p2，保持双开
  const filled = closeTabAcrossPanesPure(split2, [perm1, preview2, perm3], preview2);
  assert.equal(filled.state.mode, 'split-2');
  assert.equal(paneTargetId(filled.state.panes[1].target), 'topic:t3');
  assert.deepEqual(filled.nextTabs, [perm1, perm3]);

  // 关闭在屏预览签且无未上屏候补：移除预览签并自动从双开收缩为单屏
  const shrunkPreview = closeTabAcrossPanesPure(split2, [perm1, preview2], preview2);
  assert.equal(shrunkPreview.state.mode, 'single');
  assert.equal(shrunkPreview.state.panes.length, 1);
  assert.equal(paneTargetId(shrunkPreview.state.panes[0].target), 'topic:t1');
  assert.deepEqual(shrunkPreview.nextTabs, [perm1]);

  // 关闭在屏常驻签且无未上屏候补：移除常驻签并自动收缩为单屏，保留另一格预览签
  const shrunkPerm = closeTabAcrossPanesPure(split2, [perm1, preview2], perm1);
  assert.equal(shrunkPerm.state.mode, 'single');
  assert.equal(shrunkPerm.state.panes.length, 1);
  assert.equal(paneTargetId(shrunkPerm.state.panes[0].target), 'topic:t2');
  assert.deepEqual(shrunkPerm.nextTabs, [preview2]);

  // 关闭未上屏预览签：只移出标签栏，分屏窗格原样不变
  const offscreenPreview = { type: 'topic', key: 't4', preview: true };
  const untouched = closeTabAcrossPanesPure(split2, [perm1, { type: 'topic', key: 't2' }, offscreenPreview], offscreenPreview);
  assert.equal(untouched.state, split2);
  assert.deepEqual(untouched.nextTabs, [perm1, { type: 'topic', key: 't2' }]);

  // 源码守卫：双击回调无 preview 分支，直接调用 closeTabSynced
  const barSrc = read('cv/WorkTabBar.tsx');
  const dbl = barSrc.match(/const onDoubleClickTab = \(tb: WorkTab, e: React\.MouseEvent\): void => \{[\s\S]*?\n\s*\};/u);
  assert.ok(dbl, 'WorkTabBar 应保留 onDoubleClickTab');
  assert.match(dbl[0], /closeTabSynced\(tb\);/u);
  assert.doesNotMatch(dbl[0], /tb\.preview|promoteWorkTab/u);
});

test('非焦点底贴分屏自动跟随（S8）：在屏停底继续跟新输出，已读游标严格只归聚焦格', () => {
  assert.equal(shouldAutoFollowPull({ restored: true, follow: true, paneActive: true }), true, '在屏且停在底部时应跟随（不要求 paneFocused）');
  assert.equal(shouldAutoFollowPull({ restored: true, follow: false, paneActive: true }), false, '用户上翻看历史后不强拉');
  assert.equal(shouldAutoFollowPull({ restored: true, follow: true, paneActive: false }), false, '保活隐藏格不拉滚动条');
  assert.equal(shouldAutoFollowPull({ restored: false, follow: true, paneActive: true }), false, '尚未恢复定位前不提前拉底');

  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: true, paneFocused: true }), true);
  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: true, paneFocused: false }), false, '非聚焦格绝不推进读游标');
  assert.equal(shouldAdvanceReadCursor({ pageVisible: false, paneActive: true, paneFocused: true }), false, '后台标签页不推进读游标');
  assert.equal(shouldAdvanceReadCursor({ pageVisible: true, paneActive: false, paneFocused: true }), false, '保活隐藏格不推进读游标');
});

test('分屏路由保留 query 与 hash（#13）：管家、专项与话题往返解析/反序列化/隔离 location 零丢失', () => {
  const b = parsePaneTarget('/butler?seq=18#m-18');
  assert.deepEqual(b, { kind: 'butler', search: '?seq=18', hash: '#m-18' });
  assert.equal(paneTargetPath(b), '/butler?seq=18#m-18');
  assert.equal(paneTargetSearch(b), '?seq=18');
  assert.equal(paneTargetHash(b), '#m-18');
  assert.deepEqual(parseTargetObj(b), b);

  const p = parsePaneTarget('/projects/p-alpha/brief', '?turn=5', '#bo-timeline');
  assert.deepEqual(p, { kind: 'project', key: 'p-alpha', sub: '/brief', search: '?turn=5', hash: '#bo-timeline' });
  assert.equal(paneTargetPath(p), '/projects/p-alpha/brief?turn=5#bo-timeline');
  assert.deepEqual(parseTargetObj(p), p);

  const cache = new Map();
  const topLoc = { pathname: '/topics/t-1', search: '', hash: '', state: null, key: 'top' };
  const loc1 = resolvePaneLocation({ id: 'p2', target: p }, 'p1', topLoc, cache);
  const loc2 = resolvePaneLocation({ id: 'p2', target: { ...p, search: '?turn=6' } }, 'p1', topLoc, cache);
  assert.equal(loc1.search, '?turn=5');
  assert.equal(loc1.hash, '#bo-timeline');
  assert.notEqual(loc1.key, loc2.key, '不同 query 参数的合成 location key 必须区分');
});

test('分屏非焦点静默替换（#14）与归档保活豁免（#15）：不抢焦点、不误删后台取回中的归档话题', () => {
  const split2 = {
    ...createInitialSplitState({ kind: 'topic', key: 't1' }),
    mode: 'split-2',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 't1' } },
      { id: 'p2', target: { kind: 'topic', key: 't-old', search: '?fetch=1' } },
    ],
    focusedPaneId: 'p1',
  };

  // #15：顶层在 t1（无 fetch），非聚焦格 p2 正在 ?fetch=1 取回 t-old，另有一个后台请求 t-bg
  const keep = collectFetchingTopicKeys('/topics/t1', '', split2.panes, new Set(['t-bg']));
  assert.ok(keep?.has('t-old') && keep?.has('t-bg'));
  const prunedPanes = pruneSplitPanesPure(split2, new Set(['t1']), new Set(), keep, true);
  assert.equal(prunedPanes.panes.length, 2, '非聚焦格正在取回的归档话题不得被快照裁剪');
  const prunedTabs = pruneTabs(
    [{ type: 'topic', key: 't1' }, { type: 'topic', key: 't-old' }, { type: 'topic', key: 't-gone' }],
    new Set(['t1']),
    new Set(),
    keep,
    true,
  );
  assert.deepEqual(prunedTabs.map((t) => t.key), ['t1', 't-old']);

  // #14：非聚焦格 p2 取回完毕去掉 ?fetch=1，preserveFocus=true 原地更新 p2 且不抢 p1 焦点
  const silent = openInPanePure(split2, { kind: 'topic', key: 't-old' }, { paneId: 'p2', preserveFocus: true, flashIfAlreadyOpen: false });
  assert.equal(silent.state.focusedPaneId, 'p1', '非聚焦格静默替换绝不抢焦点');
  assert.equal(paneTargetSearch(silent.state.panes[1].target), '');

  // #14：p1 已是看板，非聚焦格 p2 缺失话题静默回退 '/' 时直接关掉 p2 而不产生双看板或抢焦点
  const boardAndGone = {
    ...createInitialSplitState({ kind: 'board' }),
    mode: 'split-2',
    panes: [
      { id: 'p1', target: { kind: 'board' } },
      { id: 'p2', target: { kind: 'topic', key: 't-gone' } },
    ],
    focusedPaneId: 'p1',
  };
  const fallback = openInPanePure(boardAndGone, { kind: 'board' }, { paneId: 'p2', preserveFocus: true, flashIfAlreadyOpen: false });
  assert.equal(fallback.state.mode, 'single');
  assert.equal(fallback.state.panes.length, 1);
  assert.equal(fallback.state.focusedPaneId, 'p1');
});

test('批量关闭标签同步分屏（#16）与单屏最大化防卡死（#18）', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
    { type: 'topic', key: 't3' },
    { type: 'topic', key: 't4' },
  ];
  const split3 = {
    ...createInitialSplitState({ kind: 'topic', key: 't1' }),
    mode: 'split-3',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 't1' } },
      { id: 'p2', target: { kind: 'topic', key: 't2' } },
      { id: 'p3', target: { kind: 'topic', key: 't3' } },
    ],
    focusedPaneId: 'p2',
    maximizedPaneId: 'p1',
  };

  // 关闭其他标签（只留 t1）：p2、p3 被清理收缩回单屏，且 maximizedPaneId 归零不死锁
  const closeOthers = closeBatchTabsAcrossPanesPure(split3, tabs, new Set(['topic:t2', 'topic:t3', 'topic:t4']));
  assert.equal(closeOthers.state.mode, 'single');
  assert.equal(closeOthers.state.panes.length, 1);
  assert.equal(paneTargetId(closeOthers.state.panes[0].target), 'topic:t1');
  assert.equal(closeOthers.state.maximizedPaneId, null, '收缩回单屏必须清空 maximizedPaneId');
  assert.deepEqual(closeOthers.nextTabs.map((t) => t.key), ['t1']);

  // 关闭右侧标签（保留 t1、t2，关掉 t3、t4）：无候补可填 p3，三开收缩为双开
  const closeRight = closeBatchTabsAcrossPanesPure(split3, tabs, new Set(['topic:t3', 'topic:t4']));
  assert.equal(closeRight.state.mode, 'split-2');
  assert.deepEqual(closeRight.state.panes.map((p) => paneTargetId(p.target)), ['topic:t1', 'topic:t2']);

  // 关闭全部标签：全部退回单屏看板，标签清空
  const closeAll = closeBatchTabsAcrossPanesPure(split3, tabs, new Set(['topic:t1', 'topic:t2', 'topic:t3', 'topic:t4']));
  assert.equal(closeAll.state.mode, 'single');
  assert.equal(closeAll.state.panes[0].target.kind, 'board');
  assert.equal(closeAll.state.maximizedPaneId, null);
  assert.equal(closeAll.nextTabs.length, 0);

  // #18：pruneSplitPanesPure 与 parseStoredSplitState 收缩为单屏时必须清除 maximizedPaneId
  const pruned = pruneSplitPanesPure(split3, new Set(['t1']), new Set(), undefined, true);
  assert.equal(pruned.mode, 'single');
  assert.equal(pruned.maximizedPaneId, null, '裁剪回单屏绝不残留 maximizedPaneId');
  const restoredSingle = parseStoredSplitState(JSON.stringify({
    mode: 'single',
    split2Dir: 'row',
    panes: [{ id: 'p1', target: { kind: 'topic', key: 't1' } }],
    focusedPaneId: 'p1',
    maximizedPaneId: 'p1',
  }));
  assert.equal(restoredSingle?.maximizedPaneId, null, '反序列化单屏状态绝不带入 maximizedPaneId');
});

test('跨平台 Alt+方向键防劫持（#17）与程序滚动不误转正预览签（#19）', () => {
  const bareAltLeft = { key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const shiftAltLeft = { key: 'ArrowLeft', code: 'ArrowLeft', altKey: true, ctrlKey: false, metaKey: false, shiftKey: true };
  assert.deepEqual(matchSplitShortcut(bareAltLeft, false, true), { type: 'focus-dir', dir: 'left' }, 'macOS Option+← 切焦');
  assert.equal(matchSplitShortcut(bareAltLeft, false, false), null, 'Win/Linux 裸 Alt+← 放行给浏览器后退');
  assert.deepEqual(matchSplitShortcut(shiftAltLeft, false, false), { type: 'focus-dir', dir: 'left' }, 'Win/Linux 用 Alt+Shift+← 切焦');

  // #19：自动贴底/续载等程序滚动（即使在进页 5 秒后）绝不误转正预览签；真实用户输入 + >40px 才转正
  const tracker = createPreviewScrollTracker(40, 800);
  const scroller = {};
  assert.equal(tracker.onScroll(scroller, 0, 1000), false);
  assert.equal(tracker.onScroll(scroller, 600, 6000), false, '5 秒后程序自动滚到底绝不误转正');
  tracker.markUserInput(6100, scroller, 600);
  assert.equal(tracker.onScroll(scroller, 580, 6200), false, '滚动不足 40px 暂不转正');
  assert.equal(tracker.onScroll(scroller, 520, 6300), true, '用户主动滚动超过 40px 才转正');
  assert.equal(tracker.onScroll(scroller, 100, 8000), false, '超出用户输入时间窗后的程序滚动只刷新基准不转正');
});

test('分屏 36px 窗格头「⋯」更多菜单能力判定（1B）', () => {
  assert.equal(paneMoreCapabilities({ kind: 'board' }).showButton, false, '看板窗格不画更多按钮');
  assert.equal(paneMoreCapabilities({ kind: 'topic', hasTarget: false }).showButton, false, '未加载出话题实体时不画更多按钮');

  const topicCaps = paneMoreCapabilities({
    kind: 'topic',
    hasTarget: true,
    hasDrawer: true,
    hasHeadAction: true,
    canPin: true,
    canRename: true,
    canOpenProject: true,
    hasFeishuUrl: true,
    hasSession: true,
    canCopyLink: true,
  });
  assert.equal(topicCaps.showButton, true);
  for (const need of ['headAction', 'drawer', 'pin', 'rename', 'toProject', 'openFeishu', 'session', 'copyLink']) {
    assert.ok(topicCaps.items.includes(need), `话题更多菜单应包含 ${need}`);
  }

  const projCaps = paneMoreCapabilities({
    kind: 'project',
    hasTarget: true,
    canNewTopic: true,
    canRename: true,
    canAvatar: true,
    hasSession: true,
    hasProjectOps: true,
    canCopyLink: true,
  });
  assert.equal(projCaps.showButton, true);
  for (const need of ['newTopic', 'rename', 'avatar', 'session', 'projectOps', 'copyLink']) {
    assert.ok(projCaps.items.includes(need), `专项更多菜单应包含 ${need}`);
  }

  const butlerCaps = paneMoreCapabilities({
    kind: 'butler',
    hasMembers: true,
    canNewTopic: true,
    hasSession: true,
    canCopyLink: true,
  });
  assert.equal(butlerCaps.showButton, true);
  for (const need of ['members', 'newTopic', 'session', 'copyLink']) {
    assert.ok(butlerCaps.items.includes(need), `管家更多菜单应包含 ${need}`);
  }
});

test('一次性深链参数（?seq/?turn/?switch/?collab）消费后静默清理：分屏切焦不再重复跳楼或重弹换模型面板', () => {
  // 精准剥离一次性参数，保留非一次性参数（rail/f）与 hash
  assert.equal(
    stripOneShotSearchParams({ pathname: '/topics/t1', search: '?seq=12&rail=files', hash: '#m-12' }, ['seq', 'turn']),
    '/topics/t1?rail=files#m-12',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/topics/t1', search: '?turn=t1:3&seq=3', hash: '' }, ['seq', 'turn']),
    '/topics/t1',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/projects/p1/chat', search: '?switch=1&f=open', hash: '' }, ['switch']),
    '/projects/p1/chat?f=open',
  );
  assert.equal(
    stripOneShotSearchParams({ pathname: '/butler', search: '?collab=c9', hash: '' }, ['collab']),
    '/butler',
  );
  // 不含目标参数时返回 null，避免无意义 replace 循环
  assert.equal(stripOneShotSearchParams({ pathname: '/topics/t1', search: '?rail=files', hash: '' }, ['seq', 'turn']), null);
  assert.equal(stripOneShotSearchParams({ pathname: '/topics/t1', search: '', hash: '' }, ['switch']), null);

  // 分屏双开演练：p1 带 ?seq=12&switch=1 打开，消费并静默 replace 清理后，切焦 p2 再切回 p1 时 location.search 为空
  const s0 = {
    ...createInitialSplitState({ kind: 'topic', key: 't1', search: '?seq=12&switch=1' }),
    mode: 'split-2',
    panes: [
      { id: 'p1', target: { kind: 'topic', key: 't1', search: '?seq=12&switch=1' } },
      { id: 'p2', target: { kind: 'topic', key: 't2' } },
    ],
    focusedPaneId: 'p1',
  };
  const cache = new Map();
  const topLoc1 = { pathname: '/topics/t1', search: '?seq=12&switch=1', hash: '', state: null, key: 'k-1' };
  const p1InitialLoc = resolvePaneLocation(s0.panes[0], 'p1', topLoc1, cache);
  const afterSeq = stripOneShotSearchParams(p1InitialLoc, ['seq', 'turn']);
  assert.equal(afterSeq, '/topics/t1?switch=1');
  const tAfterSeq = parsePaneTarget('/topics/t1', '?switch=1');
  assert.ok(tAfterSeq);
  const s1 = openInPanePure(s0, tAfterSeq, { paneId: 'p1', preserveFocus: true, flashIfAlreadyOpen: false }).state;
  const afterSwitch = stripOneShotSearchParams({ pathname: '/topics/t1', search: paneTargetSearch(s1.panes[0].target), hash: '' }, ['switch']);
  assert.equal(afterSwitch, '/topics/t1');
  const tClean = parsePaneTarget('/topics/t1');
  assert.ok(tClean);
  const s2 = openInPanePure(s1, tClean, { paneId: 'p1', preserveFocus: true, flashIfAlreadyOpen: false }).state;

  // 切焦到 p2 再切回 p1，p1 不再携带 ?seq 或 ?switch
  const focusedP2 = openInPanePure(s2, { kind: 'topic', key: 't2' }).state;
  assert.equal(focusedP2.focusedPaneId, 'p2');
  const backP1 = openInPanePure(focusedP2, { kind: 'topic', key: 't1' }).state;
  assert.equal(backP1.focusedPaneId, 'p1');
  assert.equal(paneTargetSearch(backP1.panes[0].target), '');
  const backLoc = resolvePaneLocation(backP1.panes[0], 'p1', { pathname: '/topics/t1', search: '', hash: '', state: null, key: 'k-back' }, cache);
  assert.equal(backLoc.search, '');

  // 接线与预览签不误转正守卫
  const fw = read('cv/useFeedWindow.ts');
  assert.match(fw, /stripOneShotSearchParams\(location,\s*\['seq',\s*'turn'\]\)/u);
  assert.match(fw, /stripOneShotSearchParams\(location,\s*\['collab'\]\)/u);
  assert.match(fw, /paneNavRef\.current\(cleanUrl,\s*\{\s*replace:\s*true\s*\}\)/u);
  const cfg = read('cv/ConfigBar.tsx');
  assert.match(cfg, /stripOneShotSearchParams\(loc,\s*\['switch'\]\)/u);
  assert.match(cfg, /paneNav\(cleanUrl,\s*\{\s*replace:\s*true\s*\}\)/u);
  const shell = read('cv/Shell.tsx');
  assert.match(shell, /const samePaneTarget:\s*boolean\s*=\s*paneTargetId\(target\)\s*===\s*paneTargetId\(pane\.target\);/u);
  assert.match(shell, /if\s*\(wt && !\(samePaneTarget && options\?\.replace\)\)\s*openWorkTabPermanent\(wt\);/u, '同目标静默 replace 清理 query 不得把预览签误转正');
});

test('SplitPaneMoreMenu 键盘漫游、焦点回落与菜单区防穿透双击最大化', () => {
  // 键盘漫游纯函数：上下回绕、Home/End、首入聚焦与空列表安全
  assert.equal(nextMenuFocusIndex(-1, 4, 'ArrowDown'), 0);
  assert.equal(nextMenuFocusIndex(-1, 4, 'ArrowUp'), 3);
  assert.equal(nextMenuFocusIndex(0, 4, 'ArrowDown'), 1);
  assert.equal(nextMenuFocusIndex(3, 4, 'ArrowDown'), 0);
  assert.equal(nextMenuFocusIndex(0, 4, 'ArrowUp'), 3);
  assert.equal(nextMenuFocusIndex(2, 4, 'Home'), 0);
  assert.equal(nextMenuFocusIndex(1, 4, 'End'), 3);
  assert.equal(nextMenuFocusIndex(1, 4, 'Enter'), null);
  assert.equal(nextMenuFocusIndex(0, 0, 'ArrowDown'), null);

  // SplitPaneMoreMenu 与 SplitChrome 下拉 Portal 接线守卫
  const menu = read('cv/SplitPaneMoreMenu.tsx');
  assert.match(menu, /nextMenuFocusIndex\(/u, '菜单必须用 nextMenuFocusIndex 驱动上下键与 Home/End 漫游');
  assert.match(menu, /onKeyDown=\{onPopKeyDown\}/u, '菜单容器绑定键盘漫游监听');
  assert.match(menu, /if \(e\.key === 'Escape'\)[\s\S]{0,120}close\(\{\s*restoreFocus:\s*true\s*\}\)/u, 'Esc 关闭菜单并将焦点交回触发按钮');
  assert.match(menu, /if \(e\.key === 'Tab'\)[\s\S]{0,120}close\(\{\s*restoreFocus:\s*true\s*\}\)/u, 'Tab 关闭菜单并将焦点交回触发按钮');
  assert.match(menu, /openRef\.current = false;/u, '外部点击同步置位避免 blur 抢焦');
  assert.match(menu, /onDoubleClick=\{\(e: React\.MouseEvent\) => e\.stopPropagation\(\)\}/u, '触发钮与菜单根容器均阻断双击冒泡防窗格最大化');

  const chrome = read('cv/SplitChrome.tsx');
  const pdropStart = chrome.indexOf('className="wt-menu sp-pdrop-menu"');
  const pdropEnd = chrome.indexOf('{PROJ_SUB_TABS.map', pdropStart);
  assert.ok(pdropStart > 0 && pdropEnd > pdropStart);
  assert.match(chrome.slice(pdropStart, pdropEnd), /onDoubleClick=\{\(e: React\.MouseEvent\) => e\.stopPropagation\(\)\}/u, '窄窗格专项下拉菜单阻断双击冒泡');
});

test('弹层与模态框内聚焦输入框按 Option+W 不误关底层工作签，正文输入框仍正常响应', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
  ];
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const tab1Evt = { key: '¡', code: 'Digit1', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };

  // 模拟弹层内与普通页面内元素
  const makeTarget = (matchedSelector) => ({
    closest: (sel) => (matchedSelector && sel.includes(matchedSelector) ? {} : null),
  });
  assert.equal(isInModalOverlay(makeTarget('[role="dialog"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[aria-modal="true"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[role="alertdialog"]')), true);
  assert.equal(isInModalOverlay(makeTarget('[role="menu"]')), true);
  assert.equal(isInModalOverlay(makeTarget('.sp-more-pop')), true);
  assert.equal(isInModalOverlay(makeTarget('[data-radix-popper-content-wrapper]')), true);
  assert.equal(isInModalOverlay(makeTarget('.lb')), true);
  assert.equal(isInModalOverlay(makeTarget(null)), false);
  assert.equal(isInModalOverlay(null), false);

  // 弹层内输入框按 Option+W / Option+1 一律拦截放行，不误关底层工作签
  assert.equal(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, true), null, '弹层输入框内 Option+W 不关闭底层标签');
  assert.equal(matchTabShortcut(tab1Evt, tabs, 'topic:t1', true, false, true), null, '弹层打开时 Option+数字不切底层标签');
  // 正常话题正文输入框（非弹层）仍照常关闭当前工作签
  assert.deepEqual(
    matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, false),
    { type: 'close', tab: { type: 'topic', key: 't1' } },
  );

  // WorkTabBar 接线守卫
  const bar = read('cv/WorkTabBar.tsx');
  assert.match(bar, /const inOverlay:\s*boolean\s*=\s*isInModalOverlay\(e\.target,\s*document\)\s*\|\|\s*isInModalOverlay\(document\.activeElement\);/u);
  assert.match(bar, /if \(inOverlay\) return;/u, '弹层打开或聚焦其中时提前拦截分屏与标签快捷键');
  assert.match(bar, /matchTabShortcut\(e,\s*tabs,\s*shortcutActiveId,\s*mac,\s*editing,\s*inOverlay\)/u);
});

test('保活隐藏页与 inert/aria-hidden 内的确认框或抽屉不锁死当前页快捷键，当前可见模态弹层仍拦截 Option+W', () => {
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
  ];
  const wEvt = { key: '∑', code: 'KeyW', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };
  const tab2Evt = { key: '™', code: 'Digit2', altKey: true, ctrlKey: false, metaKey: false, shiftKey: false };

  // 最小 DOM 树模拟器：真实支持 closest、getAttribute、querySelector 与 querySelectorAll
  const matchesSingle = (node, sel) => {
    const s = sel.trim();
    if (!s) return false;
    if (s.startsWith('.')) return (node.classes ?? []).includes(s.slice(1));
    const attr = /^\[([^=\]]+)(?:="([^"]*)")?\]$/u.exec(s);
    if (attr) {
      const val = node.attrs?.[attr[1]];
      if (attr[2] === undefined) return val !== undefined && val !== null;
      return val === attr[2];
    }
    return false;
  };
  const matchesAny = (node, selectorList) => selectorList.split(',').some((s) => matchesSingle(node, s));
  const mkNode = ({ classes = [], attrs = {}, hidden = false, inert = false } = {}, children = []) => {
    const node = {
      classes,
      attrs: { ...(inert ? { inert: '' } : {}), ...attrs },
      hidden,
      inert,
      parent: null,
      children,
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
      closest(sel) {
        let cur = this;
        while (cur) {
          if (matchesAny(cur, sel)) return cur;
          cur = cur.parent;
        }
        return null;
      },
    };
    for (const c of children) c.parent = node;
    return node;
  };
  const mkDoc = (root) => {
    const walk = (n, out) => {
      out.push(n);
      for (const c of n.children) walk(c, out);
    };
    const all = [];
    walk(root, all);
    return {
      querySelector: (sel) => all.find((n) => matchesAny(n, sel)) ?? null,
      querySelectorAll: (sel) => all.filter((n) => matchesAny(n, sel)),
    };
  };

  // 场景 1：保活隐藏页（.kp-off + inert + aria-hidden）里留着未点掉的停止确认与抽屉，当前可见页按键不受影响
  const hiddenConfirm = mkNode({ attrs: { role: 'alertdialog' } });
  const hiddenModal = mkNode({ attrs: { role: 'dialog', 'aria-modal': 'true' } });
  const hiddenModalInput = mkNode();
  hiddenModal.children.push(hiddenModalInput);
  hiddenModalInput.parent = hiddenModal;
  const hiddenPane = mkNode({ classes: ['kp', 'kp-off'], attrs: { 'aria-hidden': 'true' }, inert: true }, [
    hiddenConfirm,
    hiddenModal,
  ]);
  const activeInput = mkNode();
  const activePane = mkNode({ classes: ['kp'] }, [activeInput]);
  const docHiddenOnly = mkDoc(mkNode({}, [hiddenPane, activePane]));

  const inHiddenDoc = isInModalOverlay(activeInput, docHiddenOnly);
  assert.equal(inHiddenDoc, false, '保活隐藏页里的 alertdialog / aria-modal 不得锁死当前页快捷键');
  assert.deepEqual(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, inHiddenDoc), { type: 'close', tab: tabs[0] });
  assert.deepEqual(matchTabShortcut(tab2Evt, tabs, 'topic:t1', true, false, inHiddenDoc), { type: 'switch', tab: tabs[1] });
  assert.equal(isInModalOverlay(hiddenModalInput, docHiddenOnly), false, '隐藏保活页内的残余焦点节点也不得误拦当前页');

  // 场景 2：仅标记 [inert] 或 [aria-hidden="true"] 的容器内残留模态框同样排除
  const inertWrap = mkNode({ inert: true }, [mkNode({ attrs: { 'aria-modal': 'true' } })]);
  assert.equal(isInModalOverlay(activeInput, mkDoc(mkNode({}, [inertWrap, activePane]))), false);
  const ariaHiddenWrap = mkNode({ attrs: { 'aria-hidden': 'true' } }, [mkNode({ attrs: { 'aria-modal': 'true' } })]);
  assert.equal(isInModalOverlay(activeInput, mkDoc(mkNode({}, [ariaHiddenWrap, activePane]))), false);

  // 场景 3：当前可见模态弹层（即使排在隐藏保活页之后）仍必须拦截 Option+W / Option+2
  const visibleModal = mkNode({ attrs: { role: 'dialog', 'aria-modal': 'true' } });
  const docWithVisibleModal = mkDoc(mkNode({}, [hiddenPane, activePane, visibleModal]));
  assert.equal(isInModalOverlay(activeInput, docWithVisibleModal), true, '当前可见 aria-modal 必须继续拦截整页快捷键');
  assert.equal(matchTabShortcut(wEvt, tabs, 'topic:t1', true, true, true), null);

  // 场景 4：分屏另一格可见的内联 role="alertdialog"（非 aria-modal）——焦点在确认条内拦，在另一格不误拦
  const confirmBtn = mkNode();
  const inlineConfirm = mkNode({ attrs: { role: 'alertdialog' } }, [confirmBtn]);
  const leftPane = mkNode({ classes: ['kp'] }, [inlineConfirm]);
  const rightInput = mkNode();
  const rightPane = mkNode({ classes: ['kp'] }, [rightInput]);
  const docSplit = mkDoc(mkNode({}, [leftPane, rightPane]));
  assert.equal(isInModalOverlay(confirmBtn, docSplit), true, '焦点在内联确认框内时仍应拦截 Option+W');
  assert.equal(isInModalOverlay(rightInput, docSplit), false, '另一分屏窗格有内联确认框时不得锁死当前窗格快捷键');
});

test('macOS Control+W 关签、中文输入法空闲态 keyCode=229 放行物理快捷键与 CSS/零尺寸隐藏模态框防死锁', async () => {
  const wt = await import('../client/src/cv/workTabs.ts');
  const tabs = [
    { type: 'topic', key: 't1' },
    { type: 'topic', key: 't2' },
    { type: 'butler', key: 'butler' },
  ];

  // 1. macOS Control+W：普通浏览态与输入框聚焦态均关闭当前工作签；非 macOS 放行给浏览器原生 Ctrl+W
  const ctrlW = { key: 'w', code: 'KeyW', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false };
  const ctrlWCodeMissing = { key: '\u0017', code: '', altKey: false, ctrlKey: true, metaKey: false, shiftKey: false };
  assert.deepEqual(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, false, false), { type: 'close', tab: tabs[1] }, 'macOS 浏览态 Control+W 应关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, true, false), { type: 'close', tab: tabs[1] }, 'macOS 输入框聚焦态 Control+W 应关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(ctrlWCodeMissing, tabs, 'butler:butler', true, false, false), { type: 'close', tab: tabs[2] }, '缺少 code 但收到 Ctrl+W 控制字符时仍应关闭');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, '', true, false, false), null, '停在看板页时 Control+W 不关闭工作签');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', true, true, true), null, '可见弹层内 Control+W 不误关底层签');
  assert.equal(wt.matchTabShortcut({ ...ctrlW, shiftKey: true }, tabs, 'topic:t2', true, false, false), null, 'Ctrl+Shift+W 不误触发关签');
  assert.equal(wt.matchTabShortcut({ ...ctrlW, altKey: true }, tabs, 'topic:t2', true, false, false), null, 'Ctrl+Option+W 不误触发关签');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', false, false, false), null, '非 macOS（Win/Linux）Ctrl+W 必须放行给浏览器');
  assert.equal(wt.matchTabShortcut(ctrlW, tabs, 'topic:t2', false, true, false), null, '非 macOS 输入框 Ctrl+W 必须放行给浏览器');

  // 2. 中文输入法空闲态（搜狗/苹果拼音未组字：isComposing=false, key='Process', keyCode=229, code='KeyW'）
  const imeIdleOptW = { key: 'Process', code: 'KeyW', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleCtrlW = { key: 'Process', code: 'KeyW', keyCode: 229, altKey: false, ctrlKey: true, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleOpt2 = { key: 'Process', code: 'Digit2', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleSplit = { key: 'Process', code: 'Backslash', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  const imeIdleAltHint = { key: 'Process', code: 'AltLeft', keyCode: 229, altKey: true, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false };
  assert.deepEqual(wt.matchTabShortcut(imeIdleOptW, tabs, 'topic:t1', true, false, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态 Option+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleOptW, tabs, 'topic:t1', true, true, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态输入框内 Option+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleCtrlW, tabs, 'topic:t1', true, true, false), { type: 'close', tab: tabs[0] }, '中文输入法空闲态输入框内 Control+W 必须关闭当前工作签');
  assert.deepEqual(wt.matchTabShortcut(imeIdleOpt2, tabs, 'topic:t1', true, false, false), { type: 'switch', tab: tabs[1] }, '中文输入法空闲态 Option+2 必须切签');
  assert.deepEqual(matchSplitShortcut(imeIdleSplit, false, true), { type: 'toggle-split-2' }, '中文输入法空闲态 Option+\\ 必须切换分屏');
  assert.equal(wt.isTabHintTrigger(imeIdleAltHint, false), true, '中文输入法空闲态按住 Option 应正常显示编号角标');

  // 真正正在组字中（isComposing=true 或无物理键码）一律放行，不打断输入法候选
  assert.equal(wt.matchTabShortcut({ ...imeIdleOptW, isComposing: true }, tabs, 'topic:t1', true, true, false), null, '真正组字期 Option+W 必须放行');
  assert.equal(wt.matchTabShortcut({ ...imeIdleCtrlW, isComposing: true }, tabs, 'topic:t1', true, true, false), null, '真正组字期 Control+W 必须放行');
  assert.equal(wt.matchTabShortcut({ ...imeIdleOptW, code: '' }, tabs, 'topic:t1', true, true, false), null, '缺少物理键码的 Process/229 事件必须放行');
  assert.equal(matchSplitShortcut({ ...imeIdleSplit, isComposing: true }, false, true), null, '真正组字期分屏快捷键必须放行');
  assert.equal(wt.isTabHintTrigger({ ...imeIdleAltHint, isComposing: true }, false), false, '真正组字期不显示编号角标');

  // 3. CSS 类隐藏、Radix data-state="closed"、透明禁点与零尺寸/祖先隐藏的 aria-modal 不得锁死快捷键
  const mkDomEl = ({
    attrs = {},
    computed = {},
    rects = [{ width: 400, height: 300 }],
    bbox = { width: 400, height: 300 },
    checkVis,
    children = [],
  } = {}) => {
    const cs = { display: 'block', visibility: 'visible', opacity: '1', pointerEvents: 'auto', overflow: 'visible', ...computed };
    const view = { getComputedStyle: (target) => target.__cs ?? cs };
    const el = {
      nodeType: 1,
      attrs,
      __cs: cs,
      children,
      childElementCount: children.length,
      ownerDocument: { defaultView: view },
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
      closest(sel) {
        if (sel.includes('[data-state="closed"]') && this.attrs['data-state'] === 'closed') return this;
        if (sel.includes('[aria-modal="true"]') && this.attrs['aria-modal'] === 'true') return this;
        return null;
      },
      getClientRects: () => rects,
      getBoundingClientRect: () => bbox,
      ...(typeof checkVis === 'boolean' ? { checkVisibility: () => checkVis } : {}),
    };
    return el;
  };
  const activeTarget = { closest: () => null };
  const docWith = (...modals) => ({
    querySelector: () => modals[0] ?? null,
    querySelectorAll: () => modals,
  });

  // CSS class 设 display:none（无内联 style）
  const cssDisplayNone = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'none' }, rects: [], bbox: { width: 0, height: 0 }, checkVis: false });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssDisplayNone)), false, 'CSS display:none 隐藏的 aria-modal 不得锁死快捷键');

  // CSS class 设 visibility:hidden
  const cssVisHidden = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { visibility: 'hidden' }, checkVis: false });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssVisHidden)), false, 'CSS visibility:hidden 的 aria-modal 不得锁死快捷键');

  // 透明且不可交互（opacity:0 + pointer-events:none）
  const cssFadeOut = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { opacity: '0', pointerEvents: 'none' } });
  assert.equal(isInModalOverlay(activeTarget, docWith(cssFadeOut)), false, 'opacity:0 且 pointer-events:none 的残留模态框不得锁死快捷键');

  // Radix 闭合态 data-state="closed"
  const radixClosed = mkDomEl({ attrs: { 'aria-modal': 'true', 'data-state': 'closed' } });
  assert.equal(isInModalOverlay(activeTarget, docWith(radixClosed)), false, 'data-state="closed" 的残留模态框不得锁死快捷键');

  // 祖先 CSS display:none 导致自身 getClientRects() 为空
  const ancestorHidden = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [], bbox: { width: 0, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(ancestorHidden)), false, '祖先 CSS display:none 导致的零渲染盒模态框不得锁死快捷键');

  // 零尺寸与零高度空模态壳（0×0 / 1440×0）
  const zeroBox = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [{ width: 0, height: 0 }], bbox: { width: 0, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroBox)), false, '0×0 无可见内容的空模态壳不得锁死快捷键');
  const zeroHeightBox = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'block' }, rects: [{ width: 1440, height: 0 }], bbox: { width: 1440, height: 0 } });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroHeightBox)), false, '1440×0 零高度空模态壳不得锁死快捷键');

  // 正例：真实可见模态框（含 0×0 overflow:visible 包装器内带可见子弹窗）仍必须拦截
  const realVisible = mkDomEl({ attrs: { 'aria-modal': 'true' }, computed: { display: 'flex' }, rects: [{ width: 480, height: 320 }], bbox: { width: 480, height: 320 }, checkVis: true });
  assert.equal(isInModalOverlay(activeTarget, docWith(realVisible)), true, '真实可见 aria-modal 仍必须拦截快捷键');
  const zeroWrapperWithChild = mkDomEl({
    attrs: { 'aria-modal': 'true' },
    computed: { display: 'block', overflow: 'visible' },
    rects: [{ width: 0, height: 0 }],
    bbox: { width: 0, height: 0 },
    children: [mkDomEl({ computed: { display: 'block' }, rects: [{ width: 320, height: 240 }], bbox: { width: 320, height: 240 } })],
  });
  assert.equal(isInModalOverlay(activeTarget, docWith(zeroWrapperWithChild)), true, '0×0 外壳内包含可见子弹窗时仍必须拦截快捷键');

  // 4. WorkTabBar 源码接线守卫：不再用裸 e.keyCode === 229 一刀切拦截，追踪 compositionstart/compositionend，且保留捕获阶段 preventDefault/stopPropagation
  const bar = read('cv/WorkTabBar.tsx');
  assert.doesNotMatch(bar, /e\.keyCode\s*===\s*229/u, 'WorkTabBar 不得用 e.keyCode === 229 一刀切拦截中文输入法空闲态快捷键');
  assert.match(bar, /compositionstart/u, 'WorkTabBar 应追踪真实 compositionstart/compositionend 组字态');
  assert.match(bar, /isShortcutBlockedByIme/u, 'WorkTabBar 应统一调用 isShortcutBlockedByIme 区分真实组字与中文输入法空闲态');

  // 5. composingRef 残留自愈与非快捷键跳过弹窗重排
  const mkKey = (extra = {}) => ({
    key: 'w', code: 'KeyW', keyCode: 87, altKey: false, ctrlKey: false, metaKey: false, shiftKey: false, isComposing: false, ...extra,
  });
  // 残留 composing=true 时，带 Alt/Ctrl/Meta 且非组字、非 229 立即自愈；真组字或 229 或无修饰键绝不误清
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ ctrlKey: true }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ metaKey: true, key: 'c', code: 'KeyC' }), true), true);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true, isComposing: true }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true, keyCode: 229 }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: false, ctrlKey: false, metaKey: false }), true), false);
  assert.equal(wt.shouldHealStaleComposing(mkKey({ altKey: true }), false), false);

  // 非快捷键跳过弹窗重排快筛：普通打字与复制粘贴等无关组合键一律 false，全部标签/分屏快捷键一律 true
  for (const nonShortcut of [
    mkKey({ key: 'a', code: 'KeyA' }),
    mkKey({ key: 'Enter', code: 'Enter' }),
    mkKey({ key: 'Backspace', code: 'Backspace' }),
    mkKey({ key: 'ArrowDown', code: 'ArrowDown' }),
    mkKey({ key: 'c', code: 'KeyC', metaKey: true }),
    mkKey({ key: 'v', code: 'KeyV', ctrlKey: true }),
    mkKey({ key: 'k', code: 'KeyK', metaKey: true }),
  ]) {
    assert.equal(wt.mightBeWorkBarShortcut(nonShortcut, true), false, `非快捷键应跳过重排：${JSON.stringify(nonShortcut)}`);
    assert.equal(wt.mightBeWorkBarShortcut(nonShortcut, false), false, `非快捷键(非mac)应跳过重排：${JSON.stringify(nonShortcut)}`);
  }
  for (const [ev, mac] of [
    [mkKey({ key: '∑', code: 'KeyW', altKey: true }), true],
    [mkKey({ key: 'w', code: 'KeyW', ctrlKey: true }), true],
    [mkKey({ key: 'Tab', code: 'Tab', ctrlKey: true }), false],
    [mkKey({ key: '1', code: 'Digit1', metaKey: true }), true],
    [mkKey({ key: '¡', code: 'Digit1', altKey: true }), true],
    [mkKey({ key: '«', code: 'Backslash', altKey: true }), true],
    [mkKey({ key: '!', code: 'Digit2', altKey: true, shiftKey: true }), true],
    [mkKey({ key: 'ArrowLeft', code: 'ArrowLeft', altKey: true }), true],
    [mkKey({ key: 'ArrowRight', code: 'ArrowRight', altKey: true, shiftKey: true }), false],
    [mkKey({ key: 'Enter', code: 'Enter', altKey: true, shiftKey: true }), true],
  ]) {
    assert.equal(wt.mightBeWorkBarShortcut(ev, mac), true, `有效快捷键必须放行进入匹配：${JSON.stringify(ev)}`);
  }
  assert.equal(wt.mightBeWorkBarShortcut(mkKey({ key: 'w', code: 'KeyW', ctrlKey: true }), false), false, '非 macOS Ctrl+W 不应走工作签逻辑');

  // WorkTabBar 接线守卫：onKey 与 onDown 均须在调用 isInModalOverlay 前先做快筛并自愈 composingRef
  assert.match(bar, /if \(shouldHealStaleComposing\(e, composingRef\.current\)\) composingRef\.current = false;/u);
  assert.match(bar, /if \(!mightBeWorkBarShortcut\(e, mac\)\) return;/u);
  const onKeyIdx = bar.indexOf('const onKey = (e: KeyboardEvent)');
  const fastIdx = bar.indexOf('mightBeWorkBarShortcut(e, mac)', onKeyIdx);
  const overlayIdx = bar.indexOf('isInModalOverlay(e.target, document)', onKeyIdx);
  assert.ok(onKeyIdx > 0 && fastIdx > onKeyIdx && overlayIdx > fastIdx, 'onKey 须在调用 isInModalOverlay 之前先用 mightBeWorkBarShortcut 跳过非快捷键');
});
