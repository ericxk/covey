/**
 * 专项与手动分组主视图（ProjectPage，/projects/:id）：
 * - 方案 A 统一单行页头 + 42px 固顶本轮涉及话题速查带（吸收方案 B）；
 * - 交付卡顶部粘性出处带（常驻 32px 主按钮“看 Txxxx 原文” + 并排对照 + 新标签页；手机两排 44px 热区）；
 * - 调度动态簇外露 T 号芯片无需展开即直达；失败无声唤醒轮绝不折叠成做完；
 * - 手动分组模式支持一键开启负责人（含 50/50 满额拦截）、解散分组与组内话题管理。
 */
import * as React from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ArrowDownRight,
  ArrowRightLeft,
  ChevronRight,
  Columns2,
  ExternalLink,
  PanelRight,
  Send,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK, type TopicEntity } from '@v2/shared';
import {
  usePendingQuestionIds,
  useProject,
  useProjectTopicIds,
  useRightRail,
  useStore,
} from '@v2/store';
import { Badge, Button, cn, Segmented } from '@v2/ui';
import { isInteractiveClickTarget, TopicChip, TopicText } from '@v2/features/links';
import { buildTopicPath } from '../../routeTable';
import { GroupIcon, UpgradeGroupDialog } from '../cockpit/GroupDialogs';
import { QuestionCard } from '../cockpit/QuestionCard';
import { formatRelativeTime } from '../runtime/liveStages';
import { ProcessCard } from '../runtime/ProcessCard';
import {
  FailoverBar,
  ModelConfigBar,
  NewTopicButton,
  SessionChip,
} from '../runtime/SharedBars';
import { useWorkspace, useWorkspaceVersion } from '../runtime/WorkspaceContext';

type ProjectTab = 'chat' | 'topics' | 'brief';
type CustodyFilter = 'all' | 'lead' | 'owner';

const STATUS_DOT: Record<string, string> = {
  waiting: 'bg-warn',
  stopped: 'bg-err',
  stuck: 'bg-warn',
  result: 'bg-ok',
  running: 'bg-brand',
  done: 'bg-ok',
};

