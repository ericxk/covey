/**
 * Covey 2.0 完整直接答题纯逻辑（零 React/DOM 依赖，单测直接核验）：
 * - 支持单选、多选、自由输入、多题一卡（不限题数）、每题“都不合适，自己写”与“不回答此题”、整卡补充说明；
 * - 绝不预选第一项；按 token 存/读/清浏览器本地草稿，并支持别处答掉后把未提交草稿格式化复制；
 * - 严格按附录 A6 #5 构造 6 种互斥 answer 操作载荷。
 */
import {
  validateAnswerNote,
  type AnswerFieldValue,
  type AnswerMap,
  type AnswerOpParams,
  type QuestionEntity,
  type QuestionOptionDto,
  type QuestionSubItemDto,
} from '@v2/shared';

export interface QuestionItemChoice {
  picked: string[];
  typed: string;
  skip: boolean;
  other: boolean;
}

export const EMPTY_CHOICE: QuestionItemChoice = Object.freeze({
  picked: [],
  typed: '',
  skip: false,
  other: false,
}) as QuestionItemChoice;

export interface QuestionDraft {
  token: string;
  choices: Record<string, QuestionItemChoice>;
  note: string;
  updatedAt: number;
}

export interface KeyValueStorageLike {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

const DRAFT_STORAGE_PREFIX = 'covey.v2.qdraft:';
const RECOMMENDED_SUFFIX_RE = /(?:\s*(?:（推荐）|\(推荐\)|\(Recommended\)))\s*$/iu;

/** 解析提交 payload.answers 时该子题对应的键（对齐后端 answers.py 与附录 A3 #3：id -> question -> header -> 序号兜底）。 */
export function resolveSubQuestionKey(subQ: QuestionSubItemDto, index: number): string {
  const id = typeof subQ.id === 'string' ? subQ.id.trim() : '';
  if (id) return id;
  const question = typeof subQ.question === 'string' ? subQ.question.trim() : '';
  if (question) return question;
  const header = typeof subQ.header === 'string' ? subQ.header.trim() : '';
  if (header) return header;
  return String(index);
}

/** 从 QuestionEntity 提取规范化子题列表（若 questions 缺失则退化为单道自由输入题，绝不虚构选项）。 */
export function normalizeSubQuestions(question: QuestionEntity): readonly QuestionSubItemDto[] {
  if (Array.isArray(question.questions) && question.questions.length > 0) {
    return question.questions;
  }
  return [
    {
      id: question.title || question.token,
      header: '',
      question: question.title || '请给出你的决定或回复',
      options: [],
      multiple: false,
      must_owner: false,
    },
  ];
}

export function isOptionRecommended(opt: QuestionOptionDto): boolean {
  return Boolean(opt.recommended) || RECOMMENDED_SUFFIX_RE.test(opt.label);
}

/** 界面展示时去掉末尾重复的“（推荐）”字样（旁侧独立渲染推荐徽章），提交时仍严格传 opt.label 原文。 */
export function displayOptionLabel(label: string): string {
  const stripped = label.replace(RECOMMENDED_SUFFIX_RE, '').trim();
  return stripped || label;
}

export function isFreeTextSubQuestion(subQ: QuestionSubItemDto): boolean {
  return !Array.isArray(subQ.options) || subQ.options.length === 0;
}

export function getChoice(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  qKey: string,
): QuestionItemChoice {
  return choices[qKey] ?? EMPTY_CHOICE;
}

export function isSubQuestionAnswered(
  subQ: QuestionSubItemDto,
  choice: QuestionItemChoice,
): boolean {
  if (choice.skip) return true;
  if (choice.picked.length > 0) return true;
  if (choice.typed.trim().length > 0) return true;
  void subQ;
  return false;
}

/** 绝不预选第一项：空表单返回 false；补充说明超长时不可提交；单题或多题需全部处理或填写补充说明才能提交。 */
export function canSubmitQuestionForm(
  subQuestions: readonly QuestionSubItemDto[],
  choices: Readonly<Record<string, QuestionItemChoice>>,
  note: string,
): boolean {
  if (subQuestions.length === 0) return false;
  if (validateAnswerNote(note) !== null) return false;
  const trimmedNote = note.trim();
  if (subQuestions.length === 1) {
    const q = subQuestions[0];
    const key = resolveSubQuestionKey(q, 0);
    const c = getChoice(choices, key);
    if (isSubQuestionAnswered(q, c)) return true;
    return trimmedNote.length > 0;
  }
  const missing = subQuestions.filter((q, idx) => {
    const key = resolveSubQuestionKey(q, idx);
    return !isSubQuestionAnswered(q, getChoice(choices, key));
  }).length;
  return missing === 0 || trimmedNote.length > 0;
}

export function canSubmitSkipWithNote(note: string): boolean {
  return note.trim().length > 0 && validateAnswerNote(note) === null;
}

export function canSubmitDelegateWithNote(note: string): boolean {
  return validateAnswerNote(note) === null;
}

/** 切换某道题的选项（单选再点可取消，多选独立勾选，自动清除 skip/other）。 */
export function toggleOptionChoice(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  subQ: QuestionSubItemDto,
  qKey: string,
  optionLabel: string,
): Record<string, QuestionItemChoice> {
  const cur = getChoice(choices, qKey);
  const exists = cur.picked.includes(optionLabel);
  const nextPicked = subQ.multiple
    ? exists
      ? cur.picked.filter((x) => x !== optionLabel)
      : [...cur.picked, optionLabel]
    : exists
      ? []
      : [optionLabel];
  return {
    ...choices,
    [qKey]: { picked: nextPicked, typed: '', skip: false, other: false },
  };
}

/** 切换某道题的“都不合适，自己写”模式。 */
export function toggleWriteOwnChoice(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  qKey: string,
): Record<string, QuestionItemChoice> {
  const cur = getChoice(choices, qKey);
  if (cur.other) {
    return {
      ...choices,
      [qKey]: { picked: [], typed: '', skip: false, other: false },
    };
  }
  return {
    ...choices,
    [qKey]: { picked: [], typed: cur.typed, skip: false, other: true },
  };
}

/** 更新某道题的自由输入文字（自由题或“都不合适，自己写”）。 */
export function setTypedChoice(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  subQ: QuestionSubItemDto,
  qKey: string,
  text: string,
): Record<string, QuestionItemChoice> {
  return {
    ...choices,
    [qKey]: {
      picked: [],
      typed: text,
      skip: false,
      other: !isFreeTextSubQuestion(subQ),
    },
  };
}

/** 切换某道题的“不回答此题”。 */
export function toggleSkipSubQuestion(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  qKey: string,
): Record<string, QuestionItemChoice> {
  const cur = getChoice(choices, qKey);
  if (cur.skip) {
    return {
      ...choices,
      [qKey]: { picked: [], typed: '', skip: false, other: false },
    };
  }
  return {
    ...choices,
    [qKey]: { picked: [], typed: '', skip: true, other: false },
  };
}

function toAnswerFieldValue(subQ: QuestionSubItemDto, choice: QuestionItemChoice): AnswerFieldValue {
  if (choice.skip) return { skip: true };
  if (choice.picked.length > 0) {
    return subQ.multiple ? [...choice.picked] : choice.picked[0];
  }
  return choice.typed.trim();
}

/**
 * 构造符合附录 A6 #5 的提交参数（正常作答 Mode 1 或只发补充说明 Mode 2）：
 * - 单题且未选选项/未点不回答、仅写了补充说明：自由题写入 answers[qKey]，选项题走 skip: true 只发补充说明；
 * - 多题且全部题目未作答或跳过、写了补充说明：走 skip: true + answers: {} + note；
 * - 其余走正常作答 answers + 可选 note。
 */
export function buildQuestionSubmitParams(
  question: QuestionEntity,
  choices: Readonly<Record<string, QuestionItemChoice>>,
  note: string,
  opts?: { fromProjectInline?: boolean },
): AnswerOpParams {
  const subQuestions = normalizeSubQuestions(question);
  const trimmedNote = note.trim();
  const base = {
    topicId: question.topic_id,
    token: question.token,
    ...(opts?.fromProjectInline !== undefined ? { fromProjectInline: opts.fromProjectInline } : {}),
  };

  if (subQuestions.length === 1) {
    const q = subQuestions[0];
    const qKey = resolveSubQuestionKey(q, 0);
    const c = getChoice(choices, qKey);
    if (!isSubQuestionAnswered(q, c)) {
      if (!trimmedNote) {
        throw new Error('请先选择答案或填写补充说明');
      }
      if (isFreeTextSubQuestion(q)) {
        return { mode: 'normal', ...base, answers: { [qKey]: trimmedNote } };
      }
      return { mode: 'skip', ...base, note: trimmedNote };
    }
    return {
      mode: 'normal',
      ...base,
      answers: { [qKey]: toAnswerFieldValue(q, c) },
      ...(trimmedNote ? { note: trimmedNote } : {}),
    };
  }

  const answers: AnswerMap = {};
  let allSkipped = true;
  for (let i = 0; i < subQuestions.length; i += 1) {
    const q = subQuestions[i];
    const qKey = resolveSubQuestionKey(q, i);
    const c = getChoice(choices, qKey);
    if (isSubQuestionAnswered(q, c)) {
      const val = toAnswerFieldValue(q, c);
      answers[qKey] = val;
      if (!(typeof val === 'object' && val !== null && 'skip' in val && val.skip === true)) {
        allSkipped = false;
      }
    } else {
      answers[qKey] = { skip: true };
    }
  }

  if (allSkipped && trimmedNote) {
    return { mode: 'skip', ...base, note: trimmedNote };
  }

  return {
    mode: 'normal',
    ...base,
    answers,
    ...(trimmedNote ? { note: trimmedNote } : {}),
  };
}

// ── 本地草稿持久化（按 token 隔离，刷新保留，别处答掉后可一键复制） ──────────────

function defaultStorage(): KeyValueStorageLike | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage;
    }
  } catch {
    return null;
  }
  return null;
}

