/**
 * Covey 2.0 完整直接答题问题卡（QuestionCard）：
 * - 单选、多选、自由输入、多题一卡（不限题数）、每题“都不合适，自己写”与“不回答此题”、整卡补充说明；
 * - 专项卡（负责人提问、背景摘要、来源话题 T 号跳转；triage held 120 秒隐藏）；
 * - 快捷与托管动作：交给你定（delegate）、不处理/撤销（aside/restore）、先等我（hold_auto）、停下来/改选（stop_auto/override_auto）；
 * - 绝不预选第一项；按 token 存本地草稿；submitting/uncertain 锁态与飞书跳转；别处答掉后收成一行并留“复制草稿”按钮；
 * - 不支持带附件作答，给出旧页面/飞书直达提示。
 */
import * as React from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  Clock,
  Copy,
  ExternalLink,
  Hand,
  Loader2,
  PauseCircle,
  RotateCcw,
  Send,
  Sparkles,
  Square,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { formatHubErrorMessage, NETWORK_ERROR_ZH } from '@v2/net';
import {
  ANSWER_NOTE_MAX_CHARS,
  buildAnswerOpRequest,
  countTrimmedChars,
  validateAnswerNote,
  type QuestionSubItemDto,
  type TopicLinks,
} from '@v2/shared';
import { useInflightOps, useQuestion, useStore, useTopic, useTopicPageOpIds } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import { formatClockTime } from '../runtime/liveStages';
import { canReuseFailedAnswerOp, isRetryableApiErrorCode } from '../runtime/mockWorkspace';
import { useImeGuard } from '../runtime/sharedHelpers';
import { useEntitiesByIds } from '../runtime/storeHooks';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import {
  buildQuestionSubmitParams,
  canSubmitDelegateWithNote,
  canSubmitQuestionForm,
  canSubmitSkipWithNote,
  clearQuestionDraft,
  describeClosedBy,
  displayOptionLabel,
  formatDraftForCopy,
  getChoice,
  hasDraftContent,
  isFreeTextSubQuestion,
  isOptionRecommended,
  isSubQuestionAnswered,
  loadQuestionDraft,
  normalizeSubQuestions,
  resolveSubQuestionKey,
  saveQuestionDraft,
  setTypedChoice,
  toggleOptionChoice,
  toggleSkipSubQuestion,
  toggleWriteOwnChoice,
  type QuestionItemChoice,
} from './questionCardLogic';

export interface QuestionCardProps {
  questionId: string;
  links?: TopicLinks | null;
  fromProjectInline?: boolean;
}

async function copyPlainText(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* fallback below */
  }
  try {
    if (typeof document !== 'undefined') {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return ok;
    }
  } catch {
    return false;
  }
  return false;
}

