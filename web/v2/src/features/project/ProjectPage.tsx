/**
 * 专项与手动分组主视图（ProjectPage，/projects/:id）：
 * - tab 与托管筛选双向同步至 URL（useSearchParams）；
 * - 交付卡去 overflow-hidden（改 overflow-x-clip）保证 .v2-sticky-source-bar 真正粘顶；
 * - 手动分组「解散分组」强制经过二次确认弹窗 + busy 锁，并支持页内改名与真实 recover 重试。
 */
import * as React from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowDownRight,
  Check,
  ChevronRight,
  Columns2,
  ExternalLink,
  PanelRight,
  Pencil,
  Send,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK } from '@v2/shared';
import {
  usePendingQuestionIds,
  useProject,
  useProjectTopicIds,
  useStore,
} from '@v2/store';
import { Badge, Button, cn, Input, Segmented } from '@v2/ui';
import { TopicChip, TopicText } from '@v2/features/links';
import { buildTopicPath } from '../../routeTable';
import {
  DissolveGroupDialog,
  GroupIcon,
  UpgradeGroupDialog,
} from '../cockpit/GroupDialogs';
import { formatRelativeTime } from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import {
  getTopicStatusDotClass,
  useImeGuard,
} from '../runtime/sharedHelpers';
import {
  FailedOpsRetryBar,
  FailoverBar,
  ModelConfigBar,
  NewTopicButton,
  SessionChip,
} from '../runtime/SharedBars';
import { useEntitiesByIds, useTopicTurns } from '../runtime/storeHooks';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import {
  GroupChildTopicRow,
  ManagedChildTopicRow,
  ProjectQuestionItem,
  ProjectTopicRailBar,
} from './ProjectSubcomponents';

type ProjectTab = 'chat' | 'topics' | 'brief';
type CustodyFilter = 'all' | 'lead' | 'owner';

function parseTabParam(raw: string | null): ProjectTab {
  if (raw === 'topics' || raw === 'brief') return raw;
  return 'chat';
}

function parseCustodyParam(raw: string | null): CustodyFilter {
  if (raw === 'lead' || raw === 'owner') return raw;
  return 'all';
}

