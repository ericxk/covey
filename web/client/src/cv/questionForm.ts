import type { QuestionItem, QuestionOption, QuestionView, SayFile, SnapshotTopic } from '@shared/api.interface';
import { opWords } from './opWords';
import { isRecommended } from './recommended';

/** 支持问题卡附件的最低后端数据约定版本 */
export const ANSWER_FILES_CONTRACT = 100;

/** 当前连接的 Covey 是否支持问题卡内上传与提交附件 */
export function questionAttachmentsSupported(webContract: number | null | undefined): boolean {
  return typeof webContract === 'number' && webContract >= ANSWER_FILES_CONTRACT;
}

/** 问题卡草稿附件槽键：按话题与题卡 token 隔离，整卡共享同一份附件列表 */
export function questionAttKey(topicKey: string, token: string): string {
  const tk: string = topicKey.trim();
  const tok: string = token.trim();
  return tk && tok ? `q:${tk}:${tok}` : '';
}

/** 一道题的回答：选项原文（多选是列表）、自己写的字，或 {skip: true}（不回答此题） */
export type AnswerValue = string | string[] | { skip: true };

/** 一道题现在的选择：点的选项、自己写的字、不回答此题、是不是点开了“都不合适，自己写” */
export interface QuestionChoice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}

export const NONE_CHOICE: QuestionChoice = { picked: [], typed: '', skip: false, other: false };

/** 问题卡提交时可携带的附件（新上传文件与历史复用图片） */
export interface AnswerMedia {
  files?: readonly SayFile[];
  reuseImages?: readonly string[];
}

export const isFreeQuestion = (q: QuestionItem): boolean => q.options.length === 0;

export function hasAnswerMedia(media?: AnswerMedia): boolean {
  return Boolean((media?.files && media.files.length > 0) || (media?.reuseImages && media.reuseImages.length > 0));
}

/** 将已上传文件与复用图片拼成与后端一致的附件摘要（如“附件：图片 1 张、文件 2 个”） */
export function attachmentSummaryLine(
  files?: readonly Pick<SayFile, 'mime'>[],
  reuseImages?: readonly string[],
): string {
  let images = reuseImages?.length ?? 0;
  let docs = 0;
  for (const f of files ?? []) {
    if ((f.mime || '').startsWith('image/')) images += 1;
    else docs += 1;
  }
  const parts: string[] = [];
  if (images > 0) parts.push(`图片 ${images} 张`);
  if (docs > 0) parts.push(`文件 ${docs} 个`);
  return parts.length ? `附件：${parts.join('、')}` : '';
}

/** 判断一道题是否已作答；单题模式下若卡内自由输入框未展开则认补充说明，展开时仅认输入框内容或纯附件 */
export function isQuestionItemAnswered(
  q: QuestionItem,
  c: QuestionChoice,
  opts: { single?: boolean; text?: string; hasMedia?: boolean } = {},
): boolean {
  if (c.skip || c.picked.length > 0) return true;
  if (c.typed.trim().length > 0) return true;
  if (opts.single) {
    const singleEditorOpen: boolean = !c.skip && (isFreeQuestion(q) || c.other);
    if (!singleEditorOpen && (opts.text ?? '').trim().length > 0) return true;
    if (opts.hasMedia) return true;
  }
  return false;
}

/** 切换某道题的“都不合适，自己写”态：单题切入时将已有补充说明迁入自由输入框并清空隐藏说明 */
export function nextWriteOwnState(
  items: readonly QuestionItem[],
  choices: Record<string, QuestionChoice>,
  note: string,
  q: QuestionItem,
): { choices: Record<string, QuestionChoice>; note: string } {
  const prev: QuestionChoice = choices[q.id] ?? NONE_CHOICE;
  if (prev.other) {
    return { choices: { ...choices, [q.id]: NONE_CHOICE }, note };
  }
  if (items.length === 1 && note.length > 0) {
    return {
      choices: { ...choices, [q.id]: { ...NONE_CHOICE, other: true, typed: note.trim() ? note : '' } },
      note: '',
    };
  }
  return { choices: { ...choices, [q.id]: { ...NONE_CHOICE, other: true } }, note };
}

