/**
 * 无框 1px 竖线过程流纯逻辑（零 React / DOM 依赖）：
 * - 严格对齐后端 page_copy.py 真实写库字段（kind: 'tool' | 'note'，payload: title/detail/started_at/ended_at/stopped/parent_step_seq/slot）
 *   与 covey/core/protocol.py STEP_TITLES 真实标题词表；
 * - 行内主文字直接展示脱敏后的 detail，路径剥离覆盖行内主文字、命令中间路径与展开全文；
 * - 文件计数按 detail 原文去重，搜索、网页、进展说明分别计数，不混入读取文件或工具；
 * - 轮次汇总红叉仅看轮次自身状态，单步失败只标在对应步骤行上。
 */
import type { TurnEntity, TurnStepEntity } from '@v2/shared';
import { formatDurationSeconds } from './liveStages';

export type ProcessStepVisualKind =
  | 'note'
  | 'thought'
  | 'read'
  | 'search'
  | 'web'
  | 'edit'
  | 'command'
  | 'stage'
  | 'tool';

export interface ProcessStepPresentation {
  readonly seq: number;
  readonly visualKind: ProcessStepVisualKind;
  readonly status: 'running' | 'done' | 'failed';
  readonly verb: string;
  readonly primary: string;
  readonly secondary: string;
  readonly detail: string;
  readonly fileKey: string | null;
  readonly added: number | null;
  readonly removed: number | null;
  readonly exitCode: number | null;
  readonly durationSec: number | null;
}

export interface ProcessStreamSummary {
  readonly durationText: string | null;
  readonly breakdownParts: readonly string[];
  readonly totalSteps: number;
  readonly totalAdded: number | null;
  readonly totalRemoved: number | null;
  readonly hasFailed: boolean;
}

const INLINE_PREVIEW_MAX_CHARS = 140;

const PRESERVED_DEVICE_PATHS = new Set(['/dev/null', '/dev/stdin', '/dev/stdout', '/dev/stderr']);
const WEB_ROUTE_PREFIXES = [
  '/api/',
  '/topics/',
  '/projects/',
  '/settings/',
  '/assets/',
  '/auth/',
  '/pair/',
  '/login/',
  '/_tunnel/',
  '/_internal/',
];

const FS_ROOT_DIRS =
  'mnt|home|Users|opt|var|tmp|etc|usr|root|data|workspace|workspaces|private|srv|Volumes|Library|System|Applications|bin|sbin|lib|lib64|proc|sys|run|media|disk|disks|storage|nfs|dfs|hdfs|cfs|app|code|repos|src';

const FS_ROOT_PREFIX_RE = new RegExp(`^\\/(?:${FS_ROOT_DIRS})\\/`, 'u');

const SHELL_PARAM_ABS_RE = new RegExp(
  `(\\$\\{[A-Za-z_][A-Za-z0-9_]*:?[-+=?])(\\/(?:${FS_ROOT_DIRS})\\/[^\\s"'\`()[\\]{}<>|&;,]+)`,
  'gu',
);

const CLI_FLAG_ABS_RE = new RegExp(
  `(^|[\\s"'\`(])(-[A-Za-z])(\\/(?:${FS_ROOT_DIRS})\\/[^\\s"'\`()[\\]{}<>|&;,]+)`,
  'gu',
);