export function hasDraftContent(
  choices: Readonly<Record<string, QuestionItemChoice>>,
  note: string,
): boolean {
  if (note.trim().length > 0) return true;
  for (const c of Object.values(choices)) {
    if (c.skip || c.picked.length > 0 || c.typed.trim().length > 0) {
      return true;
    }
  }
  return false;
}

export function loadQuestionDraft(
  token: string,
  storage: KeyValueStorageLike | null = defaultStorage(),
): QuestionDraft | null {
  if (!token || !storage) return null;
  try {
    const raw = storage.getItem(`${DRAFT_STORAGE_PREFIX}${token}`);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return null;
    const obj = parsed as Record<string, unknown>;
    const rawChoices =
      obj.choices && typeof obj.choices === 'object' && !Array.isArray(obj.choices)
        ? (obj.choices as Record<string, unknown>)
        : {};
    const cleanChoices: Record<string, QuestionItemChoice> = {};
    for (const [k, v] of Object.entries(rawChoices)) {
      if (!v || typeof v !== 'object' || Array.isArray(v)) continue;
      const c = v as Record<string, unknown>;
      cleanChoices[k] = {
        picked: Array.isArray(c.picked)
          ? c.picked.filter((x): x is string => typeof x === 'string')
          : [],
        typed: typeof c.typed === 'string' ? c.typed : '',
        skip: Boolean(c.skip),
        other: Boolean(c.other),
      };
    }
    const note = typeof obj.note === 'string' ? obj.note : '';
    if (!hasDraftContent(cleanChoices, note)) return null;
    return {
      token,
      choices: cleanChoices,
      note,
      updatedAt: typeof obj.updatedAt === 'number' ? obj.updatedAt : Date.now(),
    };
  } catch {
    return null;
  }
}