export function ProjectPage(): React.ReactElement {
  const { id: projectId = '' } = useParams<{ id: string }>();
  const scopeKey = `project:${projectId}`;
  useWorkspaceScope(scopeKey);
  useWorkspaceScope(`turns:${scopeKey}`);

  const store = useStore();
  const navigate = useNavigate();
  const project = useProject(projectId);
  const childTopicIds = useProjectTopicIds(projectId);
  const childTopics = useEntitiesByIds('topic', childTopicIds);
  const pendingQuestionIds = usePendingQuestionIds();
  const { engine, hubClient } = useWorkspace();
  const ime = useImeGuard();
  const renameIme = useImeGuard();

  const [searchParams, setSearchParams] = useSearchParams();
  const tab = parseTabParam(searchParams.get('tab'));
  const custodyFilter = parseCustodyParam(searchParams.get('custody'));

  const [clusterOpen, setClusterOpen] = React.useState(false);
  const [upgradeOpen, setUpgradeOpen] = React.useState(false);
  const [dissolveOpen, setDissolveOpen] = React.useState(false);
  const [dissolving, setDissolving] = React.useState(false);
  const [downgrading, setDowngrading] = React.useState(false);
  const [messageText, setMessageText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const [retryingJobId, setRetryingJobId] = React.useState<string | null>(null);

  const [renaming, setRenaming] = React.useState(false);
  const [renameDraft, setRenameDraft] = React.useState('');
  const [renameBusy, setRenameBusy] = React.useState(false);

  const cacheEpoch = useWorkspaceScope('cache:epoch');
  const leadTopicId = engine.getProjectLeadTopicId(projectId);
  const turnsScopeId = leadTopicId ?? (engine.isDemoOrMock() ? scopeKey : null);
  useWorkspaceScope(turnsScopeId ? `turns:${turnsScopeId}` : 'turns:project_pending');
  const liveLeadTurns = useTopicTurns(leadTopicId, Boolean(leadTopicId));
  void liveLeadTurns;

  const [railHeight, setRailHeight] = React.useState<number | null>(null);

  React.useEffect(() => {
    void cacheEpoch;
    if (!projectId) return undefined;
    const ctrl = new AbortController();
    void engine.loadProjectDetail(projectId, ctrl.signal);
    return () => ctrl.abort();
  }, [cacheEpoch, engine, projectId]);

  React.useEffect(() => {
    void cacheEpoch;
    if (!turnsScopeId) return undefined;
    const ctrl = new AbortController();
    void engine.loadTopicTurns(turnsScopeId, ctrl.signal);
    return () => ctrl.abort();
  }, [cacheEpoch, engine, turnsScopeId]);

  const openTopicRail = React.useCallback(
    (topicId: string, num: number, title: string, splitMode: boolean): void => {
      const currentRail = store.getRightRail();
      const keepSplit = splitMode || (currentRail.slot === 'topic_ctx' && currentRail.splitMode);
      store.openRightRail('topic_ctx', topicId, {
        title: `T${num} · ${title}`,
        splitMode: keepSplit,
        meta: { topicNumber: num },
      });
    },
    [store],
  );

  const openTopicPage = React.useCallback(
    (topicId: string, num: number | null, title: string): void => {
      const path = buildTopicPath(topicId);
      store.openWorkTab({
        id: `topic:${topicId}`,
        path,
        title: title || (num ? `T${num}` : '话题'),
        kind: 'topic',
        preview: false,
        topicNumber: num,
      });
      navigate(path);
    },
    [navigate, store],
  );

  const handleStopLeadTurn = React.useCallback(
    async (jobId: string, jobKey: string): Promise<void> => {
      try {
        await engine.stopRunByJobId(scopeKey, jobId, jobKey);
        toast.success('已发出停止指令');
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '停止失败');
      }
    },
    [engine, scopeKey],
  );

  const handleOpenLeadRuntime = React.useCallback((): void => {
    store.openRightRail('runtime', scopeKey, { title: '运行监视', meta: { scopeKey } });
  }, [scopeKey, store]);

  const updateUrlParams = (patch: { tab?: ProjectTab; custody?: CustodyFilter }): void => {
    const next = new URLSearchParams(searchParams);
    if (patch.tab !== undefined) {
      if (patch.tab === 'chat') next.delete('tab');
      else next.set('tab', patch.tab);
    }
    if (patch.custody !== undefined) {
      if (patch.custody === 'all') next.delete('custody');
      else next.set('custody', patch.custody);
    }
    setSearchParams(next, { replace: true });
  };

  if (!project) {
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">找不到该专项或分组</h1>
        <p className="m-0 text-[13px] text-ink-2">
          标识「{projectId}」可能已被解散，或当前工作台暂时查不到它的记录。
        </p>
        <div>
          <Button variant="secondary" size="sm" onClick={() => navigate('/')}>
            回到驾驶舱
          </Button>
        </div>
      </div>
    );
  }

  const isGroup = project.mode === 'group';
  const detail = engine.getProjectDetail(projectId);
  const look = STATE_LOOK[project.tone] ?? STATE_LOOK.idle;
  const leadTurns = turnsScopeId ? engine.getTopicTurns(turnsScopeId) : [];

  const filteredChildren = childTopics.filter((t) => {
    if (custodyFilter === 'lead') return t.custody === 'lead';
    if (custodyFilter === 'owner') return t.custody === 'owner';
    return true;
  });

  const handleDowngrade = async (): Promise<void> => {
    if (downgrading) return;
    setDowngrading(true);
    try {
      await engine.downgradeProjectToGroup(project.id);
      toast.success('已降为手动分组，原托管话题已转为我在手，随时可再次开启负责人');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '降为分组失败');
    } finally {
      setDowngrading(false);
    }
  };

  const handleConfirmDissolve = async (): Promise<void> => {
    if (dissolving) return;
    setDissolving(true);
    try {
      await engine.dissolveGroup(project.id);
      setDissolveOpen(false);
      toast.success('已解散分组，原组内话题全部保留为独立话题');
      navigate('/');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '解散分组失败');
    } finally {
      setDissolving(false);
    }
  };

  const handleSaveRename = async (): Promise<void> => {
    const clean = renameDraft.trim();
    if (!clean || renameBusy) return;
    setRenameBusy(true);
    try {
      await engine.renameProject(project.id, clean);
      setRenaming(false);
      toast.success('已更新名称');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '改名失败');
    } finally {
      setRenameBusy(false);
    }
  };

  const handleSendToLead = async (e?: React.FormEvent): Promise<void> => {
    e?.preventDefault();
    const clean = messageText.trim();
    if (!clean || sending) return;
    setSending(true);
    try {
      await engine.sendMessage(scopeKey, clean);
      setMessageText('');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '发送失败');
    } finally {
      setSending(false);
    }
  };

  const handleRetryWakeTurn = async (jobId: string): Promise<void> => {
    if (!jobId || retryingJobId) return;
    setRetryingJobId(jobId);
    try {
      await engine.recoverTurn(scopeKey, jobId, 'retry');
      toast.success('已重新发起自动调度重试');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '重试失败');
    } finally {
      setRetryingJobId(null);
    }
  };

  const initial = (project.title.trim()[0] ?? '专').toUpperCase();

  return (
    <div data-project-page={project.id} className="flex flex-col gap-4 pb-8">
      {/* 统一页头：手机上下两行保证标题通栏不被挤压，桌面单行两端对齐 */}
      <header className="flex flex-col gap-3 rounded-card border border-line bg-surface p-4 shadow-hairline">
        <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div className="flex min-w-0 flex-1 items-start gap-2.5 md:items-center">
            <span
              className={cn(
                'inline-flex size-8 shrink-0 items-center justify-center text-[13px] font-semibold text-brand-fg',
                isGroup ? 'rounded-[8px]' : 'rounded-full',
              )}
              style={{ backgroundColor: detail?.avatarColor ?? '#0F766E' }}
            >
              {isGroup ? (
                <GroupIcon iconKey={detail?.avatarIcon ?? 'folder'} className="size-4" />
              ) : (
                initial
              )}
            </span>
            <div className="min-w-0 flex-1">
              {renaming ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <Input
                    value={renameDraft}
                    onChange={(e) => setRenameDraft(e.target.value)}
                    onCompositionStart={renameIme.onCompositionStart}
                    onCompositionEnd={renameIme.onCompositionEnd}
                    onKeyDown={(e) => {
                      if (renameIme.isComposing(e)) return;
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        void handleSaveRename();
                      } else if (e.key === 'Escape') {
                        setRenaming(false);
                      }
                    }}
                    aria-label="修改名称"
                    className="max-w-[280px]"
                  />
                  <Button
                    variant="brand"
                    size="sm"
                    disabled={renameBusy || !renameDraft.trim()}
                    onClick={() => void handleSaveRename()}
                  >
                    <Check className="size-3.5" />
                    <span>保存</span>
                  </Button>
                  <Button variant="quiet" size="sm" onClick={() => setRenaming(false)}>
                    <X className="size-3.5" />
                  </Button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="m-0 break-words text-[18px] font-semibold leading-snug text-ink md:truncate">
                    {project.title}
                  </h1>
                  <Badge tone={isGroup ? 'neutral' : look.tone}>
                    {isGroup ? '手动分组' : look.word}
                  </Badge>
                  <Button
                    variant="quiet"
                    size="sm"
                    aria-label="改名"
                    title="修改名称"
                    onClick={() => {
                      setRenameDraft(project.title);
                      setRenaming(true);
                    }}
                  >
                    <Pencil className="size-3.5" />
                  </Button>
                </div>
              )}
              {detail?.goal ? (
                <p className="mt-0.5 mb-0 text-[12px] leading-relaxed text-ink-3 md:truncate">
                  {detail.goal}
                </p>
              ) : null}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <NewTopicButton projectId={project.id} />
            {!isGroup ? <SessionChip scopeKey={scopeKey} targetId={scopeKey} /> : null}
            {isGroup ? (
              <>
                <Button variant="secondary" size="sm" onClick={() => setUpgradeOpen(true)}>
                  <Sparkles className="size-3.5" />
                  <span>开启负责人</span>
                </Button>
                <Button
                  variant="quiet"
                  size="sm"
                  data-dissolve-group-btn="true"
                  disabled={dissolving}
                  onClick={() => setDissolveOpen(true)}
                >
                  <Trash2 className="size-3.5" />
                  <span>解散分组</span>
                </Button>
              </>
            ) : (
              <Button
                variant="quiet"
                size="sm"
                disabled={downgrading}
                onClick={() => void handleDowngrade()}
              >
                <ArrowDownRight className="size-3.5" />
                <span>降为分组</span>
              </Button>
            )}
          </div>
        </div>

        {!isGroup ? (
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-3">
            <Segmented<ProjectTab>
              label="专项视图切换"
              size="sm"
              value={tab}
              onValueChange={(next) => updateUrlParams({ tab: next })}
              items={[
                { value: 'chat', label: '对话与调度' },
                { value: 'topics', label: `专项的话题（${childTopics.length}）` },
                { value: 'brief', label: '简报与记录' },
              ]}
            />
            {detail ? (
              <span className="text-[12px] text-ink-3 tabular-nums">
                目标完成 {detail.doneGoals}/{detail.totalGoals}
              </span>
            ) : null}
          </div>
        ) : null}
      </header>

      <FailedOpsRetryBar />

      {/* 固顶本轮涉及话题速查带（仅专项模式展示，独立窄订阅右栏并经 ResizeObserver 同步精确高度） */}
      {!isGroup && detail ? (
        <ProjectTopicRailBar
          pills={detail.railTopicNumbers}
          onOpenTopicRail={openTopicRail}
          onHeightChange={setRailHeight}
        />
      ) : null}

      {/* 手动分组主体 */}
      {isGroup ? (
        <section className="flex flex-col gap-3">
          <div className="rounded-ctl border border-line bg-page px-4 py-3 text-[13px] text-ink-2">
            手动分组只用于把相关话题归到一起：没有负责人、不耗额外模型，组内话题不会因 3 天不活跃自动沉降。需要协同推进时点上方「开启负责人」即可转为专项。
          </div>
          {childTopicIds.length === 0 ? (
            <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
              这个分组里还没有话题，点右上角「+ 新话题」可直接建进本组。
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {childTopicIds.map((tid) => (
                <GroupChildTopicRow key={tid} topicId={tid} onOpenPage={openTopicPage} />
              ))}
            </div>
          )}
        </section>
      ) : null}

      {/* 专项视图 1：对话与调度 */}
      {!isGroup && tab === 'chat' ? (
        <div
          className={cn(
            'flex flex-col gap-4',
            detail && detail.railTopicNumbers.length > 0 && 'v2-project-has-rail',
          )}
          style={
            detail && detail.railTopicNumbers.length > 0 && railHeight !== null
              ? ({ '--v2-project-rail-offset': `${railHeight}px` } as React.CSSProperties)
              : undefined
          }
        >
          <FailoverBar scopeKey={scopeKey} />

          {/* 内联 5 级溯源问题卡（逐项窄订阅） */}
          {pendingQuestionIds.map((qid) => (
            <ProjectQuestionItem key={qid} questionId={qid} projectId={project.id} />
          ))}

          {/* 交付卡：去 overflow-hidden（改 overflow-x-clip）恢复 .v2-sticky-source-bar 粘顶 */}
          {detail?.deliverables.map((dlv) => (
            <article
              key={dlv.id}
              data-deliverable-card={dlv.topicNumber}
              className="overflow-x-clip rounded-card border border-line bg-surface shadow-card"
            >
              <div className="v2-sticky-source-bar flex flex-col gap-2.5 px-4 py-2.5 md:flex-row md:items-center md:justify-between">
                <div className="flex min-w-0 flex-1 items-center gap-2.5">
                  <span className="inline-flex h-7 shrink-0 items-center rounded-chip border border-brand-line bg-brand-tint px-2 font-mono text-[12px] font-semibold text-brand-ink tabular-nums">
                    T{dlv.topicNumber}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[14px] font-semibold text-ink">
                      {dlv.topicTitle}
                    </div>
                    <div className="v2-meta-row text-[11px] text-ink-3">
                      <span>{dlv.statusTag}</span>
                      <span>{dlv.custody === 'lead' ? '后台托管' : '我在手'}</span>
                      <span>{formatRelativeTime(dlv.updatedAt)}</span>
                    </div>
                  </div>
                </div>

                {/* 桌面 32px 主钮 + 图标钮；手机两排主钮通栏 >=44px */}
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    data-open-source-topic={dlv.topicNumber}
                    onClick={() =>
                      openTopicRail(dlv.topicId, dlv.topicNumber, dlv.topicTitle, false)
                    }
                    className="v2-focus inline-flex h-8 flex-1 cursor-pointer items-center justify-center gap-1.5 rounded-ctl border border-brand-line bg-brand-tint px-3 text-[13px] font-medium text-brand-ink transition-colors hover:bg-brand hover:text-brand-fg md:flex-none pointer-coarse:min-h-(--v2-hit)"
                  >
                    <PanelRight className="size-3.5 shrink-0" />
                    <span>看 T{dlv.topicNumber} 原文</span>
                  </button>
                  <button
                    type="button"
                    aria-label={`并排对照 T${dlv.topicNumber}`}
                    title="宽屏并排对照"
                    onClick={() =>
                      openTopicRail(dlv.topicId, dlv.topicNumber, dlv.topicTitle, true)
                    }
                    className="v2-focus inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-ctl border border-line bg-surface text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:size-11"
                  >
                    <Columns2 className="size-4" />
                  </button>
                  <button
                    type="button"
                    aria-label={`打开 T${dlv.topicNumber} 整页`}
                    title="打开话题整页"
                    onClick={() => openTopicPage(dlv.topicId, dlv.topicNumber, dlv.topicTitle)}
                    className="v2-focus inline-flex size-8 shrink-0 cursor-pointer items-center justify-center rounded-ctl border border-line bg-surface text-ink-2 hover:bg-hover hover:text-ink pointer-coarse:size-11"
                  >
                    <ExternalLink className="size-4" />
                  </button>
                </div>
              </div>

              <div className="px-4 py-3.5 text-[14px] leading-relaxed text-ink">
                <TopicText text={dlv.body} hubClient={hubClient} />
              </div>
            </article>
          ))}

          {/* 调度动态簇：外露 T 号芯片，不展开即可一键直达原话题 */}
          {detail && detail.dispatchCluster.length > 0 ? (
            <div className="rounded-ctl border border-line bg-surface">
              <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
                <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-ink-2">
                  <span className="font-semibold text-ink-3">最近调度动态</span>
                  {detail.dispatchCluster.map((item) => (
                    <TopicChip
                      key={item.id}
                      number={item.topicNumber}
                      topicId={item.topicId}
                      hubClient={hubClient}
                    />
                  ))}
                </div>
                <button
                  type="button"
                  aria-expanded={clusterOpen}
                  onClick={() => setClusterOpen((v) => !v)}
                  className="v2-focus inline-flex min-h-7 cursor-pointer items-center gap-1 rounded-chip border-0 bg-transparent px-2 text-[12px] text-ink-3 hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
                >
                  <ChevronRight
                    className={cn(
                      'size-3.5 transition-transform duration-(--v2-dur-color)',
                      clusterOpen && 'rotate-90',
                    )}
                  />
                  <span>{clusterOpen ? '收起明细' : `展开 ${detail.dispatchCluster.length} 条`}</span>
                </button>
              </div>
              {clusterOpen ? (
                <div className="flex flex-col gap-2 border-t border-line px-3.5 py-3 text-[12px]">
                  {detail.dispatchCluster.map((item) => (
                    <div key={item.id} className="flex items-center justify-between gap-2">
                      <div className="flex min-w-0 flex-1 items-center gap-2">
                        <TopicChip
                          number={item.topicNumber}
                          topicId={item.topicId}
                          hubClient={hubClient}
                        />
                        <span className="min-w-0 flex-1 truncate text-ink-2">{item.summary}</span>
                      </div>
                      {item.timeLabel ? (
                        <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
                          {item.timeLabel}
                        </span>
                      ) : null}
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}

          {/* 负责人对话与自动调度轮（异常外显、运行中可停止/看监视并接入真实 recover 重试） */}
          <div className="flex flex-col gap-3">
            {leadTurns.map((turn) =>
              turn.isWakeTurn ? (
                <ProcessCard
                  key={turn.id}
                  turn={turn}
                  retrying={retryingJobId === turn.jobId}
                  onStop={(jid, jkey) => void handleStopLeadTurn(jid, jkey)}
                  onOpenRuntime={handleOpenLeadRuntime}
                  onRetry={(t) => void handleRetryWakeTurn(t.jobId)}
                />
              ) : (
                <div
                  key={turn.id}
                  className={cn(
                    'flex flex-col gap-2 rounded-card border p-4',
                    turn.role === 'owner'
                      ? 'border-owner-line bg-owner-bg'
                      : 'border-line bg-surface',
                  )}
                >
                  <div className="text-[12px] font-medium text-ink-3">
                    {turn.role === 'owner' ? '你' : '专项负责人'}
                  </div>
                  <div className="text-[14px] leading-relaxed text-ink">
                    <TopicText text={turn.text} hubClient={hubClient} />
                  </div>
                  <ProcessCard
                    turn={turn}
                    retrying={retryingJobId === turn.jobId}
                    onStop={(jid, jkey) => void handleStopLeadTurn(jid, jkey)}
                    onOpenRuntime={handleOpenLeadRuntime}
                    onRetry={(t) => void handleRetryWakeTurn(t.jobId)}
                  />
                </div>
              ),
            )}
          </div>

          {/* 负责人对话输入框 + 统一底部配置栏 */}
          <form
            onSubmit={(e) => void handleSendToLead(e)}
            className="flex flex-col gap-2.5 rounded-card border border-line bg-surface p-3.5 shadow-hairline"
          >
            <div className="flex gap-2">
              <input
                type="text"
                value={messageText}
                onChange={(e) => setMessageText(e.target.value)}
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  if (ime.guardFormEnter(e)) return;
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    void handleSendToLead();
                  }
                }}
                placeholder="对专项负责人下达指令、调整优先级或拆新话题…"
                className="v2-focus h-(--v2-ctl-md) min-w-0 flex-1 rounded-ctl border border-line bg-field px-3 text-[14px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
              />
              <Button type="submit" variant="brand" size="md" disabled={sending || !messageText.trim()}>
                <Send className="size-3.5" />
                <span>发送</span>
              </Button>
            </div>
            <ModelConfigBar scopeKey={scopeKey} />
          </form>
        </div>
      ) : null}

      {/* 专项视图 2：专项的话题列表 */}
      {!isGroup && tab === 'topics' ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Segmented<CustodyFilter>
              label="托管筛选"
              size="sm"
              value={custodyFilter}
              onValueChange={(next) => updateUrlParams({ custody: next })}
              items={[
                { value: 'all', label: `全部（${childTopics.length}）` },
                { value: 'lead', label: '后台托管' },
                { value: 'owner', label: '我在手' },
              ]}
            />
            <NewTopicButton projectId={project.id} />
          </div>

          <div className="flex flex-col gap-2">
            {filteredChildren.map((t) => (
              <ManagedChildTopicRow
                key={t.id}
                topicId={t.id}
                onOpenPage={openTopicPage}
                onOpenRail={openTopicRail}
              />
            ))}
          </div>
        </div>
      ) : null}

      {/* 专项视图 3：项目简报与自动记录 */}
      {!isGroup && tab === 'brief' && detail ? (
        <div className="flex flex-col gap-4">
          <section className="flex flex-col gap-2 rounded-card border border-line bg-surface p-4">
            <h2 className="m-0 text-[14px] font-semibold text-ink">项目简报</h2>
            {detail.background ? (
              <p className="m-0 text-[13px] leading-relaxed text-ink-2">{detail.background}</p>
            ) : (
              <p className="m-0 text-[13px] text-ink-3">负责人尚未写入背景说明。</p>
            )}
            <div className="mt-2 flex flex-col gap-2">
              {detail.actions.map((act) => (
                <div
                  key={act.id}
                  className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page p-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[13px] font-semibold text-ink">{act.title}</span>
                    <div className="flex items-center gap-1.5">
                      {act.topicNumbers.map((num) => (
                        <TopicChip key={num} number={num} hubClient={hubClient} />
                      ))}
                      <Badge
                        tone={
                          act.status === '等你'
                            ? 'warn'
                            : act.status === '在做'
                              ? 'brand'
                              : act.status === '做完'
                                ? 'ok'
                                : 'neutral'
                        }
                      >
                        {act.status}
                      </Badge>
                    </div>
                  </div>
                  {act.summary ? <p className="m-0 text-[12px] text-ink-2">{act.summary}</p> : null}
                </div>
              ))}
            </div>
          </section>

          {/* 消耗分布表：仅真实有数据时展示，统一使用全站 STATUS_DOT */}
          {detail.tokenBreakdown.length > 0 ? (
            <section className="flex flex-col gap-2 rounded-card border border-line bg-surface p-4">
              <h2 className="m-0 text-[14px] font-semibold text-ink">token 花在哪</h2>
              <div className="flex flex-col gap-1.5">
                {detail.tokenBreakdown.map((row) => (
                  <div
                    key={row.topicNumber}
                    className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[13px]"
                  >
                    <div className="flex min-w-0 flex-1 items-center gap-2">
                      <span
                        className={cn(
                          'size-[7px] shrink-0 rounded-full',
                          getTopicStatusDotClass(row.tone),
                        )}
                        aria-hidden="true"
                      />
                      <TopicChip number={row.topicNumber} hubClient={hubClient} />
                      <span className="min-w-0 flex-1 truncate text-ink-2">{row.title}</span>
                    </div>
                    <span className="shrink-0 font-mono text-[12px] font-medium text-ink tabular-nums">
                      {row.tokensLabel}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          ) : null}

          {detail.autoHandledNotes.length > 0 ? (
            <section className="flex flex-col gap-2 rounded-card border border-line bg-surface p-4">
              <h2 className="m-0 text-[14px] font-semibold text-ink">低风险自动推进记录</h2>
              {detail.autoHandledNotes.map((item) => (
                <div
                  key={item.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-2"
                >
                  <div className="flex items-center gap-2">
                    <TopicChip number={item.topicNumber} hubClient={hubClient} />
                    <span>{item.text}</span>
                  </div>
                  <span className="font-mono text-[11px] text-ink-3 tabular-nums">
                    {item.timeLabel}
                  </span>
                </div>
              ))}
            </section>
          ) : null}
        </div>
      ) : null}

      <UpgradeGroupDialog
        projectId={project.id}
        title={project.title}
        open={upgradeOpen}
        onOpenChange={setUpgradeOpen}
      />

      <DissolveGroupDialog
        title={project.title}
        topicCount={childTopics.length}
        open={dissolveOpen}
        busy={dissolving}
        onOpenChange={setDissolveOpen}
        onConfirm={() => void handleConfirmDissolve()}
      />
    </div>
  );
}