export function ProjectPage(): React.ReactElement {
  useWorkspaceVersion();
  const { id: projectId = '' } = useParams<{ id: string }>();
  const store = useStore();
  const navigate = useNavigate();
  const project = useProject(projectId);
  const childTopicIds = useProjectTopicIds(projectId);
  const pendingQuestionIds = usePendingQuestionIds();
  const rail = useRightRail();
  const { engine, hubClient } = useWorkspace();

  const [tab, setTab] = React.useState<ProjectTab>('chat');
  const [custodyFilter, setCustodyFilter] = React.useState<CustodyFilter>('all');
  const [clusterOpen, setClusterOpen] = React.useState(false);
  const [upgradeOpen, setUpgradeOpen] = React.useState(false);
  const [messageText, setMessageText] = React.useState('');
  const [sending, setSending] = React.useState(false);
  const composingRef = React.useRef(false);

  if (!project) {
    return (
      <div className="flex flex-col gap-3 rounded-card border border-line bg-surface p-5 shadow-card">
        <h1 className="m-0 text-[18px] font-semibold text-ink">找不到该专项或分组</h1>
        <p className="m-0 text-[13px] text-ink-2">
          标识「{projectId}」可能已被解散或尚未同步到本地。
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
  const scopeKey = `project:${project.id}`;
  const leadTurns = engine.getTopicTurns(scopeKey);
  const projectQuestions = pendingQuestionIds.filter(
    (qid) => store.getEntity('question', qid)?.project_id === project.id,
  );
  const childTopics = childTopicIds
    .map((tid) => store.getEntity('topic', tid))
    .filter((t): t is TopicEntity => Boolean(t));

  const filteredChildren = childTopics.filter((t) => {
    if (custodyFilter === 'lead') return t.custody === 'lead';
    if (custodyFilter === 'owner') return t.custody === 'owner';
    return true;
  });

  const openTopicRail = (topicId: string, num: number, title: string, splitMode: boolean): void => {
    const keepSplit = splitMode || (rail.slot === 'topic_ctx' && rail.splitMode);
    store.openRightRail('topic_ctx', topicId, {
      title: `T${num} · ${title}`,
      splitMode: keepSplit,
      meta: { topicNumber: num },
    });
  };

  const openTopicPage = (topicId: string, num: number | null, title: string): void => {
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
  };

  const handleDowngrade = async (): Promise<void> => {
    try {
      await engine.downgradeProjectToGroup(project.id);
      // 按拍板：降级为分组不再放 7 天撤销条，随时点“开启负责人”即可原位升回
      toast.success('已降级为手动分组，原托管子话题已转为我在手，随时可再次开启负责人');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '降级失败');
    }
  };

  const handleDissolve = async (): Promise<void> => {
    try {
      await engine.dissolveGroup(project.id);
      toast.success('已解散分组，原组内话题全部保留为独立话题');
      navigate('/');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '解散分组失败');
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
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="m-0 text-[18px] font-semibold leading-snug text-ink md:truncate">
                  {project.title}
                </h1>
                <Badge tone={isGroup ? 'neutral' : look.tone}>
                  {isGroup ? '手动分组' : look.word}
                </Badge>
              </div>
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
                <Button variant="quiet" size="sm" onClick={() => void handleDissolve()}>
                  <Trash2 className="size-3.5" />
                  <span>解散分组</span>
                </Button>
              </>
            ) : (
              <Button variant="quiet" size="sm" onClick={() => void handleDowngrade()}>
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
              onValueChange={setTab}
              items={[
                { value: 'chat', label: '对话与调度' },
                { value: 'topics', label: `执行线（${childTopics.length}）` },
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

      {/* 42px 固顶本轮涉及话题速查带（仅专项模式展示，横向可滚带右缘渐隐） */}
      {!isGroup && detail && detail.railTopicNumbers.length > 0 ? (
        <div
          data-topic-rail-bar="true"
          className="sticky -top-5 z-(--v2-z-sticky) flex min-h-[42px] items-center gap-2 rounded-ctl border border-line bg-surface/95 px-3 py-1.5 shadow-hairline backdrop-blur-xs"
        >
          <span className="shrink-0 text-[12px] font-semibold text-ink-3">本轮涉及话题</span>
          <div className="v2-scroll-fade-x flex min-w-0 flex-1 items-center gap-1.5 pr-6">
            {detail.railTopicNumbers.map((pill) => {
              const targetId = pill.topicId ?? store.getTopicIdByNumber(pill.number);
              const isActive =
                rail.slot === 'topic_ctx' &&
                ((targetId && rail.targetId === targetId) ||
                  rail.meta?.topicNumber === pill.number);
              return (
                <button
                  key={pill.number}
                  type="button"
                  data-rail-pill={pill.number}
                  aria-pressed={isActive}
                  onClick={() => {
                    if (targetId) {
                      openTopicRail(targetId, pill.number, pill.shortTitle, false);
                    } else {
                      navigate(`/topics/num/${pill.number}`);
                    }
                  }}
                  className={cn(
                    'v2-focus inline-flex h-[30px] shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 text-[12px] transition-colors pointer-coarse:min-h-(--v2-hit)',
                    isActive
                      ? 'border-brand-line bg-brand-tint font-medium text-brand-ink'
                      : 'border-line bg-page text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
                  )}
                >
                  <span className="font-mono font-medium text-brand-ink tabular-nums">
                    T{pill.number}
                  </span>
                  <span className="max-w-[120px] truncate">{pill.shortTitle}</span>
                  <span className="rounded-[4px] bg-surface px-1 py-0.5 text-[10px] text-ink-3">
                    {pill.tag}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      ) : null}

      {/* 手动分组主体 */}
      {isGroup ? (
        <section className="flex flex-col gap-3">
          <div className="rounded-ctl border border-line bg-page px-4 py-3 text-[13px] text-ink-2">
            手动分组只用于把相关话题归到一起：没有负责人、不耗额外模型，组内话题不会因 3 天不活跃自动沉降。需要协同推进时点上方「开启负责人」即可升级。
          </div>
          {childTopics.length === 0 ? (
            <div className="rounded-card border border-line bg-surface p-5 text-[13px] text-ink-3">
              这个分组里还没有话题，点右上角「+ 新话题」可直接建进本组。
            </div>
          ) : (
            <div className="flex flex-col gap-2">
              {childTopics.map((t) => {
                const tLook = STATE_LOOK[t.tone] ?? STATE_LOOK.idle;
                return (
                  <div
                    key={t.id}
                    onClick={(e) => {
                      if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
                      openTopicPage(t.id, t.number, t.title);
                    }}
                    className="flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 hover:border-line-strong md:flex-row md:items-center md:justify-between"
                  >
                    <div className="flex min-w-0 flex-1 flex-col gap-1 md:flex-row md:items-center md:gap-2.5">
                      <span className="text-[14px] font-medium leading-snug text-ink md:flex-1 md:truncate">
                        {t.title}
                      </span>
                      <div className="v2-meta-row text-[12px] text-ink-3">
                        {t.number ? (
                          <span className="font-mono text-brand-ink">T{t.number}</span>
                        ) : null}
                        <Badge tone={tLook.tone}>{tLook.word}</Badge>
                        <span>{formatRelativeTime(t.updated_at)}</span>
                      </div>
                    </div>
                    <Button
                      variant="quiet"
                      size="sm"
                      onClick={() => void engine.moveTopicToProject(t.id, null)}
                    >
                      移出分组
                    </Button>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      ) : null}

      {/* 专项视图 1：对话与调度 */}
      {!isGroup && tab === 'chat' ? (
        <div className="flex flex-col gap-4">
          <FailoverBar scopeKey={scopeKey} />

          {/* 内联 5 级溯源问题卡 */}
          {projectQuestions.map((qid) => (
            <QuestionCard key={qid} questionId={qid} />
          ))}

          {/* 交付卡：顶部粘性出处带（32px 主钮「看 Txxxx 原文」 + 并排对照 + 新签） */}
          {detail?.deliverables.map((dlv) => (
            <article
              key={dlv.id}
              data-deliverable-card={dlv.topicNumber}
              className="overflow-hidden rounded-card border border-line bg-surface shadow-card"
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
                      <span className="shrink-0 font-mono text-[11px] text-ink-3 tabular-nums">
                        {item.timeLabel}
                      </span>
                    </div>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}

          {/* 负责人对话与无声唤醒轮（失败唤醒外显、正常唤醒折叠） */}
          <div className="flex flex-col gap-3">
            {leadTurns.map((turn) =>
              turn.isWakeTurn ? (
                <ProcessCard
                  key={turn.id}
                  turn={turn}
                  onRetry={() => {
                    toast.success('已重新发起负责人唤醒核查');
                  }}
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
                  <ProcessCard turn={turn} />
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
                onCompositionStart={() => {
                  composingRef.current = true;
                }}
                onCompositionEnd={() => {
                  composingRef.current = false;
                }}
                onKeyDown={(e) => {
                  if (composingRef.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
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

      {/* 专项视图 2：执行线列表 */}
      {!isGroup && tab === 'topics' ? (
        <div className="flex flex-col gap-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Segmented<CustodyFilter>
              label="托管筛选"
              size="sm"
              value={custodyFilter}
              onValueChange={setCustodyFilter}
              items={[
                { value: 'all', label: `全部（${childTopics.length}）` },
                { value: 'lead', label: '后台托管' },
                { value: 'owner', label: '我在手' },
              ]}
            />
            <NewTopicButton projectId={project.id} />
          </div>

          <div className="flex flex-col gap-2">
            {filteredChildren.map((t) => {
              const tLook = STATE_LOOK[t.tone] ?? STATE_LOOK.idle;
              return (
                <div
                  key={t.id}
                  onClick={(e) => {
                    if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
                    openTopicPage(t.id, t.number, t.title);
                  }}
                  className="flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 hover:border-line-strong md:flex-row md:items-center md:justify-between"
                >
                  <div className="flex min-w-0 flex-1 flex-col gap-1.5 md:flex-row md:items-center md:gap-2.5">
                    <span className="text-[14px] font-medium leading-snug text-ink md:flex-1 md:truncate">
                      {t.title}
                    </span>
                    <div className="v2-meta-row shrink-0 text-[12px] text-ink-3">
                      {t.number ? (
                        <span className="font-mono font-medium text-brand-ink">T{t.number}</span>
                      ) : null}
                      <Badge tone={tLook.tone}>{tLook.word}</Badge>
                      <Badge tone={t.custody === 'lead' ? 'neutral' : 'brand'}>
                        {t.custody === 'lead' ? '后台托管' : '我在手'}
                      </Badge>
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <Button
                      variant="quiet"
                      size="sm"
                      onClick={() =>
                        void engine
                          .setTopicCustody(t.id, t.custody === 'lead' ? 'owner' : 'lead')
                          .then(() =>
                            toast.success(
                              t.custody === 'lead' ? '已接管到我在手' : '已交回负责人托管',
                            ),
                          )
                      }
                    >
                      <ArrowRightLeft className="size-3.5" />
                      <span>{t.custody === 'lead' ? '我来接管' : '交回托管'}</span>
                    </Button>
                    <Button
                      variant="quiet"
                      size="sm"
                      onClick={() => openTopicRail(t.id, t.number ?? 1, t.title, false)}
                    >
                      <PanelRight className="size-3.5" />
                      <span>侧栏看</span>
                    </Button>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {/* 专项视图 3：项目简报与自动记录 */}
      {!isGroup && tab === 'brief' && detail ? (
        <div className="flex flex-col gap-4">
          <section className="flex flex-col gap-2 rounded-card border border-line bg-surface p-4">
            <h2 className="m-0 text-[14px] font-semibold text-ink">项目简报</h2>
            <p className="m-0 text-[13px] leading-relaxed text-ink-2">{detail.background}</p>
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
                  <p className="m-0 text-[12px] text-ink-2">{act.summary}</p>
                </div>
              ))}
            </div>
          </section>

          {/* 消耗分布表：仅保留行首单一状态圆点，绝不和芯片随机圆点并列冲突 */}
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
                        STATUS_DOT[row.tone] ?? 'bg-ink-3',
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
    </div>
  );
}