function SubQuestionBlock({
  subQ,
  index,
  total,
  qKey,
  choice,
  locked,
  onPickOption,
  onToggleWriteOwn,
  onTypeText,
  onToggleSkip,
  ime,
}: {
  subQ: QuestionSubItemDto;
  index: number;
  total: number;
  qKey: string;
  choice: QuestionItemChoice;
  locked: boolean;
  onPickOption: (label: string) => void;
  onToggleWriteOwn: () => void;
  onTypeText: (value: string) => void;
  onToggleSkip: () => void;
  ime: ReturnType<typeof useImeGuard>;
}): React.ReactElement {
  const isFree = isFreeTextSubQuestion(subQ);
  const options = subQ.options ?? [];
  const multiple = Boolean(subQ.multiple);
  const pack = subQ.decision_pack;

  return (
    <div
      data-sub-question={qKey}
      className={cn(
        'flex flex-col gap-2.5',
        total > 1 && 'rounded-ctl border border-line bg-page/50 p-3',
      )}
    >
      <div className="flex flex-wrap items-start gap-2">
        {total > 1 ? (
          <span className="inline-flex h-5 shrink-0 items-center rounded-chip bg-inset px-1.5 font-mono text-[11px] font-semibold text-ink-2 tabular-nums">
            {index + 1}/{total}
          </span>
        ) : null}
        {subQ.header ? <Badge tone="neutral">{subQ.header}</Badge> : null}
        {multiple ? <Badge tone="neutral">多选</Badge> : null}
        {subQ.must_owner ? <Badge tone="warn">须本人定</Badge> : null}
      </div>

      <h3 className="m-0 min-w-0 max-w-full break-words [overflow-wrap:anywhere] text-[14px] font-semibold leading-snug text-ink">
        {subQ.question || subQ.header || `问题 ${index + 1}`}
      </h3>

      {subQ.context ? (
        <p className="m-0 min-w-0 max-w-full whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-[13px] leading-relaxed text-ink-2">
          <TopicText text={subQ.context} />
        </p>
      ) : null}

      {pack && (pack.background || pack.evidence || pack.cost) ? (
        <dl className="m-0 grid grid-cols-1 gap-2 rounded-ctl border border-line bg-surface p-2.5 text-[12px] sm:grid-cols-2">
          {pack.background ? (
            <div className="min-w-0">
              <dt className="font-semibold text-ink-3">前文背景</dt>
              <dd className="mt-0.5 ml-0 min-w-0 max-w-full whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-ink-2">
                <TopicText text={pack.background} />
              </dd>
            </div>
          ) : null}
          {pack.evidence ? (
            <div className="min-w-0">
              <dt className="font-semibold text-ink-3">实测依据</dt>
              <dd className="mt-0.5 ml-0 min-w-0 max-w-full whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-ink-2">
                <TopicText text={pack.evidence} />
              </dd>
            </div>
          ) : null}
          {pack.cost ? (
            <div className="min-w-0 sm:col-span-2">
              <dt className="font-semibold text-ink-3">不选推荐的代价</dt>
              <dd className="mt-0.5 ml-0 min-w-0 max-w-full whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-ink-2">
                <TopicText text={pack.cost} />
              </dd>
            </div>
          ) : null}
        </dl>
      ) : null}

      {!isFree ? (
        <div className="flex flex-col gap-1.5" role={multiple ? 'group' : 'radiogroup'}>
          {options.map((opt, optIdx) => {
            const active = choice.picked.includes(opt.label);
            const rec = isOptionRecommended(opt);
            return (
              <button
                key={`${opt.id ?? optIdx}-${opt.label}`}
                type="button"
                role={multiple ? 'checkbox' : 'radio'}
                aria-checked={active}
                disabled={locked}
                data-question-option={`${qKey}:${optIdx}`}
                onClick={() => onPickOption(opt.label)}
                className={cn(
                  'v2-focus flex min-w-0 w-full max-w-full cursor-pointer items-start gap-2.5 overflow-hidden rounded-ctl border px-3 py-2.5 text-left transition-colors duration-(--v2-dur-color) disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-(--v2-hit)',
                  active
                    ? 'border-brand-line bg-brand-tint/70'
                    : 'border-line bg-surface hover:border-line-strong hover:bg-hover/60',
                )}
              >
                <span
                  aria-hidden="true"
                  className={cn(
                    'mt-0.5 inline-flex size-4 shrink-0 items-center justify-center border text-[11px]',
                    multiple ? 'rounded-[4px]' : 'rounded-full',
                    active
                      ? 'border-brand bg-brand text-brand-fg'
                      : 'border-line-strong bg-surface',
                  )}
                >
                  {active ? <Check className="size-3" /> : null}
                </span>
                <span className="min-w-0 max-w-full flex-1">
                  <span className="flex min-w-0 max-w-full flex-wrap items-center gap-1.5 text-[13px] font-medium text-ink">
                    <span className="min-w-0 max-w-full break-words [overflow-wrap:anywhere]">
                      {displayOptionLabel(opt.label)}
                    </span>
                    {rec ? <Badge tone="brand">推荐</Badge> : null}
                  </span>
                  {opt.description ? (
                    <span className="mt-0.5 block min-w-0 max-w-full break-words [overflow-wrap:anywhere] text-[12px] text-ink-2">
                      {opt.description}
                    </span>
                  ) : null}
                  {opt.cost_if_not ? (
                    <span className="mt-0.5 block min-w-0 max-w-full break-words [overflow-wrap:anywhere] text-[11px] text-ink-3">
                      不选它的代价：{opt.cost_if_not}
                    </span>
                  ) : null}
                </span>
              </button>
            );
          })}
        </div>
      ) : (
        <textarea
          rows={2}
          disabled={locked || choice.skip}
          value={choice.typed}
          onChange={(e) => onTypeText(e.target.value)}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          data-question-free-input={qKey}
          placeholder="输入你的回答…"
          className="v2-focus w-full resize-y rounded-ctl border border-line bg-field px-3 py-2 text-[13px] text-ink outline-none placeholder:text-placeholder disabled:opacity-60 pointer-coarse:text-[16px]"
        />
      )}

      {/* 次要动作：都不合适，自己写 / 不回答此题 */}
      <div className="flex flex-wrap items-center gap-1.5">
        {!isFree ? (
          <button
            type="button"
            disabled={locked}
            aria-pressed={choice.other}
            data-question-write-own={qKey}
            onClick={onToggleWriteOwn}
            className={cn(
              'v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-chip border px-2.5 py-1 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-(--v2-hit)',
              choice.other
                ? 'border-brand-line bg-brand-tint text-brand-ink'
                : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
            )}
          >
            {choice.other ? <Check className="size-3" /> : null}
            <span>都不合适，自己写</span>
          </button>
        ) : null}

        <button
          type="button"
          disabled={locked}
          aria-pressed={choice.skip}
          data-question-skip-one={qKey}
          onClick={onToggleSkip}
          className={cn(
            'v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-chip border px-2.5 py-1 text-[12px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-60 pointer-coarse:min-h-(--v2-hit)',
            choice.skip
              ? 'border-brand-line bg-brand-tint text-brand-ink'
              : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
          )}
        >
          {choice.skip ? <Check className="size-3" /> : null}
          <span>不回答此题</span>
        </button>
      </div>

      {!isFree && choice.other && !choice.skip ? (
        <textarea
          rows={2}
          disabled={locked}
          value={choice.typed}
          onChange={(e) => onTypeText(e.target.value)}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          data-question-own-input={qKey}
          placeholder="写下你的做法或替代方案…"
          className="v2-focus w-full resize-y rounded-ctl border border-brand-line bg-field px-3 py-2 text-[13px] text-ink outline-none placeholder:text-placeholder disabled:opacity-60 pointer-coarse:text-[16px]"
        />
      ) : null}
    </div>
  );
}

