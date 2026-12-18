import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '..');

function makeItem(id, opts = {}) {
  return {
    id,
    question: opts.question ?? `问题 ${id}？`,
    options: opts.options ?? [
      { label: '方案 A（推荐）', description: '不选会变慢' },
      { label: '方案 B' },
    ],
    multiple: opts.multiple ?? false,
    ...(opts.must_owner !== undefined ? { must_owner: opts.must_owner } : {}),
  };
}

function makeQuestion(items, token = 'tok1234567890abc') {
  return {
    token,
    topic_key: 't1',
    turn_key: 't1:2',
    questions: items,
    state: 'open',
    answer: null,
  };
}

test('questionHotkeyAction：1-9 选选项、Enter 下一题或提交、Esc 跳过当前题', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const baseKey = { shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 0 };
  const baseState = {
    active: true,
    editable: false,
    modalOpen: false,
    noteFocused: false,
    interactiveFocused: false,
    totalQ: 3,
    stepIdx: 0,
    showAll: false,
    currentOptionCount: 3,
    currentSkipped: false,
  };

  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: '1' }, baseState), { kind: 'pick', optionIndex: 0 });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: '3' }, baseState), { kind: 'pick', optionIndex: 2 });
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '4' }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: '0' }, baseState), null);

  // Enter：逐题非末题切下一题，末题/单题/展开全部提交
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, baseState), { kind: 'next' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, stepIdx: 2 }), { kind: 'submit' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, showAll: true }), { kind: 'submit' });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, totalQ: 1 }), { kind: 'submit' });

  // Esc：多题未跳过非末题跳过并步进；已跳过或末题/单题不越界
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, baseState), { kind: 'skip', advance: true });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, currentSkipped: true }), { kind: 'skip', advance: false });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, stepIdx: 2 }), { kind: 'skip', advance: false });
  assert.deepEqual(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, totalQ: 1 }), { kind: 'skip', advance: false });
});

