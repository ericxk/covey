/**
 * 静默共创右侧分屏面板（BranchSplitPane）：
 * - 复用唯一 RightRailHost（slot === 'branch'），由 RightRailFeaturePortal 按 originTopicId 设 key；
 * - 覆盖静默探索对话、提炼并回（局部 guard 防跨话题竞态覆写 + 4000 码点上限）与舍弃（300 码点可选原因）；
 * - 严守已舍弃不可复活写锁、不建侧栏分支树。
 */
import * as React from 'react';
import {
  CheckCircle2,
  GitMerge,
  RefreshCw,
  Send,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';
import { useStore, useTopic } from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import { useImeGuard } from '../runtime/sharedHelpers';
import { useTopicTurns } from '../runtime/storeHooks';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import {
  BRANCH_DISCARD_REASON_MAX,
  BRANCH_MERGE_TEXT_MAX,
  clearBranchDraft,
  createDistillRaceGuard,
  readBranchDraft,
  validateDiscardReason,
  validateMergeText,
} from './branchLogic';

type PanelMode = 'chat' | 'merge' | 'discard';

export function BranchSplitPane({ originTopicId }: { originTopicId: string }): React.ReactElement {
  useWorkspaceScope(`branch:${originTopicId}`);
  const store = useStore();
  const originTopic = useTopic(originTopicId);
  const { engine, hubClient } = useWorkspace();
  const ime = useImeGuard();

  const draft = React.useMemo(() => readBranchDraft(originTopicId), [originTopicId]);
  const existingBranch = engine.getBranchForOrigin(originTopicId);
  React.useEffect(() => {
    if (!engine.getBranchForOrigin(originTopicId)) {
      engine.openOrCreateBranch(originTopicId, draft?.excerpt);
    }
  }, [draft?.excerpt, engine, originTopicId]);

  const branch = existingBranch ?? {
    id: `branch_${originTopicId}_pending`,
    originTopicId,
    originNumber: originTopic?.number ?? null,
    originTitle: originTopic?.title ?? '原话题',
    state: 'exploring' as const,
    quiet: true as const,
    persisted: false,
    excerpt: draft?.excerpt ?? originTopic?.summary ?? '',
    createdAt: 0,
    updatedAt: 0,
    turns: [],
  };

  const cacheEpoch = useWorkspaceScope('cache:epoch');
  const isPersistedBranch = Boolean(branch.persisted);
  // 落盘后的共创话题同步订阅 REST 轮次缓存与 EntityStore turn 实体，避免在线对话流永久空白
  const branchTurnsVer = useWorkspaceScope(
    isPersistedBranch ? `turns:${branch.id}` : 'turns:branch_unpersisted',
  );
  const liveBranchTurns = useTopicTurns(isPersistedBranch ? branch.id : null, isPersistedBranch);

  React.useEffect(() => {
    void cacheEpoch;
    if (!isPersistedBranch || engine.isDemoOrMock()) return undefined;
    const ctrl = new AbortController();
    void engine.loadTopicTurns(branch.id, ctrl.signal);
    return () => ctrl.abort();
  }, [branch.id, cacheEpoch, engine, isPersistedBranch]);

  const displayTurns = React.useMemo(() => {
    void branchTurnsVer;
    void liveBranchTurns;
    if (engine.isDemoOrMock() || !isPersistedBranch) {
      return branch.turns;
    }
    return engine.getTopicTurns(branch.id);
  }, [branch.id, branch.turns, branchTurnsVer, engine, isPersistedBranch, liveBranchTurns]);

  const [panelMode, setPanelMode] = React.useState<PanelMode>('chat');
  const [inputText, setInputText] = React.useState('');
  const [sending, setSending] = React.useState(false);

  // 提炼并回状态
  const [mergeText, setMergeText] = React.useState('');
  const [mergeMode, setMergeMode] = React.useState<'next_turn' | 'immediate'>('next_turn');
  const [distilling, setDistilling] = React.useState(false);
  const [distillNotice, setDistillNotice] = React.useState<string | null>(null);
  const [merging, setMerging] = React.useState(false);
  const raceGuardRef = React.useRef(createDistillRaceGuard());
  const latestDistillSeqRef = React.useRef(0);

  // 舍弃状态
  const [discardReason, setDiscardReason] = React.useState('');
  const [discarding, setDiscarding] = React.useState(false);

  // 防御性重置：即便外部未换 key 切换 originTopicId，也完整清空草稿并换新守卫实例阻断迟到回包
  React.useEffect(() => {
    raceGuardRef.current = createDistillRaceGuard();
    latestDistillSeqRef.current = 0;
    setPanelMode('chat');
    setInputText('');
    setMergeText('');
    setMergeMode('next_turn');
    setDistilling(false);
    setDistillNotice(null);
    setDiscardReason('');
  }, [originTopicId]);

  const isDiscarded = branch.state === 'discarded';
  const isMerged = branch.state === 'merged';
  const isLocked = isDiscarded || isMerged;
  const isUnpersistedOnline = !engine.isDemoOrMock() && !isPersistedBranch;
  const originRunning = originTopic?.tone === 'running';
  const originWaiting = originTopic?.tone === 'waiting';
  const mergeCheck = validateMergeText(mergeText);
  const discardCheck = validateDiscardReason(discardReason);

  const runDistill = React.useCallback(async (): Promise<void> => {
    if (isUnpersistedOnline) {
      setDistillNotice('请先在下方发出一轮讨论，待后端建好共创话题后再提炼并回。');
      return;
    }
    // 捕获局部 guard 实例并记录最新序号：跨话题切换或同话题并发提炼时，旧请求绝不覆写草稿或提前清加载态
    const guard = raceGuardRef.current;
    const seq = guard.begin();
    latestDistillSeqRef.current = seq;
    setDistilling(true);
    setDistillNotice(null);
    try {
      const res = await engine.distillBranch(originTopicId);
      if (raceGuardRef.current !== guard) return;
      const verdict = guard.canApply(seq);
      if (verdict.apply) {
        setMergeText(res.text);
        if (res.fallback) {
          setDistillNotice('辅助模型暂不可用，已用最近一轮要点生成可编辑草稿。');
        }
      } else if (verdict.reason === 'manual_edit') {
        setDistillNotice('检测到你刚才手动改了草稿，已保留你的修改不被提炼结果覆盖。');
      }
    } catch (err) {
      if (raceGuardRef.current !== guard || latestDistillSeqRef.current !== seq) return;
      setDistillNotice(err instanceof Error ? err.message : '提炼失败，你可以直接手动编写结论');
    } finally {
      guard.finish(seq);
      if (raceGuardRef.current === guard && latestDistillSeqRef.current === seq) {
        setDistilling(false);
      }
    }
  }, [engine, isUnpersistedOnline, originTopicId]);

  const handleOpenMerge = (): void => {
    setPanelMode('merge');
    if (isUnpersistedOnline) {
      setDistillNotice('请先在下方发出一轮讨论，待后端建好共创话题后再提炼并回。');
      return;
    }
    if (!mergeText.trim()) {
      void runDistill();
    }
  };

  const handleSendChat = async (e?: React.FormEvent): Promise<void> => {
    e?.preventDefault();
    const clean = inputText.trim();
    if (!clean || sending || isLocked) return;
    setSending(true);
    try {
      await engine.sendBranchMessage(originTopicId, clean);
      setInputText('');
      clearBranchDraft(originTopicId);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleConfirmMerge = async (): Promise<void> => {
    if (!mergeCheck.ok || merging || isLocked) return;
    if (isUnpersistedOnline) {
      toast.error('请先在静默共创里发出一轮讨论，再并回原话题');
      return;
    }
    setMerging(true);
    try {
      await engine.mergeBranch(originTopicId, mergeText, mergeMode);
      clearBranchDraft(originTopicId);
      toast.success(
        mergeMode === 'next_turn'
          ? '已附入原话题下一轮背景，下次发送自动带上'
          : '已将共创结论立即发给原话题继续',
      );
      setPanelMode('chat');
      store.closeRightRail();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '并回失败');
    } finally {
      setMerging(false);
    }
  };

  const handleConfirmDiscard = async (): Promise<void> => {
    if (!discardCheck.ok || discarding || isLocked) return;
    setDiscarding(true);
    try {
      const outcome = await engine.discardBranch(originTopicId, discardReason);
      clearBranchDraft(originTopicId);
      toast.success(
        outcome.localOnly ? '已关闭未发起的静默共创草稿' : '已舍弃本次静默共创并切回原话题',
      );
      store.closeRightRail();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '舍弃失败');
    } finally {
      setDiscarding(false);
    }
  };

  return (
    <div data-branch-split-pane={originTopicId} className="flex min-h-full flex-col gap-3.5">
      {/* 顶部出处与状态条 */}
      <div className="flex flex-col gap-2 rounded-ctl border border-line bg-page p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="brand">静默共创</Badge>
            <Badge
              tone={
                branch.state === 'merged'
                  ? 'ok'
                  : branch.state === 'discarded'
                    ? 'neutral'
                    : 'brand'
              }
            >
              {branch.state === 'merged'
                ? '已并回'
                : branch.state === 'discarded'
                  ? '已舍弃'
                  : '探索中'}
            </Badge>
          </div>
          <span className="text-[11px] text-ink-3">不发飞书通知 · 不建分支树</span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink-2">
          <span>原话题</span>
          {branch.originNumber ? (
            <TopicChip
              number={branch.originNumber}
              topicId={originTopicId}
              title={branch.originTitle}
              clickMode="navigate"
              hubClient={hubClient}
            />
          ) : (
            <span className="font-medium text-ink">{branch.originTitle}</span>
          )}
        </div>

        {branch.excerpt ? (
          <div className="rounded-chip border border-line bg-surface px-2.5 py-2 text-[12px] text-ink-2">
            <span className="font-medium text-ink-3">带入上下文：</span>
            <span>{branch.excerpt}</span>
          </div>
        ) : null}
      </div>

      {/* 操作切换条：共创对话 / 提炼并回 / 舍弃（已并回或已舍弃均锁定只读） */}
      {!isLocked ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant={panelMode === 'merge' ? 'brand' : 'secondary'}
            size="sm"
            data-branch-action="merge"
            onClick={() => (panelMode === 'merge' ? setPanelMode('chat') : handleOpenMerge())}
          >
            <GitMerge className="size-3.5" />
            <span>提炼并回</span>
          </Button>
          <Button
            variant={panelMode === 'discard' ? 'danger' : 'quiet'}
            size="sm"
            data-branch-action="discard"
            onClick={() => setPanelMode((m) => (m === 'discard' ? 'chat' : 'discard'))}
          >
            <Trash2 className="size-3.5" />
            <span>{isUnpersistedOnline ? '关闭草稿' : '舍弃'}</span>
          </Button>
          {panelMode !== 'chat' ? (
            <Button variant="quiet" size="sm" onClick={() => setPanelMode('chat')}>
              返回对话
            </Button>
          ) : null}
        </div>
      ) : isDiscarded ? (
        <div
          data-branch-discarded-lock="true"
          className="rounded-ctl border border-line bg-page p-3 text-[12px] text-ink-3"
        >
          本次静默共创已舍弃，只读留存，不再继续发送或并回。
          {branch.discardReason ? `原因：${branch.discardReason}` : ''}
        </div>
      ) : (
        <div
          data-branch-merged-lock="true"
          className="rounded-ctl border border-ok-line bg-ok-tint p-3 text-[12px] text-ok-ink"
        >
          本次静默共创结论已并回原话题，只读留存，不能重复并回或改为舍弃。
        </div>
      )}

      {/* 模式 A：提炼并回面板（可编辑草稿 + 双模式） */}
      {panelMode === 'merge' && !isLocked ? (
        <div
          data-branch-merge-panel="true"
          className="flex flex-col gap-3 rounded-card border border-brand-line bg-surface p-3.5"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="inline-flex items-center gap-1.5 text-[13px] font-semibold text-ink">
              <Sparkles className="size-4 text-brand-ink" />
              <span>可编辑提炼结论</span>
            </span>
            <Button
              variant="quiet"
              size="sm"
              disabled={distilling}
              onClick={() => void runDistill()}
            >
              <RefreshCw className={cn('size-3.5', distilling && 'v2-spin')} />
              <span>{distilling ? '提炼中…' : '重新提炼'}</span>
            </Button>
          </div>

          {distillNotice ? (
            <p className="m-0 rounded-chip bg-warn-tint px-2.5 py-1.5 text-[12px] text-warn-ink">
              {distillNotice}
            </p>
          ) : null}

          <textarea
            rows={6}
            value={mergeText}
            onChange={(e) => {
              raceGuardRef.current.markManualEdit();
              setMergeText(e.target.value);
            }}
            placeholder="整理带回原话题的关键结论与取舍…"
            aria-invalid={!mergeCheck.ok && mergeText.length > 0}
            className={cn(
              'v2-focus w-full resize-y rounded-ctl border bg-field p-3 text-[13px] leading-relaxed text-ink outline-none placeholder:text-placeholder pointer-coarse:text-[16px]',
              mergeCheck.length > BRANCH_MERGE_TEXT_MAX ? 'border-err text-err-ink' : 'border-line',
            )}
          />

          <div className="flex items-center justify-between text-[11px]">
            <span className={mergeCheck.length > BRANCH_MERGE_TEXT_MAX ? 'text-err-ink' : 'text-ink-3'}>
              {mergeCheck.error ?? '可任意修改后再并回原话题'}
            </span>
            <span
              className={cn(
                'font-mono tabular-nums',
                mergeCheck.length > BRANCH_MERGE_TEXT_MAX ? 'font-semibold text-err-ink' : 'text-ink-3',
              )}
            >
              {mergeCheck.length} / {BRANCH_MERGE_TEXT_MAX}
            </span>
          </div>

          <div className="flex flex-col gap-2">
            <label className="flex cursor-pointer items-start gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]">
              <input
                type="radio"
                name="v2-branch-merge-mode"
                checked={mergeMode === 'next_turn'}
                onChange={() => setMergeMode('next_turn')}
                className="mt-0.5"
              />
              <span>
                <span className="font-semibold text-ink">附入原话题下一轮背景（推荐）</span>
                <span className="mt-0.5 block text-ink-3">
                  不立刻重跑，在原话题输入框上方挂条提示，下次发话时自动带上。
                </span>
              </span>
            </label>

            <label className="flex cursor-pointer items-start gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]">
              <input
                type="radio"
                name="v2-branch-merge-mode"
                checked={mergeMode === 'immediate'}
                onChange={() => setMergeMode('immediate')}
                className="mt-0.5"
              />
              <span>
                <span className="font-semibold text-ink">立即发给原话题继续</span>
                <span className="mt-0.5 block text-ink-3">
                  {originRunning || originWaiting
                    ? '原话题当前忙或等你，发出后会自动排队衔接。'
                    : '原话题当前空闲，确认后立即开始下一轮。'}
                </span>
              </span>
            </label>
          </div>

          <div className="flex justify-end gap-2">
            <Button variant="secondary" size="sm" onClick={() => setPanelMode('chat')}>
              取消
            </Button>
            <Button
              variant="brand"
              size="sm"
              disabled={!mergeCheck.ok || merging}
              data-branch-confirm-merge="true"
              onClick={() => void handleConfirmMerge()}
            >
              <CheckCircle2 className="size-3.5" />
              <span>{merging ? '并回中…' : '确认并回'}</span>
            </Button>
          </div>
        </div>
      ) : null}

      {/* 模式 B：一键舍弃确认面板 */}
      {panelMode === 'discard' && !isLocked ? (
        <div
          data-branch-discard-panel="true"
          className="flex flex-col gap-3 rounded-card border border-err-line bg-surface p-3.5"
        >
          <div className="text-[13px] font-semibold text-err-ink">舍弃本次静默共创</div>
          <p className="m-0 text-[12px] text-ink-2">
            舍弃后会自动停掉本次共创里的任务并关闭右侧分屏，不会改动原话题正文。可选填一句不采纳原因留给原话题参考。
          </p>
          <textarea
            rows={3}
            value={discardReason}
            onChange={(e) => setDiscardReason(e.target.value)}
            placeholder="可选：写明为什么不采纳这条思路（限 300 字）…"
            className={cn(
              'v2-focus w-full resize-y rounded-ctl border bg-field p-2.5 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:text-[16px]',
              !discardCheck.ok ? 'border-err' : 'border-line',
            )}
          />
          <div className="flex items-center justify-between text-[11px]">
            <span className={!discardCheck.ok ? 'text-err-ink' : 'text-ink-3'}>
              {discardCheck.error ?? '留空可直接舍弃'}
            </span>
            <span className="font-mono text-ink-3 tabular-nums">
              {discardCheck.length} / {BRANCH_DISCARD_REASON_MAX}
            </span>
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" size="sm" onClick={() => setPanelMode('chat')}>
              取消
            </Button>
            <Button
              variant="danger"
              size="sm"
              disabled={!discardCheck.ok || discarding}
              data-branch-confirm-discard="true"
              onClick={() => void handleConfirmDiscard()}
            >
              确认舍弃
            </Button>
          </div>
        </div>
      ) : null}

      {/* 模式 C：静默共创对话流 */}
      {panelMode === 'chat' ? (
        <>
          <div className="flex flex-1 flex-col gap-2.5">
            {displayTurns.length === 0 ? (
              <div className="rounded-ctl border border-dashed border-line-strong bg-page p-4 text-[13px] text-ink-2">
                在这里可以和 Covey 放开试错、推演备选方案。所有讨论都静默保留在此，不影响原话题和飞书消息；满意后再点上方「提炼并回」。
              </div>
            ) : (
              displayTurns.map((turn) => (
                <div
                  key={turn.id}
                  className={cn(
                    'rounded-ctl border p-3 text-[13px] leading-relaxed',
                    turn.role === 'owner'
                      ? 'border-owner-line bg-owner-bg text-ink'
                      : 'border-line bg-page text-ink',
                  )}
                >
                  <div className="mb-1 text-[11px] font-medium text-ink-3">
                    {turn.role === 'owner' ? '你' : 'Covey · 共创'}
                  </div>
                  <div className="break-words">
                    <TopicText text={turn.text} hubClient={hubClient} />
                  </div>
                </div>
              ))
            )}
          </div>

          {!isLocked ? (
            <form
              onSubmit={(e) => void handleSendChat(e)}
              className="flex gap-2 border-t border-line pt-3"
            >
              <input
                type="text"
                value={inputText}
                onChange={(e) => setInputText(e.target.value)}
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  if (ime.guardFormEnter(e)) return;
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void handleSendChat();
                  }
                }}
                placeholder="在静默共创里继续讨论…"
                className="v2-focus h-(--v2-ctl-md) min-w-0 flex-1 rounded-ctl border border-line bg-field px-3 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
              />
              <Button type="submit" variant="brand" size="sm" disabled={sending || !inputText.trim()}>
                <Send className="size-3.5" />
                <span>发送</span>
              </Button>
            </form>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