export function QuestionCard({
  questionId,
  links,
  fromProjectInline,
}: QuestionCardProps): React.ReactElement | null {
  const q = useQuestion(questionId);
  const topic = useTopic(q?.topic_id);
  const store = useStore();
  const { engine, hubClient } = useWorkspace();
  const ime = useImeGuard();
  const topicOpIds = useTopicPageOpIds(q?.topic_id);
  const topicOps = useEntitiesByIds('page_op', topicOpIds);
  const inflightOps = useInflightOps();

  const token = q?.token ?? '';
  const selfMarkVer = useWorkspaceScope(`answer:${token}`);
  const effectiveLinks = links ?? topic?.links ?? null;

  // 从 localStorage 按 token 恢复本地草稿；绝不预选第一项。
  const [draftState, setDraftState] = React.useState<{
    token: string;
    choices: Record<string, QuestionItemChoice>;
    note: string;
  }>(() => {
    const loaded = token ? loadQuestionDraft(token) : null;
    return {
      token,
      choices: loaded?.choices ?? {},
      note: loaded?.note ?? '',
    };
  });
  const [busyAction, setBusyAction] = React.useState<string | null>(null);
  const [draftDismissed, setDraftDismissed] = React.useState(false);

  React.useEffect(() => {
    if (!token) return;
    if (draftState.token === token) return;
    const loaded = loadQuestionDraft(token);
    setDraftState({
      token,
      choices: loaded?.choices ?? {},
      note: loaded?.note ?? '',
    });
    setDraftDismissed(false);
  }, [draftState.token, token]);

  // 问题卡缺失详细 questions[] 且仍为活跃态时按需拉取一次详情
  React.useEffect(() => {
    if (!q || q.status === 'held') return undefined;
    if (Array.isArray(q.questions) && q.questions.length > 0) return undefined;
    const ctrl = new AbortController();
    void engine.loadQuestionDetail(q.token, ctrl.signal).catch(() => {
      /* 详情接口不可用时退化展示已有标题 */
    });
    return () => ctrl.abort();
  }, [engine, q]);

  const choices = draftState.token === token ? draftState.choices : {};
  const note = draftState.token === token ? draftState.note : '';

  // 本浏览器已亲自提交并收敛到 answered 时清掉草稿；别处答掉则保留草稿供“复制草稿”
  React.useEffect(() => {
    if (!q || !token) return;
    if (q.status === 'answered' && engine.wasAnsweredBySelf(token)) {
      clearQuestionDraft(token);
      setDraftState({ token, choices: {}, note: '' });
    }
  }, [engine, q, selfMarkVer, token]);

  if (!q) return null;
  // triage 120 秒由负责人先看（held）严禁露出
  if (q.status === 'held') return null;

  const subQuestions = normalizeSubQuestions(q);
  const isProjectAsk = q.origin === 'project_ask' || Boolean(q.project_id);
  const activeOpForToken = topicOps.find(
    (op) =>
      op.kind === 'answer' &&
      op.payload?.token === token &&
      (op.state === 'accepted' || op.state === 'running'),
  );
  const failedOpForToken = inflightOps.find(
    (op) =>
      op.kind === 'answer' &&
      op.payload?.token === token &&
      (op.status === 'retrying' ||
        (op.status === 'failed' && isRetryableApiErrorCode(op.error?.code))),
  );
  const hasUnsubmittedDraft = !draftDismissed && hasDraftContent(choices, note);

  const persistDraft = (
    nextChoices: Record<string, QuestionItemChoice>,
    nextNote: string,
  ): void => {
    setDraftState({ token, choices: nextChoices, note: nextNote });
    saveQuestionDraft({
      token,
      choices: nextChoices,
      note: nextNote,
      updatedAt: Date.now(),
    });
  };

  const handleCopyDraft = async (): Promise<void> => {
    const text = formatDraftForCopy(subQuestions, choices, note);
    const ok = await copyPlainText(text);
    if (ok) {
      toast.success('已复制未提交草稿');
    } else {
      toast.error('浏览器未允许自动复制，请手动选取');
    }
  };

  const handleClearResidualDraft = (): void => {
    clearQuestionDraft(token);
    setDraftState({ token, choices: {}, note: '' });
    setDraftDismissed(true);
  };

  const runAction = async (
    label: string,
    fn: () => Promise<unknown>,
    opts?: { clearDraftOnOk?: boolean; okToast?: string },
  ): Promise<void> => {
    if (busyAction) return;
    setBusyAction(label);
    try {
      await fn();
      if (opts?.clearDraftOnOk) {
        clearQuestionDraft(token);
        setDraftState({ token, choices: {}, note: '' });
      }
      if (opts?.okToast) toast.success(opts.okToast);
    } catch (err) {
      toast.error(formatHubErrorMessage(err, '操作未成功，请重试'));
    } finally {
      setBusyAction(null);
    }
  };

  // ── 1) 已回答（收成一行，保留托管控制与别处答掉时的“复制草稿”） ──────────────
  if (q.status === 'answered') {
    const selfAnswered = engine.wasAnsweredBySelf(token);
    const closedTag = describeClosedBy(q.closed_by, q.status);
    const answerPreview = q.answer_text?.trim() || q.title?.trim() || '';
    const whenText = formatClockTime(q.answered_at);
    const ctrl = q.auto_control;

    return (
      <article
        data-question-card={q.id}
        data-question-status="answered"
        className="flex flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-2.5 text-[13px]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <CheckCircle2 className="size-4 shrink-0 text-ok-ink" />
            <span className="min-w-0 break-words font-medium text-ink">
              {selfAnswered
                ? answerPreview
                  ? `已回答：${answerPreview}`
                  : '已回答'
                : answerPreview
                  ? `已在别处回答：${answerPreview}`
                  : '已在别处回答'}
            </span>
            <Badge tone={q.closed_by === 'night_auto' ? 'warn' : 'neutral'}>{closedTag}</Badge>
            {ctrl?.state_label ? <Badge tone="neutral">{ctrl.state_label}</Badge> : null}
            {whenText ? (
              <span className="font-mono text-[11px] text-ink-3 tabular-nums">{whenText}</span>
            ) : null}
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-1.5">
            {ctrl?.can_stop ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={busyAction !== null}
                data-question-stop-auto={q.token}
                onClick={() =>
                  void runAction(
                    'stop_auto',
                    () =>
                      engine.submitQuestionAnswer({
                        mode: 'stop_auto',
                        topicId: q.topic_id,
                        token: q.token,
                        fromProjectInline,
                      }),
                    { okToast: '已发送停止自动推进指令' },
                  )
                }
              >
                <Square className="size-3 fill-current" />
                <span>{busyAction === 'stop_auto' ? '处理中…' : '停下来'}</span>
              </Button>
            ) : null}
            {ctrl?.can_override ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={busyAction !== null}
                data-question-override-auto={q.token}
                onClick={() =>
                  void runAction(
                    'override_auto',
                    () =>
                      engine.submitQuestionAnswer({
                        mode: 'override_auto',
                        topicId: q.topic_id,
                        token: q.token,
                        fromProjectInline,
                      }),
                    { okToast: '已申请重开问题卡改选' },
                  )
                }
              >
                <RotateCcw className="size-3" />
                <span>{busyAction === 'override_auto' ? '处理中…' : '改选'}</span>
              </Button>
            ) : null}
          </div>
        </div>

        {hasUnsubmittedDraft && !selfAnswered ? (
          <div
            data-question-residual-draft={q.token}
            className="flex flex-wrap items-center justify-between gap-2 rounded-chip border border-warn-line bg-warn-tint/70 px-2.5 py-1.5 text-[12px] text-warn-ink"
          >
            <span>本题已由别处回答，你刚才写下的草稿仍已保留，可一键复制。</span>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button
                variant="secondary"
                size="sm"
                data-copy-draft={q.token}
                onClick={() => void handleCopyDraft()}
              >
                <Copy className="size-3" />
                <span>复制草稿</span>
              </Button>
              <Button variant="quiet" size="sm" onClick={handleClearResidualDraft}>
                <X className="size-3.5" />
                <span className="sr-only">清除草稿</span>
              </Button>
            </div>
          </div>
        ) : null}
      </article>
    );
  }

  // ── 2) 已收起 / 不处理（收成一行，set_aside 且 restorable 时露出“撤销”） ────
  if (q.status === 'cancelled' || q.status === 'expired') {
    const reasonText = describeClosedBy(q.closed_by, q.status);
    const canRestore = q.closed_by === 'set_aside' && q.restorable === true;
    const whenText = formatClockTime(q.answered_at);

    return (
      <article
        data-question-card={q.id}
        data-question-status={q.status}
        className="flex flex-col gap-2 rounded-ctl border border-line bg-page/70 px-3.5 py-2.5 text-[13px] text-ink-2"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
            <Badge tone="neutral">已收起</Badge>
            <span className="min-w-0 break-words">{reasonText}</span>
            {q.title ? <span className="truncate text-[12px] text-ink-3">（{q.title}）</span> : null}
            {whenText ? (
              <span className="font-mono text-[11px] text-ink-3 tabular-nums">{whenText}</span>
            ) : null}
          </div>

          {canRestore ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={busyAction !== null}
              data-question-restore={q.token}
              onClick={() =>
                void runAction(
                  'restore',
                  () =>
                    engine.submitQuestionAnswer({
                      mode: 'restore',
                      topicId: q.topic_id,
                      token: q.token,
                      fromProjectInline,
                    }),
                  { okToast: '已发送撤销不处理请求' },
                )
              }
            >
              <RotateCcw className="size-3" />
              <span>{busyAction === 'restore' ? '撤销中…' : '撤销'}</span>
            </Button>
          ) : null}
        </div>

        {hasUnsubmittedDraft ? (
          <div
            data-question-residual-draft={q.token}
            className="flex flex-wrap items-center justify-between gap-2 rounded-chip border border-line bg-surface px-2.5 py-1.5 text-[12px] text-ink-2"
          >
            <span>本题已收起，你之前填写的草稿仍可复制留存。</span>
            <div className="flex shrink-0 items-center gap-1.5">
              <Button
                variant="secondary"
                size="sm"
                data-copy-draft={q.token}
                onClick={() => void handleCopyDraft()}
              >
                <Copy className="size-3" />
                <span>复制草稿</span>
              </Button>
              <Button variant="quiet" size="sm" onClick={handleClearResidualDraft}>
                <X className="size-3.5" />
                <span className="sr-only">清除草稿</span>
              </Button>
            </div>
          </div>
        ) : null}
      </article>
    );
  }

  // ── 3) 未知问题卡状态只读收起（不误落入可编辑表单） ──────────────────────────
  if (q.status !== 'open' && q.status !== 'submitting' && q.status !== 'uncertain') {
    return (
      <article
        data-question-card={q.id}
        data-question-status={q.status}
        className="flex flex-col gap-2 rounded-ctl border border-line bg-page/70 px-3.5 py-2.5 text-[13px] text-ink-2"
      >
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="neutral">{String(q.status || '未知状态')}</Badge>
          {q.title ? <span className="min-w-0 break-words text-ink">{q.title}</span> : null}
        </div>
        {hasUnsubmittedDraft ? (
          <div
            data-question-residual-draft={q.token}
            className="flex flex-wrap items-center justify-between gap-2 rounded-chip border border-line bg-surface px-2.5 py-1.5 text-[12px] text-ink-2"
          >
            <span>当前问题状态暂不可直接提交，你之前填写的草稿仍可复制留存。</span>
            <Button
              variant="secondary"
              size="sm"
              data-copy-draft={q.token}
              onClick={() => void handleCopyDraft()}
            >
              <Copy className="size-3" />
              <span>复制草稿</span>
            </Button>
          </div>
        ) : null}
      </article>
    );
  }

  // ── 4) open / submitting / uncertain 完整卡片 ──────────────────────────────
  const isSubmitting = q.status === 'submitting';
  const isUncertain = q.status === 'uncertain';
  const isRetryingFailed = failedOpForToken?.status === 'retrying';
  const hasRetryableFailed = failedOpForToken?.status === 'failed';
  const locked =
    isSubmitting ||
    isUncertain ||
    busyAction !== null ||
    Boolean(activeOpForToken) ||
    isRetryingFailed;
  const noteCharCount = countTrimmedChars(note);
  const noteError = validateAnswerNote(note);
  const formReady = canSubmitQuestionForm(subQuestions, choices, note);
  let currentMatchesFailedOp = false;
  if (hasRetryableFailed && failedOpForToken && formReady) {
    try {
      const candidateReq = buildAnswerOpRequest(
        buildQuestionSubmitParams(q, choices, note, { fromProjectInline }),
      );
      currentMatchesFailedOp = canReuseFailedAnswerOp(failedOpForToken, candidateReq);
    } catch {
      currentMatchesFailedOp = false;
    }
  }
  const primaryRetriesFailedOp =
    hasRetryableFailed && !noteError && (currentMatchesFailedOp || !formReady);
  const canSubmit = !locked && !noteError && (formReady || hasRetryableFailed);
  const canSkipAllWithNote = !locked && canSubmitSkipWithNote(note);
  const canDelegate = !locked && canSubmitDelegateWithNote(note);
  const answeredCount = subQuestions.filter((subQ, idx) =>
    isSubQuestionAnswered(subQ, getChoice(choices, resolveSubQuestionKey(subQ, idx))),
  ).length;
  const sourceNumbers = Array.isArray(q.source_topics)
    ? q.source_topics.filter((n): n is number => typeof n === 'number' && Number.isFinite(n) && n >= 1)
    : [];

  const handleRetryCardFailed = (): void => {
    if (!failedOpForToken || failedOpForToken.status !== 'failed') return;
    const opId = failedOpForToken.opId;
    const payload = failedOpForToken.payload;
    const clearsDraft =
      payload?.restore !== true &&
      payload?.hold_auto !== true &&
      payload?.stop_auto !== true &&
      payload?.override_auto !== true;
    void runAction(
      'retry_same_op',
      () => engine.retryFailedOp(opId),
      { clearDraftOnOk: clearsDraft, okToast: '已按原编号重试并收下' },
    );
  };

  const handleSubmitNormal = (): void => {
    if (!canSubmit) return;
    if (failedOpForToken?.status === 'failed' && !formReady) {
      handleRetryCardFailed();
      return;
    }
    void runAction(
      'submit',
      () =>
        engine.submitQuestionAnswer(
          buildQuestionSubmitParams(q, choices, note, { fromProjectInline }),
        ),
      { clearDraftOnOk: true, okToast: '回答已收下，正在交给任务' },
    );
  };

  const handleSubmitSkipAll = (): void => {
    if (!canSkipAllWithNote) return;
    void runAction(
      'skip',
      () =>
        engine.submitQuestionAnswer({
          mode: 'skip',
          topicId: q.topic_id,
          token: q.token,
          note: note.trim(),
          fromProjectInline,
        }),
      { clearDraftOnOk: true, okToast: '补充说明已收下' },
    );
  };

  const autoAtText = formatClockTime(q.auto_advance_at);
  const showAutoBanner =
    q.status === 'open' && Boolean(q.auto_advance_at || q.auto_advance_hint);

  return (
    <article
      data-question-card={q.id}
      data-question-token={q.token}
      data-question-status={q.status}
      className={cn(
        'flex flex-col overflow-hidden rounded-card border bg-surface shadow-card',
        isUncertain ? 'border-warn-line' : 'border-line-strong',
      )}
    >
      {/* 顶栏：角色标签、多题进度与来源话题 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-page/60 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={isUncertain ? 'warn' : 'brand'}>
            {isProjectAsk ? '负责人提问' : '需要你确认'}
          </Badge>
          {subQuestions.length > 1 ? (
            <Badge tone="neutral">
              已处理 {answeredCount}/{subQuestions.length} 题
            </Badge>
          ) : null}
          {isSubmitting ? <Badge tone="brand">正在交给任务</Badge> : null}
          {isUncertain ? <Badge tone="warn">待飞书确认</Badge> : null}
        </div>

        {sourceNumbers.length > 0 ? (
          <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink-3">
            <span>来源话题</span>
            {sourceNumbers.map((num) => {
              const srcId = store.getTopicIdByNumber(num);
              return (
                <TopicChip
                  key={num}
                  number={num}
                  topicId={srcId}
                  compact
                  clickMode="navigate"
                  hubClient={hubClient}
                />
              );
            })}
          </div>
        ) : null}
      </div>

      {/* 503/断网卡内原编号重试提示条（就近可见，点击主按钮或重试按钮均严格复用原 op_id） */}
      {failedOpForToken ? (
        <div
          role="alert"
          data-question-failed-banner={q.token}
          className="flex flex-col gap-2 border-b border-err-line bg-err-tint px-4 py-2.5 text-[12px] text-err-ink sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2">
            <AlertTriangle className="mt-0.5 size-3.5 shrink-0" />
            <span className="min-w-0 break-words leading-relaxed">
              {isRetryingFailed
                ? '正在按原编号重新提交本题…'
                : `上次提交未确认送达：${formatHubErrorMessage(failedOpForToken.error?.message, NETWORK_ERROR_ZH)}`}
            </span>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            <Button
              variant="secondary"
              size="sm"
              disabled={isRetryingFailed || busyAction !== null}
              data-question-retry-same-op={failedOpForToken.opId}
              onClick={handleRetryCardFailed}
            >
              <RotateCcw className={cn('size-3', isRetryingFailed && 'v2-spin')} />
              <span>{isRetryingFailed ? '重试中…' : '按原编号重试'}</span>
            </Button>
            <Button
              variant="quiet"
              size="sm"
              disabled={isRetryingFailed}
              onClick={() => engine.dismissFailedOp(failedOpForToken.opId)}
            >
              <X className="size-3.5" />
              <span className="sr-only">关闭未送达提示</span>
            </Button>
          </div>
        </div>
      ) : null}

      {/* submitting / uncertain 锁定提示条 */}
      {isSubmitting ? (
        <div
          role="status"
          data-question-submitting-banner={q.token}
          className="flex items-center gap-2 border-b border-brand-line bg-brand-tint/70 px-4 py-2.5 text-[13px] text-brand-ink"
        >
          <Loader2 className="v2-spin size-4 shrink-0" />
          <span>答案已收下，正在交给任务，请勿重复提交。</span>
        </div>
      ) : null}

      {isUncertain ? (
        <div
          role="alert"
          data-question-uncertain-banner={q.token}
          className="flex flex-col gap-2.5 border-b border-warn-line bg-warn-tint px-4 py-2.5 text-[13px] text-warn-ink sm:flex-row sm:items-center sm:justify-between"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2">
            <AlertTriangle className="mt-0.5 size-4 shrink-0" />
            <span className="min-w-0 break-words leading-relaxed">
              答案已存但未确认送到，网页端暂不提供直接恢复按钮，请前往飞书卡片点击「检查并继续」。
            </span>
          </div>
          <div className="flex shrink-0 flex-wrap items-center gap-2">
            {effectiveLinks?.feishu ? (
              <a
                href={effectiveLinks.feishu}
                target="_blank"
                rel="noreferrer"
                className="v2-focus inline-flex h-8 items-center gap-1 rounded-ctl border border-warn-line bg-surface px-3 text-[12px] font-medium text-ink no-underline hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
              >
                <span>打开飞书卡片</span>
                <ExternalLink className="size-3.5" />
              </a>
            ) : null}
            {effectiveLinks?.old_page ? (
              <a
                href={effectiveLinks.old_page}
                target="_blank"
                rel="noreferrer"
                className="v2-focus inline-flex h-8 items-center gap-1 rounded-ctl border border-line-strong bg-surface px-3 text-[12px] font-medium text-ink-2 no-underline hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
              >
                <span>旧页面</span>
                <ExternalLink className="size-3.5" />
              </a>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* 夜间/忙碌托管自动推进提示条 + “先等我” */}
      {showAutoBanner ? (
        <div
          data-question-auto-banner={q.token}
          className="flex flex-wrap items-center justify-between gap-2 border-b border-warn-line bg-warn-tint/70 px-4 py-2 text-[12px] text-warn-ink"
        >
          <div className="flex min-w-0 flex-1 items-center gap-2">
            <Clock className="size-3.5 shrink-0" />
            <span className="min-w-0 break-words">
              {q.auto_advance_hint ||
                `${q.auto_advance_label || (q.auto_advance_mode === 'busy' ? '忙碌托管' : '夜间自动推进')}：${autoAtText ? `${autoAtText} 前` : ''}没人回将按推荐项继续`}
            </span>
          </div>
          {q.auto_advance_holdable ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={locked}
              data-question-hold-auto={q.token}
              onClick={() =>
                void runAction(
                  'hold_auto',
                  () =>
                    engine.submitQuestionAnswer({
                      mode: 'hold_auto',
                      topicId: q.topic_id,
                      token: q.token,
                      fromProjectInline,
                    }),
                  { okToast: '已暂停本题自动推进，会等你亲自回答' },
                )
              }
            >
              <Hand className="size-3.5" />
              <span>{busyAction === 'hold_auto' ? '提交中…' : '先等我'}</span>
            </Button>
          ) : null}
        </div>
      ) : null}

      {/* 背景摘要与全部子题 */}
      <div className="flex flex-col gap-3.5 px-4 py-3.5">
        {q.summary ? (
          <div className="rounded-ctl border border-line bg-page px-3 py-2 text-[13px] leading-relaxed text-ink-2">
            <TopicText text={q.summary} hubClient={hubClient} />
          </div>
        ) : null}

        <div className="flex flex-col gap-3">
          {subQuestions.map((subQ, idx) => {
            const qKey = resolveSubQuestionKey(subQ, idx);
            const c = getChoice(choices, qKey);
            return (
              <SubQuestionBlock
                key={`${idx}-${qKey}`}
                subQ={subQ}
                index={idx}
                total={subQuestions.length}
                qKey={qKey}
                choice={c}
                locked={locked}
                ime={ime}
                onPickOption={(label) =>
                  persistDraft(toggleOptionChoice(choices, subQ, qKey, label), note)
                }
                onToggleWriteOwn={() => persistDraft(toggleWriteOwnChoice(choices, qKey), note)}
                onTypeText={(val) => persistDraft(setTypedChoice(choices, subQ, qKey, val), note)}
                onToggleSkip={() => persistDraft(toggleSkipSubQuestion(choices, qKey), note)}
              />
            );
          })}
        </div>

        {/* 整卡补充说明 */}
        <div className="flex flex-col gap-1.5 border-t border-line pt-3">
          <div className="flex items-center justify-between gap-2">
            <label
              htmlFor={`q-note-${q.token}`}
              className="text-[12px] font-medium text-ink-2"
            >
              补充说明（可选，也可跳过题目只发说明）
            </label>
            {noteError || noteCharCount >= 18_000 ? (
              <span
                className={cn(
                  'font-mono text-[11px] tabular-nums',
                  noteError ? 'text-err-ink' : 'text-ink-3',
                )}
              >
                {noteCharCount} / {ANSWER_NOTE_MAX_CHARS} 字
              </span>
            ) : null}
          </div>
          <textarea
            id={`q-note-${q.token}`}
            rows={2}
            disabled={locked}
            aria-invalid={Boolean(noteError)}
            value={note}
            onChange={(e) => persistDraft(choices, e.target.value)}
            onCompositionStart={ime.onCompositionStart}
            onCompositionEnd={ime.onCompositionEnd}
            onKeyDown={(e) => {
              if (ime.isComposing(e)) return;
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && canSubmit) {
                e.preventDefault();
                handleSubmitNormal();
              }
            }}
            data-question-note={q.token}
            placeholder="写下额外前提、限制条件或说明…"
            className={cn(
              'v2-focus w-full resize-y rounded-ctl border bg-field px-3 py-2 text-[13px] text-ink outline-none placeholder:text-placeholder disabled:opacity-60 pointer-coarse:text-[16px]',
              noteError ? 'border-err-line' : 'border-line',
            )}
          />
          {noteError ? (
            <p
              role="alert"
              data-question-note-error={q.token}
              className="m-0 text-[12px] text-err-ink"
            >
              {noteError}
            </p>
          ) : null}
        </div>

        {/* 操作按钮区 */}
        <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="brand"
              size="sm"
              disabled={!canSubmit}
              data-question-submit={q.token}
              onClick={handleSubmitNormal}
            >
              {primaryRetriesFailedOp ? (
                <RotateCcw className="size-3.5" />
              ) : (
                <Send className="size-3.5" />
              )}
              <span>
                {busyAction === 'submit' || busyAction === 'retry_same_op'
                  ? '提交中…'
                  : primaryRetriesFailedOp
                    ? '重试提交回答'
                    : '提交回答'}
              </span>
            </Button>

            {noteCharCount > 0 ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={!canSkipAllWithNote}
                data-question-skip-all={q.token}
                onClick={handleSubmitSkipAll}
              >
                <span>{busyAction === 'skip' ? '发送中…' : '跳过题目，只发补充说明'}</span>
              </Button>
            ) : null}

            {q.delegatable && q.status === 'open' ? (
              <Button
                variant="secondary"
                size="sm"
                disabled={!canDelegate}
                data-question-delegate={q.token}
                onClick={() => {
                  if (!canDelegate) return;
                  void runAction(
                    'delegate',
                    () =>
                      engine.submitQuestionAnswer({
                        mode: 'delegate',
                        topicId: q.topic_id,
                        token: q.token,
                        ...(note.trim() ? { note: note.trim() } : {}),
                        fromProjectInline,
                      }),
                    { clearDraftOnOk: true, okToast: '已交由 Covey 按推荐推进' },
                  );
                }}
              >
                <Sparkles className="size-3.5" />
                <span>{busyAction === 'delegate' ? '提交中…' : '交给你定'}</span>
              </Button>
            ) : null}
          </div>

          {q.aside_offered && q.status === 'open' ? (
            <Button
              variant="quiet"
              size="sm"
              disabled={locked}
              data-question-aside={q.token}
              onClick={() =>
                void runAction(
                  'aside',
                  () =>
                    engine.submitQuestionAnswer({
                      mode: 'aside',
                      topicId: q.topic_id,
                      token: q.token,
                      fromProjectInline,
                    }),
                  { okToast: '已暂不处理这组问题' },
                )
              }
            >
              <PauseCircle className="size-3.5" />
              <span>{busyAction === 'aside' ? '处理中…' : '不处理'}</span>
            </Button>
          ) : null}
        </div>

        {/* 第一步明确边界提示：不支持带附件作答，附旧页面/飞书入口 */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2 text-[11px] text-ink-3">
          <span>需要带图片或文件作答时，请前往旧页面或飞书回答。</span>
          <div className="flex items-center gap-3">
            {effectiveLinks?.old_page ? (
              <a
                href={effectiveLinks.old_page}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-ink-2 no-underline hover:text-brand-ink hover:underline"
              >
                <span>旧页面</span>
                <ExternalLink className="size-3" />
              </a>
            ) : null}
            {effectiveLinks?.feishu ? (
              <a
                href={effectiveLinks.feishu}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-ink-2 no-underline hover:text-brand-ink hover:underline"
              >
                <span>飞书</span>
                <ExternalLink className="size-3" />
              </a>
            ) : null}
          </div>
        </div>
      </div>
    </article>
  );
}