test('questionHotkeyAction：输入框、IME、修饰键、弹窗、笔记栏焦点与普通按钮严格拦截', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const baseKey = { key: '1', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 0 };
  const baseState = {
    active: true,
    editable: false,
    modalOpen: false,
    noteFocused: false,
    interactiveFocused: false,
    totalQ: 2,
    stepIdx: 0,
    showAll: false,
    currentOptionCount: 2,
    currentSkipped: false,
  };

  assert.equal(F.questionHotkeyAction(baseKey, { ...baseState, active: false }), null);
  assert.equal(F.questionHotkeyAction(baseKey, { ...baseState, editable: true }), null);
  assert.equal(F.questionHotkeyAction(baseKey, { ...baseState, modalOpen: true }), null);
  assert.equal(F.questionHotkeyAction(baseKey, { ...baseState, noteFocused: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Escape' }, { ...baseState, noteFocused: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, key: 'Enter' }, { ...baseState, interactiveFocused: true }), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, isComposing: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, keyCode: 229 }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, metaKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, ctrlKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, altKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, shiftKey: true }, baseState), null);
  assert.equal(F.questionHotkeyAction({ ...baseKey, defaultPrevented: true }, baseState), null);
});

test('其余按推荐提交：保留已答题目、严格排除 must_owner 与旧版未标安全题', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const q1 = makeItem('q1', { must_owner: false });
  const q2 = makeItem('q2', {
    must_owner: false,
    multiple: true,
    options: [{ label: '指标（推荐）' }, { label: '日志（推荐）' }, { label: '明细' }],
  });
  const qHigh = makeItem('q3', { must_owner: true, question: '是否立即部署上线？' });
  const qLegacy = makeItem('q4'); // 旧后端未推 must_owner

  const empty = () => F.NONE_CHOICE;

  // 全安全多题：未答 2 题全部按推荐填入
  const safeQ = makeQuestion([q1, q2]);
  assert.deepEqual(F.remainingRecommendState([q1, q2], empty), { eligible: true, count: 2, blockedByMustOwner: false });
  const payloadAll = F.buildRestRecommendedPayload(safeQ, empty, '请加快处理');
  assert.deepEqual(payloadAll, {
    token: safeQ.token,
    answers: { q1: '方案 A（推荐）', q2: ['指标（推荐）', '日志（推荐）'] },
    note: '请加快处理',
  });

  // 已手选第 1 题选方案 B，其余按推荐填第 2 题
  const pickedFirst = (q) => (q.id === 'q1' ? { ...F.NONE_CHOICE, picked: ['方案 B'] } : F.NONE_CHOICE);
  assert.deepEqual(F.remainingRecommendState([q1, q2], pickedFirst), { eligible: true, count: 1, blockedByMustOwner: false });
  const payloadRest = F.buildRestRecommendedPayload(safeQ, pickedFirst, '');
  assert.deepEqual(payloadRest, {
    token: safeQ.token,
    answers: { q1: '方案 B', q2: ['指标（推荐）', '日志（推荐）'] },
    note: '',
  });

  // 含未答的一档高危 / owner_asked（must_owner: true）：严格拒绝
  const mixedQ = makeQuestion([q1, qHigh]);
  assert.deepEqual(F.remainingRecommendState([q1, qHigh], empty), { eligible: false, count: 2, blockedByMustOwner: true });
  assert.equal(F.buildRestRecommendedPayload(mixedQ, empty, ''), null);

  // 用户亲自答完高危题后，剩余安全题可按推荐提交且保留高危题手选答案
  const answeredHigh = (q) => (q.id === 'q3' ? { ...F.NONE_CHOICE, picked: ['方案 B'] } : F.NONE_CHOICE);
  assert.deepEqual(F.remainingRecommendState([q1, qHigh], answeredHigh), { eligible: true, count: 1, blockedByMustOwner: false });
  assert.deepEqual(F.buildRestRecommendedPayload(mixedQ, answeredHigh, ''), {
    token: mixedQ.token,
    answers: { q1: '方案 A（推荐）', q3: '方案 B' },
    note: '',
  });

  // 旧版后端未下发 must_owner：保守拦截
  const legacyQ = makeQuestion([q1, qLegacy]);
  assert.equal(F.remainingRecommendState([q1, qLegacy], empty).eligible, false);
  assert.equal(F.buildRestRecommendedPayload(legacyQ, empty, ''), null);

  // 全部已答完或单题：不显示“其余按推荐提交”
  const answeredBoth = (q) => ({ ...F.NONE_CHOICE, picked: [q.options[0].label] });
  assert.equal(F.remainingRecommendState([q1, q2], answeredBoth).eligible, false);
  assert.equal(F.remainingRecommendState([q1], empty).eligible, false);
});

test('Ctrl/Cmd+Shift+J 与 owner_ledger waiting_keys 顺序跳转', async () => {
  const P = await import(resolve(root, 'client/src/cv/projectData.ts'));
  const S = await import(resolve(root, 'server/modules/workbench/workbench.shapes.ts'));

  // asksOf 透传去重 waiting_keys，超 500 条上限时显式标 waiting_keys_truncated
  assert.deepEqual(
    S.asksOf({ waiting: 2, stopped: 0, stuck: 0, waiting_keys: ['t2', ' ', 't1', 't2'] }),
    { waiting: 2, stopped: 0, stuck: 0, waiting_keys: ['t2', 't1'] },
  );
  assert.deepEqual(S.asksOf({ waiting: 1, stopped: 0, stuck: 0 }), { waiting: 1, stopped: 0, stuck: 0 });
  const overCap = S.asksOf({
    waiting: 505,
    stopped: 0,
    stuck: 0,
    waiting_keys: Array.from({ length: 505 }, (_, i) => `t-${i}`),
  });
  assert.equal(overCap?.waiting_keys?.length, 500);
  assert.equal(overCap?.waiting_keys_truncated, true);

  const makeTopic = (key, number, updatedAt) => ({
    key,
    number,
    kind: 'topic',
    title: `话题 ${number}`,
    status: 'waiting',
    updated_at: updatedAt,
    board: 'waiting',
  });
  const snap = {
    topics: [makeTopic('t1', 1, 100), makeTopic('t2', 2, 200), makeTopic('t3', 3, 300)],
    projects: [],
    questions: [
      { token: 'a', topic_key: 't1', turn_key: 't1:1', questions: [], state: 'open', answer: null },
      { token: 'b', topic_key: 't2', turn_key: 't2:1', questions: [], state: 'open', answer: null },
      { token: 'c', topic_key: 't3', turn_key: 't3:1', questions: [], state: 'open', answer: null },
    ],
    // owner_ledger 顺序为 t3 -> ghost -> t1，t2 补在末尾
    asks: { waiting: 3, stopped: 0, stuck: 0, waiting_keys: ['t3', 'ghost-deleted', 't1'] },
  };
  assert.deepEqual(
    P.orderedWaitingTopics(snap, 1000).map((t) => t.key),
    ['t3', 't1', 't2'],
  );

  // 不在等待队列中：跳第 1 个（t3）
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: '' }).topic?.key, 't3');
  // 循环跳转：t3 -> t1 -> t2 -> t3
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't3' }).topic?.key, 't1');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't1' }).topic?.key, 't2');
  assert.equal(P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't2' }).topic?.key, 't3');
  // 跳过刚刚在途提交答题的 t1；若当前就在刚答完的 t1 上，仍跳到队列里的下一个（t2）而非重置回首项 t3
  assert.equal(
    P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't3', pendingTopicKeys: new Set(['t1']) }).topic?.key,
    't2',
  );
  assert.equal(
    P.nextWaitingTopic(snap, 1000, { currentTopicKey: 't1', pendingTopicKeys: new Set(['t1']) }).topic?.key,
    't2',
  );
  // 模拟 overlaySnapshot 已将刚答完的 t1 乐观移出 waiting 状态（但 asks.waiting_keys 仍含 t1 锚点），仍顺延跳到 t2
  const overlaidSnap = {
    ...snap,
    topics: snap.topics.map((t) => (t.key === 't1' ? { ...t, status: 'running', board: 'running' } : t)),
    questions: snap.questions.filter((q) => q.topic_key !== 't1'),
  };
  assert.equal(P.nextWaitingTopic(overlaidSnap, 1000, { currentTopicKey: 't1' }).topic?.key, 't2');
  // 仅剩当前话题：返回 stay；空列表：返回 empty
  const singleSnap = { ...snap, topics: [snap.topics[0]], questions: [snap.questions[0]], asks: { waiting: 1, stopped: 0, stuck: 0, waiting_keys: ['t1'] } };
  assert.equal(P.nextWaitingTopic(singleSnap, 1000, { currentTopicKey: 't1' }).kind, 'stay');
  assert.equal(P.nextWaitingTopic(singleSnap, 1000, { currentTopicKey: 't1', pendingTopicKeys: new Set(['t1']) }).kind, 'empty');
  assert.equal(P.nextWaitingTopic({ topics: [], projects: [], questions: [] }, 1000).kind, 'empty');

  // 快捷键匹配（含按住连发 repeat 拦截）
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false }), true);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'j', code: 'KeyJ', metaKey: false, ctrlKey: true, shiftKey: true, altKey: false }), true);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false, repeat: true }), false);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: true, shiftKey: true, altKey: false }), false);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: false, altKey: false }), false);
  assert.equal(P.isJumpNextWaitingShortcut({ key: 'J', code: 'KeyJ', metaKey: true, ctrlKey: false, shiftKey: true, altKey: false, isComposing: true }), false);
});