const UNIX_ABS_TOKEN_RE =
  /(?<![A-Za-z0-9._/-])\/[A-Za-z0-9._@~-]+(?:\/[^\s"'`()[\]{}<>|&;,]+)+/gu;

const WIN_ABS_TOKEN_RE =
  /(?<![A-Za-z0-9._\\/-])[A-Za-z]:[\\/][^\s"'`()[\]{}<>|&;,]+/gu;

/**
 * 还原后端 covey/core/text.py safe_text 写库前的转义（先还原反斜杠转义，再解码 HTML 实体，&amp; 最后解码）。
 * 必须在分类、路径剥离、去重与截断之前执行，避免 `read\_views.py` 的反斜杠被当成 Windows 路径分隔符截残。
 */
export function plainStepText(s: string | null | undefined): string {
  if (!s) return '';
  return s
    .replace(/\\([`*_\[\]\\])/gu, '$1')
    .replace(/&lt;/gu, '<')
    .replace(/&gt;/gu, '>')
    .replace(/&quot;/gu, '"')
    .replace(/&#x27;|&#39;/gu, "'")
    .replace(/&amp;/gu, '&')
    .replace(/&(?:amp|lt|gt|quot|#x[0-9a-f]{1,4}|#[0-9]{1,5})$/iu, '…');
}

function asNonEmptyStr(value: unknown): string {
  return typeof value === 'string' ? value.trim() : '';
}

function asFiniteInt(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Math.trunc(value);
  }
  if (typeof value === 'string' && /^-?\d+$/u.test(value.trim())) {
    const parsed = Number(value.trim());
    return Number.isSafeInteger(parsed) ? parsed : null;
  }
  return null;
}

function asPositiveSeconds(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value) && value >= 1) {
    return Math.round(value);
  }
  return null;
}

function deriveDurationSec(payload: Record<string, unknown>): number | null {
  const direct = asPositiveSeconds(payload.duration_sec ?? payload.durationSec);
  if (direct !== null) return direct;
  const started = payload.started_at;
  const ended = payload.ended_at;
  if (
    typeof started === 'number' &&
    typeof ended === 'number' &&
    Number.isFinite(started) &&
    Number.isFinite(ended) &&
    started > 0 &&
    ended > started
  ) {
    const diff = Math.round(ended - started);
    return diff >= 1 ? diff : null;
  }
  return null;
}

function extractBasenameWithSuffix(rawToken: string): string {
  // 保留末尾行号/列号后缀（如 :42 或 :42:8）及尾标点
  const suffixMatch = rawToken.match(/((?::\d+){1,2})?([.:!?。，、；：]*)$/u);
  const lineCol = suffixMatch?.[1] ?? '';
  const trailingPunct = suffixMatch?.[2] ?? '';
  const coreEnd = rawToken.length - lineCol.length - trailingPunct.length;
  const core = rawToken.slice(0, coreEnd).replace(/\\/gu, '/').replace(/\/+$/u, '');
  if (!core) return rawToken;
  const idx = core.lastIndexOf('/');
  const base = idx >= 0 ? core.slice(idx + 1) : core;
  return `${base || core}${lineCol}${trailingPunct}`;
}

/** 剥离单个路径里的本机绝对路径前缀，仅保留相对路径或短文件名。 */
export function sanitizeStepPath(raw: string): string {
  const clean = raw.trim().replace(/\\/gu, '/').replace(/\/+$/u, '');
  if (!clean) return '';
  if (clean.startsWith('/') || /^[A-Za-z]:\//u.test(clean)) {
    return extractBasenameWithSuffix(clean);
  }
  return clean;
}

/**
 * 剥离任意正文、命令与展开详情中嵌入的本机绝对路径（含 Unix 与 Windows 路径）：
 * - 跳过 URL（https://...）、设备路径（/dev/null）与 Web 路由前缀（/api/...）；
 * - 覆盖命令中间路径（如 `cd /mnt/.../repo && npm test` -> `cd repo && npm test`）与多行展开内容。
 */
export function sanitizeEmbeddedPaths(raw: string): string {
  if (!raw) return '';
  const withoutFileUri = raw.replace(
    /file:\/\/\/[^\s"'`()[\]{}<>|&;,]+/giu,
    (token) => extractBasenameWithSuffix(token.slice(7)),
  );
  const withoutShellParam = withoutFileUri.replace(
    SHELL_PARAM_ABS_RE,
    (_full, prefix: string, pathPart: string) => `${prefix}${extractBasenameWithSuffix(pathPart)}`,
  );
  const withoutCliFlag = withoutShellParam.replace(
    CLI_FLAG_ABS_RE,
    (_full, lead: string, flag: string, pathPart: string) =>
      `${lead}${flag}${extractBasenameWithSuffix(pathPart)}`,
  );
  const withoutWin = withoutCliFlag.replace(WIN_ABS_TOKEN_RE, (token) => {
    if (!token.includes('\\') && !token.includes('/')) return token;
    return extractBasenameWithSuffix(token);
  });
  return withoutWin.replace(UNIX_ABS_TOKEN_RE, (token) => {
    if (PRESERVED_DEVICE_PATHS.has(token)) return token;
    if (WEB_ROUTE_PREFIXES.some((prefix) => token.startsWith(prefix))) return token;
    // 识别常见操作系统根目录前缀，或 3 段及以上的绝对路径
    const slashCount = (token.match(/\//gu) ?? []).length;
    if (!FS_ROOT_PREFIX_RE.test(token) && slashCount < 3) {
      return token;
    }
    return extractBasenameWithSuffix(token);
  });
}

function splitPathDirAndBase(relPath: string): { base: string; dir: string } {
  const idx = relPath.lastIndexOf('/');
  if (idx < 0) return { base: relPath, dir: '' };
  return { base: relPath.slice(idx + 1), dir: relPath.slice(0, idx + 1) };
}

function isSinglePathLike(raw: string): boolean {
  return Boolean(raw) && !/[\r\n\t ]/u.test(raw);
}

function buildInlinePreview(sanitizedFull: string): { inline: string; expandable: string } {
  if (!sanitizedFull) return { inline: '', expandable: '' };
  const lines = sanitizedFull.split(/\r?\n/u);
  const firstNonEmpty = lines.find((line) => line.trim().length > 0)?.trim() ?? '';
  const hasMultipleLines = lines.filter((line) => line.trim().length > 0).length > 1;
  if (firstNonEmpty.length > INLINE_PREVIEW_MAX_CHARS) {
    return {
      inline: `${firstNonEmpty.slice(0, INLINE_PREVIEW_MAX_CHARS).trimEnd()}…`,
      expandable: sanitizedFull,
    };
  }
  if (hasMultipleLines) {
    return {
      inline: `${firstNonEmpty}…`,
      expandable: sanitizedFull,
    };
  }
  return {
    inline: firstNonEmpty,
    expandable: '',
  };
}

/**
 * 依据真实 protocol.py STEP_TITLES 与 Codex 标题词表归类工具步骤：
 * - 执行命令 / 后台命令 -> command
 * - 读取文件 -> read（独立于查找/搜索/网页）
 * - 修改文件 / 写入文件 -> edit
 * - 查找文件 / 搜索文件 / 浏览目录 -> search
 * - 读取网页 / 搜索网页 -> web
 * - 其余（分配子任务 / 后台任务 / 更新计划 / 压缩上下文 / MCP 等）-> tool
 */
function detectToolSubKind(
  title: string,
  extraHint: string,
  hasCommandField: boolean,
  hasDiff: boolean,
): ProcessStepVisualKind {
  if (hasCommandField) return 'command';

  // 1) 精确匹配 covey/core/protocol.py STEP_TITLES 与真实 Codex 中文标题
  if (title === '执行命令' || title === '后台命令') return 'command';
  if (title === '读取文件') return 'read';
  if (title === '修改文件' || title === '写入文件') return 'edit';
  if (title === '查找文件' || title === '搜索文件' || title === '浏览目录') return 'search';
  if (title === '读取网页' || title === '搜索网页') return 'web';
  if (title === '进展说明') return 'note';
  if (
    title === '分配子任务' ||
    title === '子任务' ||
    title === '后台任务' ||
    title === '更新计划' ||
    title === '更新检查点' ||
    title === '压缩上下文' ||
    title === '等待回答' ||
    title === '调用工具'
  ) {
    return 'tool';
  }

  // 2) 兼容英文工具名或自定义标题
  const low = `${title} ${extraHint}`.trim().toLowerCase();
  if (
    low.includes('webfetch') ||
    low.includes('websearch') ||
    low.includes('search_web') ||
    low.includes('fetch_url') ||
    low.includes('网页')
  ) {
    return 'web';
  }
  if (
    low.includes('grep') ||
    low.includes('glob') ||
    low.includes('find_by_name') ||
    low.includes('list_dir') ||
    low.includes('查找文件') ||
    low.includes('搜索文件') ||
    low.includes('浏览目录')
  ) {
    return 'search';
  }
  if (
    low.includes('bash') ||
    low.includes('shell') ||
    low.includes('exec') ||
    low.includes('run_command') ||
    low.includes('terminal') ||
    low.includes('执行命令') ||
    low.includes('后台命令')
  ) {
    return 'command';
  }
  if (
    hasDiff ||
    low.includes('edit_file') ||
    low.includes('write_file') ||
    low.includes('replace_file') ||
    low.includes('patch') ||
    low.includes('修改文件') ||
    low.includes('写入文件') ||
    low.includes('编辑文件')
  ) {
    return 'edit';
  }
  if (low.includes('read_file') || low.includes('view_file') || low.includes('读取文件')) {
    return 'read';
  }
  return 'tool';
}

export function classifyProcessStep(step: TurnStepEntity): ProcessStepPresentation {
  const payload =
    step.payload && typeof step.payload === 'object' && !Array.isArray(step.payload)
      ? step.payload
      : {};

  const title = plainStepText(asNonEmptyStr(payload.title));
  const name = plainStepText(asNonEmptyStr(payload.name));
  const tool = plainStepText(asNonEmptyStr(payload.tool));
  const summary = plainStepText(asNonEmptyStr(payload.summary));
  const text = plainStepText(asNonEmptyStr(payload.text));
  const rawDetail = plainStepText(asNonEmptyStr(payload.detail) || asNonEmptyStr(payload.output));
  const rawCommand = plainStepText(asNonEmptyStr(payload.command) || asNonEmptyStr(payload.cmd));
  const rawPath = plainStepText(
    asNonEmptyStr(payload.path) || asNonEmptyStr(payload.file_path) || asNonEmptyStr(payload.file),
  );

  const addedRaw = asFiniteInt(payload.added ?? payload.additions ?? payload.lines_added);
  const removedRaw = asFiniteInt(payload.removed ?? payload.deletions ?? payload.lines_removed);
  const added = addedRaw !== null && addedRaw >= 0 ? addedRaw : null;
  const removed = removedRaw !== null && removedRaw >= 0 ? removedRaw : null;
  const exitCode = asFiniteInt(payload.exit_code ?? payload.exitCode);
  const durationSec = deriveDurationSec(payload);

  if (step.kind === 'stage') {
    const cleanSecondary = sanitizeEmbeddedPaths(summary);
    const cleanDetail = sanitizeEmbeddedPaths(rawDetail);
    return {
      seq: step.step_seq,
      visualKind: 'stage',
      status: step.status,
      verb: '阶段',
      primary: sanitizeEmbeddedPaths(title || name || `阶段 #${step.step_seq}`),
      secondary: cleanSecondary,
      detail: cleanDetail,
      fileKey: null,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  if (step.kind === 'thought') {
    const body = sanitizeEmbeddedPaths(rawDetail || text || summary || title);
    const { inline, expandable } = buildInlinePreview(body);
    return {
      seq: step.step_seq,
      visualKind: 'thought',
      status: step.status,
      verb: durationSec !== null ? `思考了 ${formatDurationSeconds(durationSec)}` : '思考',
      primary: inline || `思路 #${step.step_seq}`,
      secondary: '',
      detail: expandable,
      fileKey: null,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  if (step.kind === 'note') {
    const body = sanitizeEmbeddedPaths(rawDetail || text || summary);
    const { inline, expandable } = buildInlinePreview(body);
    return {
      seq: step.step_seq,
      visualKind: 'note',
      status: step.status,
      verb: title || '进展说明',
      primary: inline,
      secondary: '',
      detail: expandable,
      fileKey: null,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  const subKind = detectToolSubKind(
    title,
    [tool, name].filter(Boolean).join(' '),
    Boolean(rawCommand),
    added !== null || removed !== null,
  );

  if (subKind === 'note') {
    const body = sanitizeEmbeddedPaths(rawDetail || text || summary);
    const { inline, expandable } = buildInlinePreview(body);
    return {
      seq: step.step_seq,
      visualKind: 'note',
      status: step.status,
      verb: title || '进展说明',
      primary: inline,
      secondary: '',
      detail: expandable,
      fileKey: null,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  if (subKind === 'command') {
    const cmdSource = rawCommand || rawDetail || summary;
    const cleanCmd = sanitizeEmbeddedPaths(cmdSource);
    const { inline, expandable } = buildInlinePreview(cleanCmd);
    const extraDetail =
      rawCommand && rawDetail ? sanitizeEmbeddedPaths(rawDetail) : expandable;
    return {
      seq: step.step_seq,
      visualKind: 'command',
      status: step.status,
      verb: title || '执行命令',
      primary: inline || (title || '执行命令'),
      secondary: '',
      detail: extraDetail,
      fileKey: null,
      added: null,
      removed: null,
      exitCode,
      durationSec,
    };
  }

  if (subKind === 'edit' || subKind === 'read') {
    const verb =
      subKind === 'read' ? '读取' : title === '写入文件' ? '写入' : '修改';
    const rawFile = rawPath || rawDetail;
    const fileKey = rawFile || null;

    if (rawFile && isSinglePathLike(rawFile)) {
      const safePath = sanitizeStepPath(rawFile);
      const split = splitPathDirAndBase(safePath);
      return {
        seq: step.step_seq,
        visualKind: subKind,
        status: step.status,
        verb,
        primary: split.base,
        secondary: split.dir,
        detail: rawPath && rawDetail && rawDetail !== rawPath ? sanitizeEmbeddedPaths(rawDetail) : '',
        fileKey,
        added: subKind === 'edit' ? added : null,
        removed: subKind === 'edit' ? removed : null,
        exitCode: null,
        durationSec,
      };
    }

    const cleanBody = sanitizeEmbeddedPaths(rawFile || summary);
    const { inline, expandable } = buildInlinePreview(cleanBody);
    return {
      seq: step.step_seq,
      visualKind: subKind,
      status: step.status,
      verb,
      primary: inline,
      secondary: '',
      detail: expandable,
      fileKey,
      added: subKind === 'edit' ? added : null,
      removed: subKind === 'edit' ? removed : null,
      exitCode: null,
      durationSec,
    };
  }

  if (subKind === 'search' || subKind === 'web') {
    const body = sanitizeEmbeddedPaths(rawDetail || rawPath || summary || text);
    const { inline, expandable } = buildInlinePreview(body);
    const fallbackVerb = subKind === 'web' ? '网页' : '搜索';
    return {
      seq: step.step_seq,
      visualKind: subKind,
      status: step.status,
      verb: title || fallbackVerb,
      primary: inline,
      secondary: '',
      detail: expandable,
      fileKey: null,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  // 其余真实工具步骤（分配子任务、更新计划、压缩上下文、MCP 调用等）
  const body = sanitizeEmbeddedPaths(rawDetail || rawPath || summary || text);
  const { inline, expandable } = buildInlinePreview(body);
  return {
    seq: step.step_seq,
    visualKind: 'tool',
    status: step.status,
    verb: title || name || tool || '步骤',
    primary: inline,
    secondary: '',
    detail: expandable,
    fileKey: null,
    added,
    removed,
    exitCode,
    durationSec,
  };
}

/**
 * 汇总单行过程流摘要：
 * - 文件数按 detail 原文去重；
 * - 搜索、网页、进展说明分别独立计数，不混入读取文件或工具；
 * - 红叉（hasFailed）仅取决于轮次自身状态，绝不因某条 grep/命令失败而把做完轮标红。
 */
export function summarizeProcessStream(
  turn: Pick<TurnEntity, 'started_at' | 'finished_at' | 'tool_step_count' | 'status'>,
  steps: readonly TurnStepEntity[],
): ProcessStreamSummary {
  let durationText: string | null = null;
  if (
    typeof turn.started_at === 'number' &&
    typeof turn.finished_at === 'number' &&
    turn.started_at > 0 &&
    turn.finished_at >= turn.started_at
  ) {
    durationText = `已工作 ${formatDurationSeconds(Math.round(turn.finished_at - turn.started_at))}`;
  }

  const totalSteps = Math.max(steps.length, turn.tool_step_count ?? 0);
  const readFiles = new Set<string>();
  let unnamedReads = 0;
  const editFiles = new Set<string>();
  let unnamedEdits = 0;
  let commands = 0;
  let searches = 0;
  let webOps = 0;
  let notes = 0;
  let thoughts = 0;
  let otherTools = 0;
  let addedSum = 0;
  let removedSum = 0;
  let hasDiffStats = false;
  const hasFailed = turn.status === 'failed' || turn.status === 'interrupted';

  for (const step of steps) {
    const item = classifyProcessStep(step);
    if (item.visualKind === 'read') {
      if (item.fileKey) readFiles.add(item.fileKey);
      else unnamedReads += 1;
    } else if (item.visualKind === 'edit') {
      if (item.fileKey) editFiles.add(item.fileKey);
      else unnamedEdits += 1;
    } else if (item.visualKind === 'command') {
      commands += 1;
    } else if (item.visualKind === 'search') {
      searches += 1;
    } else if (item.visualKind === 'web') {
      webOps += 1;
    } else if (item.visualKind === 'note') {
      notes += 1;
    } else if (item.visualKind === 'thought') {
      thoughts += 1;
    } else if (item.visualKind === 'tool') {
      otherTools += 1;
    }

    if (item.added !== null || item.removed !== null) {
      hasDiffStats = true;
      addedSum += item.added ?? 0;
      removedSum += item.removed ?? 0;
    }
  }

  const uniqueReadCount = readFiles.size + unnamedReads;
  const uniqueEditCount = editFiles.size + unnamedEdits;

  const breakdownParts: string[] = [];
  if (steps.length > 0) {
    if (uniqueReadCount > 0) breakdownParts.push(`读取 ${uniqueReadCount} 个文件`);
    if (uniqueEditCount > 0) breakdownParts.push(`编辑 ${uniqueEditCount} 个文件`);
    if (commands > 0) breakdownParts.push(`运行 ${commands} 条命令`);
    if (searches > 0) breakdownParts.push(`搜索 ${searches} 次`);
    if (webOps > 0) breakdownParts.push(`网页 ${webOps} 次`);
    if (otherTools > 0) breakdownParts.push(`工具 ${otherTools} 次`);
    if (notes > 0) breakdownParts.push(`说明 ${notes} 条`);
    if (thoughts > 0 && breakdownParts.length === 0) breakdownParts.push(`思考 ${thoughts} 次`);
    if (breakdownParts.length === 0 && totalSteps > 0) {
      breakdownParts.push(`${totalSteps} 步`);
    }
  } else if (totalSteps > 0) {
    breakdownParts.push(`${totalSteps} 步`);
  }

  return {
    durationText,
    breakdownParts,
    totalSteps,
    totalAdded: hasDiffStats ? addedSum : null,
    totalRemoved: hasDiffStats ? removedSum : null,
    hasFailed,
  };
}
