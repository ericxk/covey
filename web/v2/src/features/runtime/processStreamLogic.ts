/**
 * 无框 1px 竖线过程流纯逻辑（零 React / DOM 依赖）：
 * - 严格基于真实 TurnEntity 与 TurnStepEntity 字段归类步骤（思考 / 读取 / 编辑 / 命令 / 阶段 / 工具）；
 * - 仅在步骤真实携带 added/removed、exit_code、duration_sec 时展示对应标签，绝不伪造数字；
 * - 本机绝对路径统一裁为短文件名，避免泄漏本机目录结构。
 */
import type { TurnEntity, TurnStepEntity } from '@v2/shared';
import { formatDurationSeconds } from './liveStages';

export type ProcessStepVisualKind = 'thought' | 'read' | 'edit' | 'command' | 'stage' | 'tool';

export interface ProcessStepPresentation {
  readonly seq: number;
  readonly visualKind: ProcessStepVisualKind;
  readonly status: 'running' | 'done' | 'failed';
  readonly verb: string;
  readonly primary: string;
  readonly secondary: string;
  readonly detail: string;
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
  if (typeof value === 'number' && Number.isFinite(value) && value > 0) {
    return Math.round(value);
  }
  return null;
}

/** 剥离本机绝对路径前缀，仅保留相对路径或短文件名。 */
export function sanitizeStepPath(raw: string): string {
  const clean = raw.trim().replace(/\\/gu, '/').replace(/\/+$/u, '');
  if (!clean) return '';
  if (clean.startsWith('/') || /^[A-Za-z]:\//u.test(clean)) {
    const idx = clean.lastIndexOf('/');
    return idx >= 0 ? clean.slice(idx + 1) : clean;
  }
  return clean;
}

function splitPathDirAndBase(relPath: string): { base: string; dir: string } {
  const idx = relPath.lastIndexOf('/');
  if (idx < 0) return { base: relPath, dir: '' };
  return { base: relPath.slice(idx + 1), dir: relPath.slice(0, idx + 1) };
}

function detectToolSubKind(toolHint: string, command: string, hasDiff: boolean): ProcessStepVisualKind {
  if (command) return 'command';
  const low = toolHint.toLowerCase();
  if (
    low.includes('bash') ||
    low.includes('shell') ||
    low.includes('exec') ||
    low.includes('command') ||
    low.includes('terminal') ||
    low.includes('运行') ||
    low.includes('命令')
  ) {
    return 'command';
  }
  if (
    hasDiff ||
    low.includes('edit') ||
    low.includes('write') ||
    low.includes('patch') ||
    low.includes('replace') ||
    low.includes('编辑') ||
    low.includes('修改') ||
    low.includes('写入')
  ) {
    return 'edit';
  }
  if (
    low.includes('read') ||
    low.includes('view') ||
    low.includes('cat') ||
    low.includes('grep') ||
    low.includes('search') ||
    low.includes('glob') ||
    low.includes('find') ||
    low.includes('读取') ||
    low.includes('查看') ||
    low.includes('搜索')
  ) {
    return 'read';
  }
  return 'tool';
}