test('createCardPointerFocusTracker：按焦点来源区分 Enter（鼠标点选走快捷键，Tab 焦点交原生，换题清标记）', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const makeNode = (interactive = false, children = []) => {
    const node = {
      closest(sel) {
        if (interactive && sel.includes('button')) return node;
        return null;
      },
      contains(target) {
        return target === node || children.some((c) => c === target || c.contains?.(target));
      },
    };
    return node;
  };
  const opt1 = makeNode(true);
  const opt1Label = { closest: () => opt1, contains: (x) => x === opt1Label };
  const opt2 = makeNode(true);
  const tab0 = makeNode(true);
  const outsideBtn = makeNode(true);
  const card = makeNode(false, [opt1, opt2, tab0]);

  const tracker = F.createCardPointerFocusTracker();
  const baseKey = { key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, keyCode: 0 };
  const singleState = {
    active: true,
    editable: false,
    modalOpen: false,
    noteFocused: false,
    totalQ: 1,
    stepIdx: 0,
    showAll: false,
    currentOptionCount: 2,
    currentSkipped: false,
  };

  // 1) 鼠标点击选项 1（命中内部文本节点）-> 按 Enter 仍走快捷键提交，不取消选中
  tracker.markPointerTarget(opt1Label);
  tracker.onFocusIn(opt1);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt1, card), false);
  assert.deepEqual(
    F.questionHotkeyAction(baseKey, { ...singleState, interactiveFocused: tracker.isInteractiveKeyboardFocus(opt1, card) }),
    { kind: 'submit' },
  );

  // 2) Tab 移到选项 2 -> 清掉鼠标焦点标记 -> 按 Enter 交还原生点击（返回 null，不提交）
  tracker.clear();
  tracker.onFocusOut(opt1, opt2);
  tracker.onFocusIn(opt2);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt2, card), true);
  assert.equal(
    F.questionHotkeyAction(baseKey, { ...singleState, interactiveFocused: tracker.isInteractiveKeyboardFocus(opt2, card) }),
    null,
  );

  // 3) Shift+Tab 回到曾点过的选项 1 -> 依然算键盘焦点，Enter 交还原生点击
  tracker.onFocusOut(opt2, opt1);
  tracker.onFocusIn(opt1);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt1, card), true);

  // 4) 鼠标点页签 0 -> 键盘数字换题清标记并将焦点移回卡片容器 -> 再按 Enter 走下一题而非点旧页签
  tracker.markPointerTarget(tab0);
  tracker.onFocusIn(tab0);
  assert.equal(tracker.isInteractiveKeyboardFocus(tab0, card), false);
  tracker.clear();
  assert.equal(tracker.isInteractiveKeyboardFocus(card, card), false);
  assert.deepEqual(
    F.questionHotkeyAction(baseKey, { ...singleState, totalQ: 3, stepIdx: 1, interactiveFocused: tracker.isInteractiveKeyboardFocus(card, card) }),
    { kind: 'next' },
  );

  // 5) 卡外按钮即使被标记也绝不算卡内鼠标焦点，Enter 交还卡外按钮原生点击
  tracker.markPointerTarget(outsideBtn);
  assert.equal(tracker.isInteractiveKeyboardFocus(outsideBtn, card), true);
});

