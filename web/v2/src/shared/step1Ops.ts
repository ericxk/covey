/**
 * Covey 2.0 第一步写操作构造器与允许键白名单校验（严格对齐附录 A6 #5）：
 * - 仅允许 say / stop / recover / answer 四类操作，严禁携带 expect_rev；
 * - say 禁 target_room / files / reuse_images / web_reply；
 * - stop 必须且只能二选一 target_job_id（停在跑任务）或 job_id（撤回排队）；
 * - recover 第一步仅允许 action="retry"；
 * - answer 强制 6 种动作模式严格互斥，禁传 files / reuse_images / ask。
 */
import {
  QUESTION_TOKEN_PATTERN,
  STEP1_WRITE_OPS,
  type HubOpRequest,
  type Step1WriteOpKind,
} from './protocol';

export const SAY_TEXT_MAX_CHARS = 20_000 as const;
export const ANSWER_NOTE_MAX_CHARS = 20_000 as const;

const STEP1_OP_SET: ReadonlySet<string> = new Set(STEP1_WRITE_OPS);
const POS_INT_STR_RE = /^[1-9]\d*$/u;

const SAY_ALLOWED_KEYS = new Set(['text', 'delivery', 'seen_status']);
const STOP_ALLOWED_KEYS = new Set(['target_job_id', 'job_id', 'seen_status']);
const RECOVER_ALLOWED_KEYS = new Set(['job_id', 'action', 'seen_status']);
const ANSWER_ACTION_BOOL_KEYS = [
  'skip',
  'delegate',
  'aside',
  'restore',
  'hold_auto',
  'stop_auto',
  'override_auto',
] as const;

export type AnswerActionKey = (typeof ANSWER_ACTION_BOOL_KEYS)[number];
export type AnswerFieldValue = string | readonly string[] | { readonly skip: true };
export type AnswerMap = Record<string, AnswerFieldValue>;

export function isStep1WriteOpKind(kind: string): kind is Step1WriteOpKind {
  return STEP1_OP_SET.has(kind);
}

export function normalizePositiveJobId(raw: string | number | null | undefined): string | null {
  if (typeof raw === 'number') {
    return Number.isSafeInteger(raw) && raw > 0 ? String(raw) : null;
  }
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  return POS_INT_STR_RE.test(trimmed) ? trimmed : null;
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return Boolean(val) && typeof val === 'object' && !Array.isArray(val);
}

function codePointLen(text: string): number {
  return Array.from(text).length;
}

/** 统计去空白后的 Unicode 码点字数（与后端 Python len(value.strip()) 口径一致）。 */
export function countTrimmedChars(text: string): number {
  return codePointLen(text.trim());
}

/** 共享补充说明长度校验（表单与 validateStep1OpRequest 共用唯一入口）。 */
export function validateAnswerNote(note: string): string | null {
  const len = countTrimmedChars(note);
  if (len > ANSWER_NOTE_MAX_CHARS) {
    return `补充说明不能超过 ${ANSWER_NOTE_MAX_CHARS} 字（当前 ${len} 字）`;
  }
  return null;
}

function validateSeenStatus(payload: Record<string, unknown>): string | null {
  if ('seen_status' in payload && payload.seen_status !== undefined) {
    if (typeof payload.seen_status !== 'string') {
      return 'seen_status 必须是字符串';
    }
  }
  return null;
}

function validateAnswerValue(value: unknown): boolean {
  if (typeof value === 'string') return true;
  if (Array.isArray(value)) {
    return value.length > 0 && value.every((item) => typeof item === 'string');
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value);
    return keys.length === 1 && keys[0] === 'skip' && value.skip === true;
  }
  return false;
}