/** 判断整张问题卡当前能否提交回答 */
export function isQuestionFormComplete(
  items: readonly QuestionItem[],
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  opts: { hasMedia?: boolean; attsReady?: boolean } = {},
): boolean {
  if (!items.length) return false;
  if (opts.attsReady === false) return false;
  const trimmedNote: string = note.trim();
  const hasMedia = Boolean(opts.hasMedia);
  if (items.length === 1) {
    return isQuestionItemAnswered(items[0], choiceOf(items[0]), {
      single: true,
      text: trimmedNote,
      hasMedia,
    });
  }
  const missing: number = items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choiceOf(q))).length;
  return missing === 0 || trimmedNote.length > 0;
}

/** 多题场景下“跳过题目，只发补充说明”是否可直接提交（写了补充说明或附带已完成附件均可） */
export function canSubmitSkipAll(
  note: string,
  opts: { hasMedia?: boolean; attsReady?: boolean } = {},
): boolean {
  if (opts.attsReady === false) return false;
  return note.trim().length > 0 || Boolean(opts.hasMedia);
}

function mediaPayloadFields(media?: AnswerMedia): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (media?.files?.length) out.files = [...media.files];
  if (media?.reuseImages?.length) out.reuse_images = [...media.reuseImages];
  return out;
}

function choiceAnswerValue(q: QuestionItem, c: QuestionChoice): AnswerValue {
  if (c.skip) return { skip: true };
  if (!c.picked.length) return c.typed.trim();
  return q.multiple ? c.picked : c.picked[0];
}

/**
 * 构造“提交回答”的 outbox answer 载荷：
 * - 单题纯附件提交时 answers 传 {}（绝不写空串），由后端按单题附件作答处理；
 * - 单题自由作答或“都不合适，自己写”时，文字写入 answers[q.id]，补充说明置空；
 * - 单题已选选项或勾选不回答时，补充说明走 note；
 * - 多题写了补充说明且全部题目均跳过时，传 skip: true 与 answers: {}。
 */
export function buildAnswerSubmitPayload(
  question: QuestionView,
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  const items: QuestionItem[] = question.questions;
  const trimmedNote: string = note.trim();
  const mediaPart = mediaPayloadFields(media);
  const single: boolean = items.length === 1;

  if (single) {
    const q: QuestionItem = items[0];
    const c: QuestionChoice = choiceOf(q);
    if (!c.skip && !c.picked.length) {
      const singleEditorOpen: boolean = isFreeQuestion(q) || c.other;
      const written: string = c.typed.trim() || (singleEditorOpen ? '' : trimmedNote);
      const answers: Record<string, AnswerValue> = written ? { [q.id]: written } : {};
      return { token: question.token, answers, note: '', ...mediaPart };
    }
    return {
      token: question.token,
      answers: { [q.id]: choiceAnswerValue(q, c) },
      note: trimmedNote,
      ...mediaPart,
    };
  }

  const answers: Record<string, AnswerValue> = {};
  for (const q of items) {
    const c: QuestionChoice = choiceOf(q);
    answers[q.id] = isQuestionItemAnswered(q, c) ? choiceAnswerValue(q, c) : { skip: true };
  }
  const allSkipped: boolean = items.every((q: QuestionItem) => {
    const v: AnswerValue = answers[q.id];
    return typeof v === 'object' && !Array.isArray(v) && v.skip === true;
  });
  if (allSkipped && (trimmedNote.length > 0 || hasAnswerMedia(media))) {
    return { token: question.token, skip: true, answers: {}, note: trimmedNote, ...mediaPart };
  }
  return { token: question.token, answers, note: trimmedNote, ...mediaPart };
}

/** 构造“跳过全部题目，只发补充说明 / 附件”的 outbox answer 载荷（answers 传 {}） */
export function buildSkipAllPayload(
  question: QuestionView,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  return {
    token: question.token,
    skip: true,
    answers: {},
    note: note.trim(),
    ...mediaPayloadFields(media),
  };
}