test('createCardPointerFocusTracker：切走窗口（focusout 无 relatedTarget）不清鼠标焦点标记，切回来 Enter 照常提交', async () => {
  const F = await import(resolve(root, 'client/src/cv/questionForm.ts'));
  const opt = { closest: (sel) => (sel.includes('button') ? opt : null), contains: (x) => x === opt };
  const other = { closest: (sel) => (sel.includes('button') ? other : null), contains: (x) => x === other };
  const card = { closest: () => null, contains: (x) => x === card || x === opt || x === other };
  const tracker = F.createCardPointerFocusTracker();

  tracker.markPointerTarget(opt);
  tracker.onFocusIn(opt);
  tracker.onFocusOut(opt, null);
  tracker.onFocusIn(opt);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt, card), false);

  tracker.onFocusOut(opt, other);
  tracker.onFocusIn(opt);
  assert.equal(tracker.isInteractiveKeyboardFocus(opt, card), true);
});

test('UI 守卫：按钮文字包在 span 内、手机端不出快捷键提示、Esc 与弹层门控且 CSS 合规', () => {
  const qSrc = readFileSync(resolve(root, 'client/src/cv/Question.tsx'), 'utf8');
  const qInputSrc = readFileSync(resolve(root, 'client/src/cv/QuestionInput.tsx'), 'utf8');
  const cfgSrc = readFileSync(resolve(root, 'client/src/cv/ConfigBar.tsx'), 'utf8');
  const shellSrc = readFileSync(resolve(root, 'client/src/cv/Shell.tsx'), 'utf8');
  const cssSrc = readFileSync(resolve(root, 'client/src/cv/chat-v4.css'), 'utf8');

  assert.match(qSrc, /data-testid="question-rest-recommended"[\s\S]*?<span>其余按推荐提交<\/span>/u);
  assert.match(qSrc, /desktop && !readonly \? \(\s*<div className="q-hotkey-hint"/u);
  assert.doesNotMatch(qSrc, /<kbd>/u);
  assert.match(qSrc, /closest\('\.gnr-rail, \.note-msheet'\)/u);
  assert.match(qSrc, /\[data-note-mode="overlay"\]/u);
  // 焦点在任意选项或页签按钮上时按焦点来源区分 Enter：仅鼠标点选过的卡内按钮继续走快捷键，键盘 Tab 焦点交还原生点击；键盘换题后将焦点移回卡片容器
  assert.doesNotMatch(qSrc, /!activeEl\.closest\('\.qc \.opt, \.qc \.q-step-tab'\)/u);
  assert.doesNotMatch(qSrc, /:focus-visible/u);
  assert.match(qSrc, /onPointerDownCapture=\{/u);
  assert.match(qSrc, /createCardPointerFocusTracker\(/u);
  assert.match(qSrc, /cardRef\.current\?\.focus\(\{\s*preventScroll:\s*true\s*\}\)/u);
  assert.match(qSrc, /pendingAdvanceRef\.current/u);
  // 题非 open 时在提前返回前立刻关闭快捷键活动态
  assert.match(qSrc, /if \(!question \|\| question\.state !== 'open'\)\s*\{\s*hotkeyRef\.current\.active = false;/u);
  // 卡内更多菜单与换配置弹层接入 watchPopDismiss 阻止 Esc 外泄，且热键门控识别展开中的弹层
  assert.match(qInputSrc, /watchPopDismiss\(/u);
  assert.match(cfgSrc, /watchPopDismiss\(/u);
  assert.match(qSrc, /'\.q-more-pop, \.q-more-confirm, \.cfg-pop/u);
  // 键盘按数字选单选直接立即步进，不走 180ms 延迟
  assert.match(qSrc, /cur\.pickOption\(cur\.curQ, cur\.stepIdx, option, true\)/u);
  assert.match(shellSrc, /isJumpNextWaitingShortcut/u);
  assert.match(shellSrc, /if \(isEditableElement\(e\.target\) \|\| isEditableElement\(activeEl\)\) return;/u);
  assert.match(shellSrc, /nextWaitingTopic/u);
  const hotkeyBlock = cssSrc.match(/\.cv \.q-hotkey-hint\s*\{[^}]*\}/u);
  assert.ok(hotkeyBlock, 'chat-v4.css 应定义 .cv .q-hotkey-hint');
  assert.doesNotMatch(hotkeyBlock[0], /#[0-9a-fA-F]{3,8}/u);
});
