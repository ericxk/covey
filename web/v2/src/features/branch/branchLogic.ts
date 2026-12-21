/**
 * 静默共创分支纯逻辑（不建侧栏分支树，不做原生 fork）：
 * 覆盖可发起判定、Unicode 码点裁剪、防 URL 摘录注入、sessionStorage 草稿与提炼防竞态守卫。
 */

export const BRANCH_EXCERPT_MAX = 4000 as const;
export const BRANCH_MERGE_TEXT_MAX = 4000 as const;
export const BRANCH_DISTILL_TEXT_MAX = 2000 as const;
export const BRANCH_DISCARD_REASON_MAX = 300 as const;

const DRAFT_STORAGE_PREFIX = 'covey.v2.branch.draft.';

export interface BranchEligibilityInput {
  kind?: 'topic' | 'butler' | 'lead';
  isGroupChat?: boolean;
  isOutside?: boolean;
  readonlyReason?: string | null;
  branchState?: 'exploring' | 'merged' | 'discarded' | null;
  supportsBranch?: boolean;
}

/** 仅私聊、非外部、非只读、未舍弃的普通话题支持发起静默共创。 */
export function canBranchFromTopic(input: BranchEligibilityInput): boolean {
  if (input.kind && input.kind !== 'topic') return false;
  if (input.isGroupChat || input.isOutside) return false;
  if (input.readonlyReason && input.readonlyReason.trim()) return false;
  if (input.branchState === 'discarded') return false;
  if (input.supportsBranch === false) return false;
  return true;
}

/** 按 Unicode 码点安全裁剪字符串，超限时补省略号（绝不静默截断）。 */
export function truncateByCodePoints(text: string, maxChars: number): { text: string; truncated: boolean } {
  if (maxChars <= 0) return { text: '', truncated: text.length > 0 };
  const chars = Array.from(text);
  if (chars.length <= maxChars) return { text, truncated: false };
  return {
    text: `${chars.slice(0, Math.max(0, maxChars - 1)).join('')}…`,
    truncated: true,
  };
}

export function codePointLength(text: string): number {
  return Array.from(text).length;
}

export interface SanitizedBranchParams {
  from: string | null;
  seq: number | null;
  project: string | null;
}

/** 解析共创链接参数：显式忽略 URL 中的 excerpt 字段，防止提示词注入。 */
export function sanitizeBranchUrlParams(search: string): SanitizedBranchParams {
  const params = new URLSearchParams(search);
  const rawFrom = params.get('from')?.trim() || null;
  const rawProject = params.get('project')?.trim() || null;
  const rawSeq = params.get('seq')?.trim();
  let seq: number | null = null;
  if (rawSeq && /^\d+$/u.test(rawSeq)) {
    const n = Number(rawSeq);
    if (Number.isSafeInteger(n) && n >= 1) seq = n;
  }
  return { from: rawFrom, seq, project: rawProject };
}

export interface BranchDraft {
  originTopicId: string;
  originNumber: number | null;
  excerpt: string;
  createdAt: number;
}

const memoryDrafts = new Map<string, BranchDraft>();

export function saveBranchDraft(draft: BranchDraft): BranchDraft {
  const clipped = truncateByCodePoints(draft.excerpt, BRANCH_EXCERPT_MAX).text;
  const clean: BranchDraft = { ...draft, excerpt: clipped };
  memoryDrafts.set(clean.originTopicId, clean);
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.setItem(`${DRAFT_STORAGE_PREFIX}${clean.originTopicId}`, JSON.stringify(clean));
    }
  } catch {
    /* 受限存储环境仅保留内存草稿 */
  }
  return clean;
}

export function readBranchDraft(originTopicId: string): BranchDraft | null {
  const inMem = memoryDrafts.get(originTopicId);
  if (inMem) return inMem;
  try {
    if (typeof sessionStorage !== 'undefined') {
      const raw = sessionStorage.getItem(`${DRAFT_STORAGE_PREFIX}${originTopicId}`);
      if (raw) {
        const parsed = JSON.parse(raw) as BranchDraft;
        if (parsed && parsed.originTopicId === originTopicId && typeof parsed.excerpt === 'string') {
          memoryDrafts.set(originTopicId, parsed);
          return parsed;
        }
      }
    }
  } catch {
    /* 忽略损坏草稿 */
  }
  return null;
}

export function clearBranchDraft(originTopicId: string): void {
  memoryDrafts.delete(originTopicId);
  try {
    if (typeof sessionStorage !== 'undefined') {
      sessionStorage.removeItem(`${DRAFT_STORAGE_PREFIX}${originTopicId}`);
    }
  } catch {
    /* ignore */
  }
}

export interface DistillRaceGuard {
  begin(): number;
  markManualEdit(): void;
  canApply(seq: number): { apply: boolean; reason?: 'stale' | 'manual_edit' };
  finish(seq: number): void;
}

/** 提炼防竞态守卫：自动与手动重提炼期间若用户手改草稿，绝不覆写用户输入。 */
export function createDistillRaceGuard(): DistillRaceGuard {
  let activeSeq = 0;
  let inFlight = false;
  let editedDuringFlight = false;

  return {
    begin(): number {
      activeSeq += 1;
      inFlight = true;
      editedDuringFlight = false;
      return activeSeq;
    },
    markManualEdit(): void {
      if (inFlight) editedDuringFlight = true;
    },
    canApply(seq: number): { apply: boolean; reason?: 'stale' | 'manual_edit' } {
      if (seq !== activeSeq) return { apply: false, reason: 'stale' };
      if (editedDuringFlight) return { apply: false, reason: 'manual_edit' };
      return { apply: true };
    },
    finish(seq: number): void {
      if (seq === activeSeq) {
        inFlight = false;
      }
    },
  };
}

export function validateMergeText(text: string): { ok: boolean; length: number; error?: string } {
  const trimmed = text.trim();
  const length = codePointLength(trimmed);
  if (length === 0) {
    return { ok: false, length: 0, error: '请先填写或提炼要并回原话题的结论' };
  }
  if (length > BRANCH_MERGE_TEXT_MAX) {
    return {
      ok: false,
      length,
      error: `并回正文不能超过 ${BRANCH_MERGE_TEXT_MAX} 字（当前 ${length} 字）`,
    };
  }
  return { ok: true, length };
}

export function validateDiscardReason(reason: string): { ok: boolean; length: number; error?: string } {
  const length = codePointLength(reason.trim());
  if (length > BRANCH_DISCARD_REASON_MAX) {
    return {
      ok: false,
      length,
      error: `不采纳原因请控制在 ${BRANCH_DISCARD_REASON_MAX} 字以内（当前 ${length} 字）`,
    };
  }
  return { ok: true, length };
}