/** 构造一键“交给你定”的 outbox answer 载荷（可携带可选补充说明与附件） */
export function buildDelegatePayload(
  question: QuestionView,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> {
  return {
    token: question.token,
    delegate: true,
    note: note.trim(),
    ...mediaPayloadFields(media),
  };
}

/**
 * 返回一道题可用于“其余按推荐提交”的推荐选项：
 * - 严格要求后端显式标出 must_owner === false（排除一档高危、审批元数据、owner_asked 及旧版未下发标记的后端）；
 * - 单选必须恰好有 1 个推荐项；多选需至少有 1 个推荐项；自由回答题返回空。
 */
export function recommendedOptionsOf(q: QuestionItem): QuestionOption[] {
  if (q.must_owner !== false || !q.options.length) return [];
  const marked: QuestionOption[] = q.options.filter((o: QuestionOption) => isRecommended(o.label));
  if (!marked.length) return [];
  if (q.multiple) return marked;
  return marked.length === 1 ? marked : [];
}

export interface RemainingRecommendState {
  /** 多题且存在至少 1 道未答题，且全部未答题均非 must_owner 且有明确推荐项 */
  eligible: boolean;
  /** 将被按推荐自动填入的未答题数 */
  count: number;
  /** 是否因存在未答的一档高危 / owner_asked / 未标安全题而被阻止 */
  blockedByMustOwner: boolean;
}

/** 计算多题卡「其余按推荐提交」资格与剩余题数 */
export function remainingRecommendState(
  items: readonly QuestionItem[],
  choiceOf: (q: QuestionItem) => QuestionChoice,
): RemainingRecommendState {
  if (items.length <= 1) return { eligible: false, count: 0, blockedByMustOwner: false };
  const unanswered: QuestionItem[] = items.filter((q: QuestionItem) => !isQuestionItemAnswered(q, choiceOf(q)));
  if (!unanswered.length) return { eligible: false, count: 0, blockedByMustOwner: false };
  const blockedByMustOwner: boolean = unanswered.some((q: QuestionItem) => q.must_owner !== false);
  const eligible: boolean = !blockedByMustOwner && unanswered.every((q: QuestionItem) => recommendedOptionsOf(q).length > 0);
  return { eligible, count: unanswered.length, blockedByMustOwner };
}

/** 构造多题卡「其余按推荐提交」的 outbox answer 载荷：保留已答题目，其余安全未答题按推荐项填入；不满足资格时返回 null */
export function buildRestRecommendedPayload(
  question: QuestionView,
  choiceOf: (q: QuestionItem) => QuestionChoice,
  note: string,
  media?: AnswerMedia,
): Record<string, unknown> | null {
  const state: RemainingRecommendState = remainingRecommendState(question.questions, choiceOf);
  if (!state.eligible) return null;
  const filledChoice = (q: QuestionItem): QuestionChoice => {
    const cur: QuestionChoice = choiceOf(q);
    if (isQuestionItemAnswered(q, cur)) return cur;
    const rec: QuestionOption[] = recommendedOptionsOf(q);
    return { ...NONE_CHOICE, picked: rec.map((o: QuestionOption) => o.label) };
  };
  return buildAnswerSubmitPayload(question, filledChoice, note, media);
}

export interface QuestionHotkeyState {
  active: boolean;
  editable: boolean;
  modalOpen: boolean;
  noteFocused: boolean;
  interactiveFocused: boolean;
  totalQ: number;
  stepIdx: number;
  showAll: boolean;
  currentOptionCount: number;
  currentSkipped: boolean;
}

export type QuestionHotkeyAction =
  | { kind: 'pick'; optionIndex: number }
  | { kind: 'next' }
  | { kind: 'submit' }
  | { kind: 'skip'; advance: boolean };

export const CARD_INTERACTIVE_SELECTOR =
  'a[href], button, [role="button"], [role="link"], [role="menuitem"], [role="tab"], [role="switch"], [role="checkbox"], [role="radio"]';

export interface PointerFocusNode {
  closest?: (selector: string) => PointerFocusNode | null;
  contains?: (other: unknown) => boolean;
}

export interface CardPointerFocusTracker {
  markPointerTarget: (target: unknown) => void;
  onFocusIn: (target: unknown) => void;
  onFocusOut: (target: unknown, relatedTarget: unknown) => void;
  clear: () => void;
  isInteractiveKeyboardFocus: (activeEl: PointerFocusNode | null, cardEl: PointerFocusNode | null) => boolean;
}

/**
 * 追踪问题卡内按钮的焦点来源（不用 :focus-visible，Chromium 下鼠标点过的按钮一按键也会命中）：
 * - pointerdown 命中卡内按钮时记为鼠标焦点，按 Enter 继续走快捷键（下一题或提交）；
 * - 按 Tab、焦点移到别处或程序聚焦别的按钮时清掉标记，键盘 Tab 过去的焦点按 Enter 交还原生点击；
 *   切走窗口或标签页时 focusout 没有 relatedTarget，不算移走，切回来按 Enter 照常走快捷键。
 */
export function createCardPointerFocusTracker(): CardPointerFocusTracker {
  let marked: PointerFocusNode | null = null;
  const asNode = (v: unknown): PointerFocusNode | null =>
    v && typeof v === 'object' ? (v as PointerFocusNode) : null;
  const contains = (parent: PointerFocusNode | null, child: unknown): boolean => {
    if (!parent || !child) return false;
    if (parent === child) return true;
    return typeof parent.contains === 'function' ? parent.contains(child) : false;
  };
  return {
    markPointerTarget(target: unknown): void {
      const node = asNode(target);
      marked = node && typeof node.closest === 'function' ? node.closest(CARD_INTERACTIVE_SELECTOR) : null;
    },
    onFocusIn(target: unknown): void {
      if (!marked) return;
      if (!contains(marked, target)) marked = null;
    },
    onFocusOut(target: unknown, relatedTarget: unknown): void {
      if (!marked) return;
      if (relatedTarget && contains(marked, target) && !contains(marked, relatedTarget)) marked = null;
    },
    clear(): void {
      marked = null;
    },
    isInteractiveKeyboardFocus(activeEl: PointerFocusNode | null, cardEl: PointerFocusNode | null): boolean {
      const activeInteractive: PointerFocusNode | null =
        activeEl && typeof activeEl.closest === 'function' ? activeEl.closest(CARD_INTERACTIVE_SELECTOR) : null;
      if (!activeInteractive) return false;
      const fromCardPointer: boolean = Boolean(
        marked
        && activeInteractive === marked
        && contains(cardEl, activeInteractive),
      );
      return !fromCardPointer;
    },
  };
}

/**
 * 网页问题卡无修饰键快捷键分发（焦点不在输入框/文本域、浮层/弹窗与笔记栏内时生效）：
 * - 1~9：选中当前题对应选项；
 * - Enter：多题逐题模式非末题切下一题，否则提交回答（键盘聚焦按钮/选项/页签时不劫持，鼠标点选留下的卡内焦点照常走快捷键）；
 * - Esc：跳过当前题（多题逐题非末题自动切下一题，不关闭右侧笔记栏或手机笔记抽屉）。
 */
export function questionHotkeyAction(
  e: QuestionEditorKeyEvent & { defaultPrevented?: boolean },
  state: QuestionHotkeyState,
): QuestionHotkeyAction | null {
  if (!state.active || state.totalQ <= 0) return null;
  if (e.defaultPrevented || e.isComposing || e.keyCode === 229) return null;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return null;
  if (state.editable || state.modalOpen || state.noteFocused) return null;

  if (e.key >= '1' && e.key <= '9') {
    const optionIndex: number = Number(e.key) - 1;
    if (optionIndex >= state.currentOptionCount) return null;
    return { kind: 'pick', optionIndex };
  }
  if (e.key === 'Enter') {
    if (state.interactiveFocused) return null;
    if (state.totalQ > 1 && !state.showAll && state.stepIdx < state.totalQ - 1) {
      return { kind: 'next' };
    }
    return { kind: 'submit' };
  }
  if (e.key === 'Escape') {
    const canAdvance: boolean = state.totalQ > 1 && !state.showAll && state.stepIdx < state.totalQ - 1;
    return { kind: 'skip', advance: canAdvance && !state.currentSkipped };
  }
  return null;
}

export interface QuestionEditorKeyEvent {
  key: string;
  shiftKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  altKey: boolean;
  isComposing?: boolean;
  keyCode?: number;
}

/**
 * 卡内输入框 Enter 键分发：
 * - 输入法组字期间（isComposing / keyCode 229）绝不误提交；
 * - 手机或触控端按 Enter 一律换行，由按钮提交；
 * - 桌面端 ⌘/Ctrl+Enter 随时提交，Shift+Enter 换行；
 * - 桌面端未放大且单行时 Enter 提交，多行或放大态 Enter 换行。
 */
export function questionEditorEnterAction(
  e: QuestionEditorKeyEvent,
  opts: { desktop: boolean; expanded: boolean; multiLine: boolean },
): 'submit' | 'break' | null {
  if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return null;
  if (!opts.desktop) return 'break';
  const modOnly: boolean = (e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey;
  if (modOnly) return 'submit';
  const plain: boolean = !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey;
  if (plain && !opts.expanded && !opts.multiLine) return 'submit';
  return 'break';
}

/** 问题卡“已发出，等 Covey 处理…”状态行：等待超过 3 秒后逐秒显示已等时长 */
export function formatAnswerWaitLine(elapsedSec: number): string {
  const sec: number = Number.isFinite(elapsedSec) ? Math.floor(elapsedSec) : 0;
  if (sec <= 3) return opWords('waiting');
  if (sec < 60) return `${opWords('waiting')}（已等 ${sec} 秒）`;
  if (sec < 3600) {
    const min: number = Math.floor(sec / 60);
    const rem: number = sec % 60;
    return rem > 0
      ? `${opWords('waiting')}（已等 ${min} 分 ${rem} 秒）`
      : `${opWords('waiting')}（已等 ${min} 分钟）`;
  }
  const hr: number = Math.floor(sec / 3600);
  const remMin: number = Math.floor((sec % 3600) / 60);
  return remMin > 0
    ? `${opWords('waiting')}（已等 ${hr} 小时 ${remMin} 分钟）`
    : `${opWords('waiting')}（已等 ${hr} 小时）`;
}

/** 管家和负责人自己问的题不提供「不处理」按钮（后端同步拒绝），仅普通话题开放；负责人历史搁置题的恢复不受此限 */
export function canAsideQuestion(
  question: Pick<QuestionView, 'extras'> | null | undefined,
  topicKind?: SnapshotTopic['kind'],
): boolean {
  if (!question?.extras) return false;
  return topicKind !== 'butler' && topicKind !== 'lead';
}

/** 管家问题暂不支持「先等我」（后端拒绝 hold_auto），问题卡与看板保持一致不露出该按钮 */
export function canHoldAutoQuestion(
  question: Pick<QuestionView, 'auto_advance_holdable'> | null | undefined,
  topicKind?: SnapshotTopic['kind'],
): boolean {
  if (!question?.auto_advance_holdable) return false;
  return topicKind !== 'butler';
}

/** 管家支持多并行线并发，停管家须走底栏带 target_job_id 的停止按钮；问题卡内不提供空载荷停止入口，避免误停另一条线 */
export function canStopFromQuestion(topicKind?: SnapshotTopic['kind']): boolean {
  return topicKind !== 'butler';
}

/** 手机端问题卡「⋯ 更多操作」抽屉是否存在可用项；无任何项时隐藏触发按钮，避免空菜单 */
export function hasMobileQuestionMoreItems(opts: {
  single: boolean;
  delegatable: boolean;
  showAside: boolean;
  showStop: boolean;
}): boolean {
  return !opts.single || opts.delegatable || opts.showAside || opts.showStop;
}

export interface QuestionStopLabels {
  menuLabel: string;
  menuSub: string;
  desktopConfirmTitle: string;
  mobileConfirmText: string;
  foldedTitle: string;
}

/** 问题卡「⋯」停止入口与二次确认文案按角色对齐（负责人称「负责人当前任务」，普通话题称「话题」） */
export function questionStopLabels(topicKind?: SnapshotTopic['kind']): QuestionStopLabels {
  if (topicKind === 'lead') {
    return {
      menuLabel: '停止负责人当前任务',
      menuSub: '停掉负责人当前轮并一并收起这道问题',
      desktopConfirmTitle: '确认停止负责人当前任务？',
      mobileConfirmText: '停止负责人当前任务并一并收掉这道问题，确认继续吗？',
      foldedTitle: '已请求停止负责人当前任务',
    };
  }
  return {
    menuLabel: '停止话题',
    menuSub: '停掉当前轮并一并收起这道问题',
    desktopConfirmTitle: '确认停止当前话题？',
    mobileConfirmText: '停止当前话题并一并收掉这道问题，确认继续吗？',
    foldedTitle: '已请求停止话题',
  };
}