/** 校验第一步 POST /api/v1/ops 请求体；合法返回 null，非法返回中文错误原因。 */
export function validateStep1OpRequest(req: HubOpRequest): string | null {
  if (!isPlainObject(req)) return '请求体必须是对象';
  if ('expect_rev' in req && req.expect_rev !== undefined) {
    return '第一步写操作不得携带 expect_rev';
  }
  if (!isStep1WriteOpKind(req.kind)) {
    return `第一步不支持的写操作类型：${String(req.kind)}`;
  }
  const topicId = typeof req.target?.topic_id === 'string' ? req.target.topic_id.trim() : '';
  if (!topicId) {
    return '缺少目标话题编号（target.topic_id）';
  }
  if (!isPlainObject(req.payload)) {
    return 'payload 必须是对象';
  }
  const p = req.payload;

  if ('files' in p || 'reuse_images' in p) {
    return '暂不支持带附件作答或发话，请到旧页面或飞书处理';
  }

  if (req.kind === 'say') {
    for (const key of Object.keys(p)) {
      if (!SAY_ALLOWED_KEYS.has(key)) {
        return `say 不允许包含字段：${key}`;
      }
    }
    if (typeof p.text !== 'string') return '消息内容必须是字符串';
    const trimmed = p.text.trim();
    if (!trimmed) return '消息内容不能为空';
    if (codePointLen(trimmed) > SAY_TEXT_MAX_CHARS) {
      return `消息正文不能超过 ${SAY_TEXT_MAX_CHARS} 字`;
    }
    if ('delivery' in p && p.delivery !== undefined) {
      if (p.delivery !== 'steer' && p.delivery !== 'queue') {
        return 'delivery 仅允许 steer 或 queue';
      }
    }
    return validateSeenStatus(p);
  }

  if (req.kind === 'stop') {
    for (const key of Object.keys(p)) {
      if (!STOP_ALLOWED_KEYS.has(key)) {
        return `stop 不允许包含字段：${key}`;
      }
    }
    const hasTarget = 'target_job_id' in p && p.target_job_id !== undefined;
    const hasJob = 'job_id' in p && p.job_id !== undefined;
    if (hasTarget === hasJob) {
      return 'stop 必须且只能二选一提供 target_job_id 或 job_id';
    }
    const rawId = hasTarget ? p.target_job_id : p.job_id;
    if (typeof rawId !== 'string' || !POS_INT_STR_RE.test(rawId)) {
      return '任务编号必须是正整数字符串';
    }
    return validateSeenStatus(p);
  }

  if (req.kind === 'recover') {
    for (const key of Object.keys(p)) {
      if (!RECOVER_ALLOWED_KEYS.has(key)) {
        return `recover 不允许包含字段：${key}`;
      }
    }
    if (typeof p.job_id !== 'string' || !POS_INT_STR_RE.test(p.job_id)) {
      return 'recover 缺少有效的正整数任务编号（job_id）';
    }
    if (p.action !== 'retry') {
      return '第一步 recover 仅支持 retry';
    }
    return validateSeenStatus(p);
  }

  // kind === 'answer'
  if (typeof p.token !== 'string' || !QUESTION_TOKEN_PATTERN.test(p.token)) {
    return '缺少有效的问题卡凭据（token）';
  }
  if ('from_project_inline' in p && p.from_project_inline !== undefined) {
    if (typeof p.from_project_inline !== 'boolean') {
      return 'from_project_inline 必须是布尔值';
    }
  }

  const activeActions: AnswerActionKey[] = [];
  for (const key of ANSWER_ACTION_BOOL_KEYS) {
    if (key in p && p[key] !== undefined) {
      if (p[key] !== true) {
        return `动作键 ${key} 只能为 true 或省略`;
      }
      activeActions.push(key);
    }
  }
  if (activeActions.length > 1) {
    return `动作键互斥，不能同时传递：${activeActions.join(', ')}`;
  }

  const action: AnswerActionKey | 'normal' =
    activeActions.length === 1 ? activeActions[0] : 'normal';
  const allowedByMode: Record<AnswerActionKey | 'normal', ReadonlySet<string>> = {
    normal: new Set(['token', 'answers', 'note', 'from_project_inline']),
    skip: new Set(['token', 'skip', 'answers', 'note', 'from_project_inline']),
    delegate: new Set(['token', 'delegate', 'note', 'from_project_inline']),
    aside: new Set(['token', 'aside', 'from_project_inline']),
    restore: new Set(['token', 'restore', 'from_project_inline']),
    hold_auto: new Set(['token', 'hold_auto', 'from_project_inline']),
    stop_auto: new Set(['token', 'stop_auto', 'from_project_inline']),
    override_auto: new Set(['token', 'override_auto', 'from_project_inline']),
  };
  const allowed = allowedByMode[action];
  for (const key of Object.keys(p)) {
    if (!allowed.has(key)) {
      return `answer（${action}）不允许包含字段：${key}`;
    }
  }

  if (action === 'normal') {
    if (!isPlainObject(p.answers)) {
      return '正常作答必须提供 answers 对象';
    }
    for (const [k, v] of Object.entries(p.answers)) {
      if (!k.trim() || !validateAnswerValue(v)) {
        return `问题「${k}」的回答格式无效`;
      }
    }
    if ('note' in p && p.note !== undefined) {
      if (typeof p.note !== 'string') {
        return '补充说明（note）必须是字符串';
      }
      const noteErr = validateAnswerNote(p.note);
      if (noteErr) return noteErr;
    }
    const answerKeys = Object.keys(p.answers);
    const trimmedNote = typeof p.note === 'string' ? p.note.trim() : '';
    if (answerKeys.length === 0 && !trimmedNote) {
      return '请先选择答案或填写补充说明';
    }
    return null;
  }

  if (action === 'skip') {
    if (typeof p.note !== 'string' || !p.note.trim()) {
      return '跳过全部题目只发补充说明时，必须填写非空补充说明';
    }
    const noteErr = validateAnswerNote(p.note);
    if (noteErr) return noteErr;
    if ('answers' in p && p.answers !== undefined) {
      if (!isPlainObject(p.answers) || Object.keys(p.answers).length > 0) {
        return 'skip 模式的 answers 必须为空对象 {}';
      }
    }
    return null;
  }

  if (action === 'delegate') {
    if ('note' in p && p.note !== undefined) {
      if (typeof p.note !== 'string') {
        return '补充说明（note）必须是字符串';
      }
      const noteErr = validateAnswerNote(p.note);
      if (noteErr) return noteErr;
    }
    return null;
  }

  return null;
}

