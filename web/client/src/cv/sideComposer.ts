/**
 * 桌面端右侧并排写作栏的纯布局、门禁与光标引用逻辑（零 React/DOM 依赖，供单测直接验证）：
 * - 统一管理最小容器宽、最小/最大写作栏宽、左右比例夹紧与本机偏好解析；
 * - 严格落实「单一右侧槽位」门禁：与多窗格分屏/CUA 网页签、窄窗格与手机端不硬挤，也不关闭用户已开的 CUA 分屏；
 * - 提供左侧划词引用格式化与光标处安全插块逻辑，确保前后段落边界合法、光标落到引用块下方新行。
 */
import type { TextEdit } from './composerText';

/** 对话区容器宽度低于此阈值时不启用右侧并排，保持底部输入框以免挤压阅读 */
export const SIDE_COMPOSER_MIN_CONTAINER_W = 960;
/** 左侧长答案阅读区保底宽度（px） */
export const SIDE_COMPOSER_MIN_LEFT_W = 460;
/** 右侧写作栏最小宽度（px） */
export const SIDE_COMPOSER_MIN_W = 340;
/** 右侧写作栏最大宽度（px） */
export const SIDE_COMPOSER_MAX_W = 720;
/** 右侧写作栏默认宽度（px） */
export const SIDE_COMPOSER_DEFAULT_W = 460;
/** 右侧写作栏相对当前对话区宽度的最大占比 */
export const SIDE_COMPOSER_MAX_RATIO = 0.56;
/** 键盘微调分隔线步长（px） */
export const SIDE_COMPOSER_STEP_PX = 24;
/** 本机记住写作栏宽度的 localStorage 键名 */
export const SIDE_COMPOSER_WIDTH_KEY = 'covey.sideComposer.width.v1';

export type SideComposerBlockReason =
  | 'mobile'
  | 'readonly'
  | 'question'
  | 'cua'
  | 'split'
  | 'narrow';

export interface SideComposerGateInput {
  desktop: boolean;
  requestedOpen: boolean;
  paneView: 'single' | 'split' | 'maximized';
  hasRightSplit: boolean;
  hasBrowserSplit: boolean;
  containerWidth: number;
  readonly?: boolean;
  questionYield?: boolean;
}

export interface SideComposerGateResult {
  /** 当前环境是否允许展开右侧并排写作栏 */
  allowed: boolean;
  /** 实际是否以右侧并排态渲染 */
  effectiveOpen: boolean;
  /** 是否应把已开的右侧写作栏请求态自动收回底部（如右侧刚打开分屏或 CUA 网页签） */
  shouldAutoClose: boolean;
  /** 不可用时的分类编码 */
  blockedBy: SideComposerBlockReason | null;
  /** 不可用时展示在切换按钮悬停与轻提示里的中文原因 */
  reason: string;
}

/** 计算给定容器宽下右侧写作栏允许的 [min, max] 像素边界 */
export function sideComposerWidthBounds(containerWidth?: number): { min: number; max: number } {
  const min: number = SIDE_COMPOSER_MIN_W;
  if (typeof containerWidth !== 'number' || !Number.isFinite(containerWidth) || containerWidth <= 0) {
    return { min, max: SIDE_COMPOSER_MAX_W };
  }
  const byRatio: number = Math.floor(containerWidth * SIDE_COMPOSER_MAX_RATIO);
  const byLeftReserve: number = Math.floor(containerWidth - SIDE_COMPOSER_MIN_LEFT_W);
  const max: number = Math.max(min, Math.min(SIDE_COMPOSER_MAX_W, byRatio, byLeftReserve));
  return { min, max };
}

/** 将期望宽度夹紧到安全范围；非法输入回退默认宽 */
export function clampSideComposerWidth(wantPx: number, containerWidth?: number): number {
  const { min, max } = sideComposerWidthBounds(containerWidth);
  const base: number = Number.isFinite(wantPx) ? wantPx : SIDE_COMPOSER_DEFAULT_W;
  return Math.round(Math.max(min, Math.min(max, base)));
}

/** 解析本机持久化宽度；损坏、越界或缺失时回退默认宽 */
export function parseStoredSideComposerWidth(raw: string | null | undefined): number {
  if (!raw) return SIDE_COMPOSER_DEFAULT_W;
  const n: number = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return SIDE_COMPOSER_DEFAULT_W;
  return clampSideComposerWidth(n);
}

