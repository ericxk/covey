/**
 * 5 级溯源问题卡（QuestionCard）：
 * - 按需拉取真实问题卡详情（绝不伪造选项，无选项时支持直接填说明提交）；
 * - 提交严格走后端 { token, answers / note } 契约，不伪造后端不存在的 undo 按钮；
 * - compact 透传给 TopicChip 防止手机端来源行折 3 行，决策包在并排分屏下不挤双列。
 */
import * as React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Columns2,
  Send,
} from 'lucide-react';
import { toast } from 'sonner';
import { useQuestion, useStore } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import { useImeGuard } from '../runtime/sharedHelpers';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';

export interface QuestionCardProps {
  questionId: string;
  compact?: boolean;
}

function useIsMobileViewport(): boolean {
  const read = (): boolean =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(max-width: 767px)').matches
      : false;
  const [mobile, setMobile] = React.useState(read);
  React.useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(max-width: 767px)');
    const onChange = (): void => setMobile(mq.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);
  return mobile;
}

export function QuestionCard({
  questionId,
  compact,
}: QuestionCardProps): React.ReactElement | null {
  const isMobile = useIsMobileViewport();
  const isCompact = compact ?? isMobile;
  const cacheEpoch = useWorkspaceScope('cache:epoch');
  useWorkspaceScope(`question:${questionId}`);
  const store = useStore();
  const qEntity = useQuestion(questionId);
  const { engine, hubClient } = useWorkspace();
  const ime = useImeGuard();

  React.useEffect(() => {
    void cacheEpoch;
    const ctrl = new AbortController();
    void engine.loadQuestionDetail(questionId, ctrl.signal);
    return () => ctrl.abort();
  }, [cacheEpoch, engine, questionId]);

  const detail = engine.getQuestionDetail(questionId);

  const [selectedId, setSelectedId] = React.useState<string>('');
  const [note, setNote] = React.useState('');
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (!detail || detail.options.length === 0) return;
    const rec = detail.options.find((o) => o.recommended) ?? detail.options[0];
    setSelectedId((prev) => {
      if (prev && detail.options.some((o) => o.id === prev)) return prev;
      return rec?.id || '';
    });
  }, [detail]);

  if (!detail) return null;

  const isAnswered = Boolean(detail.answeredOptionId) || qEntity?.status === 'answered';
  const hasOptions = detail.options.length > 0;
  const canSubmit = hasOptions ? Boolean(selectedId) : Boolean(note.trim());
  const primarySource = detail.sources[0];
  const primaryTopicId = primarySource?.topicId ?? detail.topicId;
  const primaryNumber = primarySource?.number ?? detail.inlineContext?.topicNumber;

  const handleOpenSplit = (): void => {
    if (!primaryTopicId) return;
    store.openRightRail('topic_ctx', primaryTopicId, {
      title: primaryNumber ? `T${primaryNumber} 原文对照` : '问题来源上下文',
      splitMode: true,
      meta: { topicNumber: primaryNumber },
    });
  };

  const handleSubmit = async (): Promise<void> => {
    if (!canSubmit || busy) return;
    setBusy(true);
    try {
      // 无选项自由文本问题卡直接把输入作为回答正文提交进 payload.answers，不降级成纯 note
      await engine.answerQuestion(
        questionId,
        hasOptions ? selectedId : note.trim(),
        hasOptions ? note : undefined,
      );
      toast.success('已提交拍板决定');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '提交回答失败');
    } finally {
      setBusy(false);
    }
  };

  const askerLabel =
    detail.askerRole === 'lead'
      ? '负责人提请拍板'
      : detail.askerRole === 'butler'
        ? '管家提请拍板'
        : '话题提请拍板';

  return (
    <article
      data-question-card={questionId}
      className={cn(
        'flex flex-col overflow-hidden rounded-card border bg-surface shadow-card',
        detail.highRisk && !isAnswered ? 'border-err-line' : 'border-line',
      )}
    >
      {/* 段 1：顶部角色与风险标识 + 桌面一键并排对照原文 */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-page/60 px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone="brand">{askerLabel}</Badge>
          {detail.highRisk ? (
            <span className="inline-flex h-5 items-center gap-1 rounded-full border border-err-line bg-surface px-2 text-[11px] font-semibold text-err-ink">
              <AlertTriangle className="size-3" />
              <span>需本人确认</span>
            </span>
          ) : null}
        </div>
        {primaryTopicId ? (
          <Button variant="quiet" size="sm" onClick={handleOpenSplit}>
            <Columns2 className="size-3.5" />
            <span className="hidden lg:inline">并排对照原文</span>
            <span className="lg:hidden">看原文</span>
          </Button>
        ) : null}
      </div>

      {/* 段 2：5 级出处动作带 + 整卡背景 */}
      <div className="flex flex-col gap-2.5 border-b border-line px-4 py-3">
        {detail.sources.length > 0 ? (
          <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink-3">
            <span className="shrink-0 font-medium">{detail.sourceLabel}</span>
            {detail.sources.map((src) => (
              <TopicChip
                key={`${src.number}-${src.level}`}
                number={src.number}
                topicId={src.topicId}
                title={isCompact ? undefined : src.title}
                compact={isCompact}
                inferred={src.inferred}
                badge={
                  src.inferred
                    ? '推断'
                    : src.custody === 'lead'
                      ? '托管'
                      : src.custody === 'owner'
                        ? '我在手'
                        : undefined
                }
                hubClient={hubClient}
              />
            ))}
            {detail.sourcesOmitted > 0 ? (
              <span className="rounded-chip bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-3">
                +{detail.sourcesOmitted} 个来源
              </span>
            ) : null}
          </div>
        ) : null}

        {detail.summary ? (
          <p className="m-0 text-[13px] leading-relaxed text-ink-2">
            <TopicText text={detail.summary} hubClient={hubClient} />
          </p>
        ) : null}

        {detail.inlineContext ? (
          <div className="rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-2">
            <div className="v2-meta-row">
              <span className="font-medium text-ink">
                来自 T{detail.inlineContext.topicNumber}（
                {detail.inlineContext.custody === 'lead' ? '后台托管' : '我在手'}）
              </span>
              {detail.inlineContext.escalationWhy ? (
                <span className="text-ink-3">{detail.inlineContext.escalationWhy}</span>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>

      {/* 段 3：题干、决策包与选项 */}
      <div className="flex flex-col gap-3 px-4 py-3.5">
        <h3 className="m-0 break-words text-[15px] font-semibold leading-snug text-ink">
          {detail.title}
        </h3>

        {detail.decisionPack && !isCompact ? (
          <dl className="m-0 grid grid-cols-1 gap-2 rounded-ctl border border-line bg-page p-3 text-[12px] xl:grid-cols-2">
            {detail.decisionPack.background ? (
              <div>
                <dt className="font-semibold text-ink-3">前文背景</dt>
                <dd className="mt-0.5 ml-0 text-ink-2">
                  <TopicText text={detail.decisionPack.background} hubClient={hubClient} />
                </dd>
              </div>
            ) : null}
            {detail.decisionPack.evidence ? (
              <div>
                <dt className="font-semibold text-ink-3">实测依据</dt>
                <dd className="mt-0.5 ml-0 text-ink-2">
                  <TopicText text={detail.decisionPack.evidence} hubClient={hubClient} />
                </dd>
              </div>
            ) : null}
            {detail.decisionPack.cost ? (
              <div className="xl:col-span-2">
                <dt className="font-semibold text-ink-3">不选推荐的代价</dt>
                <dd className="mt-0.5 ml-0 text-ink-2">
                  <TopicText text={detail.decisionPack.cost} hubClient={hubClient} />
                </dd>
              </div>
            ) : null}
          </dl>
        ) : null}

        {isAnswered ? (
          <div className="flex flex-wrap items-center gap-2 rounded-ctl border border-ok-line bg-ok-tint px-3.5 py-2.5 text-[13px] text-ok-ink">
            <CheckCircle2 className="size-4 shrink-0" />
            <span>
              已拍板：
              {detail.options.find((o) => o.id === detail.answeredOptionId)?.label ?? '已提交决定'}
              {detail.answeredNote ? `（备注：${detail.answeredNote}）` : ''}
            </span>
          </div>
        ) : (
          <>
            {hasOptions ? (
              <div className="flex flex-col gap-2">
                {detail.options.map((opt) => {
                  const active = selectedId === opt.id;
                  return (
                    <label
                      key={opt.id}
                      className={cn(
                        'flex cursor-pointer items-start gap-2.5 rounded-ctl border px-3 py-2.5 transition-colors duration-(--v2-dur-color) pointer-coarse:min-h-(--v2-hit)',
                        active
                          ? 'border-brand-line bg-brand-tint/60'
                          : 'border-line bg-surface hover:border-line-strong hover:bg-hover/60',
                      )}
                    >
                      <input
                        type="radio"
                        name={`q-${questionId}`}
                        checked={active}
                        onChange={() => setSelectedId(opt.id)}
                        className="mt-1 shrink-0"
                      />
                      <span className="min-w-0 flex-1">
                        <span className="flex flex-wrap items-center gap-1.5 text-[13px] font-medium text-ink">
                          <span>{opt.label}</span>
                          {opt.recommended ? <Badge tone="brand">推荐</Badge> : null}
                        </span>
                        {opt.description ? (
                          <span className="mt-0.5 block text-[12px] text-ink-2">
                            {opt.description}
                          </span>
                        ) : null}
                        {opt.costIfNot ? (
                          <span className="mt-0.5 block text-[11px] text-ink-3">
                            不选它的代价：{opt.costIfNot}
                          </span>
                        ) : null}
                      </span>
                    </label>
                  );
                })}
              </div>
            ) : null}

            <div className="flex flex-wrap items-center gap-2 pt-1">
              <input
                type="text"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  if (ime.isComposing(e)) return;
                  if (e.key === 'Enter' && !e.shiftKey && canSubmit) {
                    e.preventDefault();
                    void handleSubmit();
                  }
                }}
                placeholder={hasOptions ? '补充一句备注（可选）…' : '输入你的决定或回复说明…'}
                className="v2-focus h-(--v2-ctl-md) min-w-[160px] flex-1 rounded-ctl border border-line bg-field px-3 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
              />
              <Button
                variant="brand"
                size="sm"
                disabled={busy || !canSubmit}
                data-question-submit={questionId}
                onClick={() => void handleSubmit()}
              >
                <Send className="size-3.5" />
                <span>确认拍板</span>
              </Button>
            </div>
          </>
        )}
      </div>
    </article>
  );
}