function assertValidOp(req: HubOpRequest): HubOpRequest {
  const err = validateStep1OpRequest(req);
  if (err) throw new Error(err);
  return req;
}

export function buildSayOpRequest(params: {
  topicId: string;
  text: string;
  delivery?: 'steer' | 'queue';
  seenStatus?: string;
}): HubOpRequest {
  const payload: Record<string, unknown> = { text: params.text.trim() };
  if (params.delivery) payload.delivery = params.delivery;
  if (params.seenStatus) payload.seen_status = params.seenStatus;
  return assertValidOp({
    kind: 'say',
    target: { topic_id: params.topicId.trim() },
    payload,
  });
}

export function buildStopTurnOpRequest(params: {
  topicId: string;
  targetJobId: string | number;
  seenStatus?: string;
}): HubOpRequest {
  const jobId = normalizePositiveJobId(params.targetJobId);
  if (!jobId) {
    throw new Error('缺少有效的在跑任务编号（target_job_id），暂不能发送停止');
  }
  const payload: Record<string, unknown> = { target_job_id: jobId };
  if (params.seenStatus) payload.seen_status = params.seenStatus;
  return assertValidOp({
    kind: 'stop',
    target: { topic_id: params.topicId.trim() },
    payload,
  });
}

export function buildWithdrawQueuedOpRequest(params: {
  topicId: string;
  jobId: string | number;
  seenStatus?: string;
}): HubOpRequest {
  const jobId = normalizePositiveJobId(params.jobId);
  if (!jobId) {
    throw new Error('缺少有效的排队任务编号（job_id），暂不能撤回');
  }
  const payload: Record<string, unknown> = { job_id: jobId };
  if (params.seenStatus) payload.seen_status = params.seenStatus;
  return assertValidOp({
    kind: 'stop',
    target: { topic_id: params.topicId.trim() },
    payload,
  });
}

export function buildRetryTurnOpRequest(params: {
  topicId: string;
  jobId: string | number;
  seenStatus?: string;
}): HubOpRequest {
  const jobId = normalizePositiveJobId(params.jobId);
  if (!jobId) {
    throw new Error('缺少有效的任务编号（job_id），暂不能发起重试');
  }
  const payload: Record<string, unknown> = { job_id: jobId, action: 'retry' };
  if (params.seenStatus) payload.seen_status = params.seenStatus;
  return assertValidOp({
    kind: 'recover',
    target: { topic_id: params.topicId.trim() },
    payload,
  });
}

export type AnswerOpParams =
  | {
      mode: 'normal';
      topicId: string;
      token: string;
      answers: AnswerMap;
      note?: string;
      fromProjectInline?: boolean;
    }
  | {
      mode: 'skip';
      topicId: string;
      token: string;
      note: string;
      fromProjectInline?: boolean;
    }
  | {
      mode: 'delegate';
      topicId: string;
      token: string;
      note?: string;
      fromProjectInline?: boolean;
    }
  | {
      mode: 'aside' | 'restore' | 'hold_auto' | 'stop_auto' | 'override_auto';
      topicId: string;
      token: string;
      fromProjectInline?: boolean;
    };

export function buildAnswerOpRequest(params: AnswerOpParams): HubOpRequest {
  const payload: Record<string, unknown> = { token: params.token.trim() };
  if (params.fromProjectInline !== undefined) {
    payload.from_project_inline = params.fromProjectInline;
  }

  switch (params.mode) {
    case 'normal': {
      payload.answers = params.answers;
      const note = params.note?.trim();
      if (note) payload.note = note;
      break;
    }
    case 'skip': {
      payload.skip = true;
      payload.answers = {};
      payload.note = params.note.trim();
      break;
    }
    case 'delegate': {
      payload.delegate = true;
      const note = params.note?.trim();
      if (note) payload.note = note;
      break;
    }
    case 'aside':
    case 'restore':
    case 'hold_auto':
    case 'stop_auto':
    case 'override_auto': {
      payload[params.mode] = true;
      break;
    }
  }

  return assertValidOp({
    kind: 'answer',
    target: { topic_id: params.topicId.trim() },
    payload,
  });
}