export function saveQuestionDraft(
  draft: QuestionDraft,
  storage: KeyValueStorageLike | null = defaultStorage(),
): void {
  if (!draft.token || !storage) return;
  try {
    if (!hasDraftContent(draft.choices, draft.note)) {
      storage.removeItem(`${DRAFT_STORAGE_PREFIX}${draft.token}`);
      return;
    }
    storage.setItem(`${DRAFT_STORAGE_PREFIX}${draft.token}`, JSON.stringify(draft));
  } catch {
    /* 浏览器隐私模式或配额满时静默忽略 */
  }
}

export function clearQuestionDraft(
  token: string,
  storage: KeyValueStorageLike | null = defaultStorage(),
): void {
  if (!token || !storage) return;
  try {
    storage.removeItem(`${DRAFT_STORAGE_PREFIX}${token}`);
  } catch {
    /* ignore */
  }
}

/** 将未提交的本地草稿整理为纯文本，供别处抢答后一键复制保留用户输入。 */
export function formatDraftForCopy(
  subQuestions: readonly QuestionSubItemDto[],
  choices: Readonly<Record<string, QuestionItemChoice>>,
  note: string,
): string {
  const lines: string[] = [];
  for (let i = 0; i < subQuestions.length; i += 1) {
    const q = subQuestions[i];
    const key = resolveSubQuestionKey(q, i);
    const c = getChoice(choices, key);
    const title = q.header || q.question || `第 ${i + 1} 题`;
    if (c.picked.length > 0) {
      lines.push(`${title}：${c.picked.join('、')}`);
    } else if (c.typed.trim()) {
      lines.push(`${title}：${c.typed.trim()}`);
    } else if (c.skip) {
      lines.push(`${title}：不回答`);
    }
  }
  if (note.trim()) {
    lines.push(lines.length > 0 ? `补充说明：${note.trim()}` : note.trim());
  }
  return lines.join('\n');
}

// ── 已结/已收起问题卡文案投影 ──────────────────────────────────────────────────

const CLOSED_BY_LABELS: Readonly<Record<string, string>> = {
  owner: '你已回答',
  feedback: '已发送补充说明',
  skipped: '已跳过不回答',
  lead: '专项负责人已代答',
  night_auto: '托管已自动推进',
  set_aside: '已暂不处理',
  superseded: '话题已有新问题，本题已收起',
  stale: '已超时自动关闭',
  switched: '话题已更换配置，本题已作废',
  rewound: '该轮已回退，本题已作废',
  lead_stop: '负责人已停止本话题，本题已收起',
  web_stop: '已手动停止本话题，本题已收起',
  butler_stop: '管家已停止本话题，本题已收起',
  project_done: '所属专项已收尾，本题已收起',
  project_cancelled: '所属专项已取消，本题已收起',
  project_merged: '所属专项已合并，本题已收起',
  lead_closed: '负责人已关闭本题',
  cancelled: '任务已停止或已撤回问题',
};

export function describeClosedBy(closedBy: string | null | undefined, status: string): string {
  const key = typeof closedBy === 'string' ? closedBy.trim() : '';
  if (key && Object.hasOwn(CLOSED_BY_LABELS, key)) {
    return CLOSED_BY_LABELS[key];
  }
  if (status === 'answered') return '已回答';
  return '已收起';
}