/** 判定当前对话页能否展开右侧并排写作栏；阻断时给出具体原因，绝不强关已打开的 CUA 或分屏 */
export function resolveSideComposerGate(input: SideComposerGateInput): SideComposerGateResult {
  if (!input.desktop) {
    return {
      allowed: false,
      effectiveOpen: false,
      shouldAutoClose: false,
      blockedBy: 'mobile',
      reason: '手机端保持底部输入框',
    };
  }
  if (input.readonly) {
    return {
      allowed: false,
      effectiveOpen: false,
      shouldAutoClose: false,
      blockedBy: 'readonly',
      reason: '只读对话暂不支持右侧写作',
    };
  }
  if (input.questionYield) {
    return {
      allowed: false,
      effectiveOpen: false,
      shouldAutoClose: false,
      blockedBy: 'question',
      reason: '待答问题卡展开时保持底部栏',
    };
  }
  if (input.paneView === 'split' || input.hasRightSplit) {
    const cua: boolean = Boolean(input.hasBrowserSplit);
    return {
      allowed: false,
      effectiveOpen: false,
      shouldAutoClose: true,
      blockedBy: cua ? 'cua' : 'split',
      reason: cua
        ? '右侧已打开网页签或交互分屏，保持底部输入框以免关闭当前画面'
        : '当前已打开右侧分屏，关闭分屏后可切到右侧写作',
    };
  }
  if (input.containerWidth > 0 && input.containerWidth < SIDE_COMPOSER_MIN_CONTAINER_W) {
    return {
      allowed: false,
      effectiveOpen: false,
      shouldAutoClose: false,
      blockedBy: 'narrow',
      reason: `当前对话区宽 ${Math.round(input.containerWidth)}px（需至少 ${SIDE_COMPOSER_MIN_CONTAINER_W}px），保持底部输入框以免拥挤`,
    };
  }
  return {
    allowed: true,
    effectiveOpen: Boolean(input.requestedOpen),
    shouldAutoClose: false,
    blockedBy: null,
    reason: '',
  };
}

/** 将左侧划选正文格式化为标准 Markdown 引用块，末尾保留空行便于紧接着写回复 */
export function formatQuotedSelection(raw: string): string {
  const normalized: string = raw.replace(/\r\n?/gu, '\n');
  const lines: string[] = normalized.split('\n');
  while (lines.length > 0 && !lines[0].trim()) lines.shift();
  while (lines.length > 0 && !lines[lines.length - 1].trim()) lines.pop();
  if (!lines.length) return '';
  const body: string = lines
    .map((line: string) => (line.trim() ? `> ${line}` : '>'))
    .join('\n');
  return `${body}\n\n`;
}

/**
 * 在纯文本草稿的光标处插入一段 Markdown（尤其是引用块）：
 * - 若调用时草稿内存在选区（start !== end），先收拢为单点（取末尾 to），只插入绝不覆盖用户已有选中草稿；
 * - 对以 `>` 开头的块级引用自动处理前后空行，避免把引用符粘进前一段正文里；
 * - 光标停在插入内容之后的新起位置，方便紧接着继续敲字。
 */
export function insertMarkdownAtCursor(
  value: string,
  start: number,
  end: number,
  insertion: string,
): TextEdit {
  const len: number = value.length;
  const from: number = Math.max(0, Math.min(Number.isFinite(start) ? start : len, len));
  const to: number = Math.max(from, Math.min(Number.isFinite(end) ? end : from, len));
  const pos: number = to;
  if (!insertion) return { value, start: pos, end: pos };

  const before: string = value.slice(0, pos);
  const after: string = value.slice(pos);
  const isBlockQuote: boolean = /^>(?:\s|$)/u.test(insertion);

  if (!isBlockQuote) {
    const next: string = `${before}${insertion}${after}`;
    const caret: number = pos + insertion.length;
    return { value: next, start: caret, end: caret };
  }

  let lead = '';
  if (before.length > 0) {
    if (before.endsWith('\n\n')) lead = '';
    else if (before.endsWith('\n')) lead = '\n';
    else lead = '\n\n';
  }
  const core: string = insertion.replace(/\n+$/u, '');
  let tail = '\n\n';
  let caretOffset: number = core.length + 2;
  if (after.length > 0) {
    if (after.startsWith('\n\n')) {
      tail = '\n';
      caretOffset = core.length + 1;
    } else if (after.startsWith('\n')) {
      tail = '\n\n';
      caretOffset = core.length + 2;
    } else {
      tail = '\n\n';
      caretOffset = core.length + 2;
    }
  }
  const next: string = `${before}${lead}${core}${tail}${after}`;
  const caret: number = before.length + lead.length + caretOffset;
  return { value: next, start: caret, end: caret };
}