export function classifyProcessStep(step: TurnStepEntity): ProcessStepPresentation {
  const payload =
    step.payload && typeof step.payload === 'object' && !Array.isArray(step.payload)
      ? step.payload
      : {};

  const title = asNonEmptyStr(payload.title);
  const name = asNonEmptyStr(payload.name);
  const tool = asNonEmptyStr(payload.tool);
  const summary = asNonEmptyStr(payload.summary);
  const text = asNonEmptyStr(payload.text);
  const detail = asNonEmptyStr(payload.detail) || asNonEmptyStr(payload.output);
  const command = asNonEmptyStr(payload.command) || asNonEmptyStr(payload.cmd);
  const rawPath =
    asNonEmptyStr(payload.path) || asNonEmptyStr(payload.file_path) || asNonEmptyStr(payload.file);
  const safePath = rawPath ? sanitizeStepPath(rawPath) : '';

  const addedRaw = asFiniteInt(payload.added ?? payload.additions ?? payload.lines_added);
  const removedRaw = asFiniteInt(payload.removed ?? payload.deletions ?? payload.lines_removed);
  const added = addedRaw !== null && addedRaw >= 0 ? addedRaw : null;
  const removed = removedRaw !== null && removedRaw >= 0 ? removedRaw : null;
  const exitCode = asFiniteInt(payload.exit_code ?? payload.exitCode);
  const durationSec = asPositiveSeconds(payload.duration_sec ?? payload.durationSec);

  if (step.kind === 'stage') {
    return {
      seq: step.step_seq,
      visualKind: 'stage',
      status: step.status,
      verb: '阶段',
      primary: title || name || `阶段 #${step.step_seq}`,
      secondary: summary,
      detail,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  if (step.kind === 'thought') {
    return {
      seq: step.step_seq,
      visualKind: 'thought',
      status: step.status,
      verb: durationSec !== null ? `思考了 ${formatDurationSeconds(durationSec)}` : '思考',
      primary: title || text || summary || `思路 #${step.step_seq}`,
      secondary: '',
      detail,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  const subKind = detectToolSubKind(
    [tool, name, title].filter(Boolean).join(' '),
    command,
    added !== null || removed !== null,
  );

  if (subKind === 'command') {
    return {
      seq: step.step_seq,
      visualKind: 'command',
      status: step.status,
      verb: '命令',
      primary: command || title || summary || name || `命令 #${step.step_seq}`,
      secondary: command && title && title !== command ? title : '',
      detail: detail || (summary && summary !== (command || title) ? summary : ''),
      added: null,
      removed: null,
      exitCode,
      durationSec,
    };
  }

  if (subKind === 'edit') {
    const split = safePath ? splitPathDirAndBase(safePath) : null;
    return {
      seq: step.step_seq,
      visualKind: 'edit',
      status: step.status,
      verb: '编辑',
      primary: split ? split.base : title || name || `编辑 #${step.step_seq}`,
      secondary: split ? split.dir : summary,
      detail,
      added,
      removed,
      exitCode: null,
      durationSec,
    };
  }

  if (subKind === 'read') {
    const split = safePath ? splitPathDirAndBase(safePath) : null;
    return {
      seq: step.step_seq,
      visualKind: 'read',
      status: step.status,
      verb: '读取',
      primary: split ? split.base : title || summary || name || `读取 #${step.step_seq}`,
      secondary: split
        ? split.dir || (title && !title.includes(split.base) ? title : '')
        : '',
      detail,
      added: null,
      removed: null,
      exitCode: null,
      durationSec,
    };
  }

  return {
    seq: step.step_seq,
    visualKind: 'tool',
    status: step.status,
    verb: name || tool || '步骤',
    primary: safePath || title || summary || text || `步骤 #${step.step_seq}`,
    secondary: safePath && title && title !== safePath ? title : '',
    detail,
    added,
    removed,
    exitCode,
    durationSec,
  };
}

/** 汇总单行过程流摘要：只消费真实时间与已加载步骤统计，绝不补假数据。 */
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
  let reads = 0;
  let edits = 0;
  let commands = 0;
  let thoughts = 0;
  let otherTools = 0;
  let addedSum = 0;
  let removedSum = 0;
  let hasDiffStats = false;
  let hasFailed = turn.status === 'failed' || turn.status === 'interrupted';

  for (const step of steps) {
    const item = classifyProcessStep(step);
    if (item.status === 'failed' || (item.exitCode !== null && item.exitCode !== 0)) {
      hasFailed = true;
    }
    if (item.visualKind === 'read') reads += 1;
    else if (item.visualKind === 'edit') edits += 1;
    else if (item.visualKind === 'command') commands += 1;
    else if (item.visualKind === 'thought') thoughts += 1;
    else if (item.visualKind === 'tool') otherTools += 1;

    if (item.added !== null || item.removed !== null) {
      hasDiffStats = true;
      addedSum += item.added ?? 0;
      removedSum += item.removed ?? 0;
    }
  }

  const breakdownParts: string[] = [];
  if (steps.length > 0) {
    if (reads > 0) breakdownParts.push(`读取 ${reads} 个文件`);
    if (edits > 0) breakdownParts.push(`编辑 ${edits} 个文件`);
    if (commands > 0) breakdownParts.push(`运行 ${commands} 条命令`);
    if (otherTools > 0) breakdownParts.push(`工具 ${otherTools} 次`);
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
