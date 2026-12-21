/**
 * 方案 A「静默舱」宽纸双段驾驶舱（CockpitPage）：
 * - 第一层：现在等你拍板（双列横排 5 级溯源问题卡）；
 * - 第二层：我的专项 · 委托推进中（4 态筛选同步 URL、过滤已收起/已收尾、真实待决问题置顶）；
 * - 第三层：我的在手话题 · 亲自下场中（三段分桶 + 3 天自动沉降 5 条豁免 + 已结案折叠区）；
 * - 全部列表改用实体窄订阅（零渲染期 store.getEntity() 与全局 useWorkspaceVersion() 广播）。
 */
import * as React from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Archive,
  ArrowRightLeft,
  Check,
  ChevronRight,
  FolderPlus,
  Mail,
  MailOpen,
  PanelRight,
  Pin,
  RotateCcw,
} from 'lucide-react';
import { toast } from 'sonner';
import { STATE_LOOK, type ProjectEntity } from '@v2/shared';
import {
  useActiveRunIds,
  useAllTopicIds,
  useConnMeta,
  useDeskTopicIds,
  usePendingQuestionIds,
  useProject,
  useProjectIds,
  useProjectTopicIds,
  useStore,
  useTopic,
  useTopicDesk,
} from '@v2/store';
import { Badge, Button, cn } from '@v2/ui';
import { isInteractiveClickTarget } from '@v2/features/links';
import { buildProjectPath, buildTopicPath } from '../../routeTable';
import { formatRelativeTime } from '../runtime/liveStages';
import {
  getTopicStatusDotClass,
  isTopicClosed,
  useTopicCustodyToggle,
} from '../runtime/sharedHelpers';
import { FailedOpsRetryBar, NewTopicButton } from '../runtime/SharedBars';
import { useEntitiesByIds, useTopicDesksByIds } from '../runtime/storeHooks';
import { useWorkspace, useWorkspaceScope } from '../runtime/WorkspaceContext';
import {
  bucketDeskTopics,
  filterAndSortCockpitProjects,
  isNearAutoSettle,
  type ProjectStatusFilter,
} from './cockpitLogic';
import { CreateGroupDialog, GroupIcon } from './GroupDialogs';
import { QuestionCard } from './QuestionCard';

const PROJECT_STATUS_TABS: readonly { value: ProjectStatusFilter; label: string }[] = [
  { value: 'active', label: '活跃' },
  { value: 'paused', label: '已暂停' },
  { value: 'finished', label: '已收尾' },
  { value: 'archived', label: '已收起' },
];

const CLOSED_PAGE_STEP = 50;

function parseProjectStatusParam(raw: string | null): ProjectStatusFilter {
  if (raw === 'paused' || raw === 'finished' || raw === 'archived') return raw;
  return 'active';
}

const ProjectStripRow = React.memo(function ProjectStripRow({
  projectId,
  hasPendingQuestion,
}: {
  projectId: string;
  hasPendingQuestion: boolean;
}): React.ReactElement | null {
  useWorkspaceScope(`project:${projectId}`);
  const project = useProject(projectId);
  const childIds = useProjectTopicIds(projectId);
  const childTopics = useEntitiesByIds('topic', childIds);
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();

  if (!project || project.mode !== 'project') return null;

  const detail = engine.getProjectDetail(projectId);
  const delegatedCount = childTopics.filter((t) => t.custody === 'lead').length;
  const ownerCount = childTopics.filter((t) => t.custody === 'owner').length;
  const doneGoals = detail?.doneGoals ?? 0;
  const totalGoals = Math.max(1, detail?.totalGoals ?? 1);
  const pct = Math.min(100, Math.round((doneGoals / totalGoals) * 100));
  const look = STATE_LOOK[project.tone] ?? STATE_LOOK.idle;
  const pendingFlag = hasPendingQuestion || project.pending_count > 0;
  const hasAlertDot = pendingFlag || project.running_count > 0;
  const initial = (project.title.trim()[0] ?? '专').toUpperCase();

  const openProject = (): void => {
    const path = buildProjectPath(project.id);
    store.openWorkTab({
      id: `project:${project.id}`,
      path,
      title: project.title,
      kind: 'project',
      preview: false,
    });
    navigate(path);
  };

  return (
    <button
      type="button"
      onClick={openProject}
      data-cockpit-project={project.id}
      className="v2-focus flex w-full cursor-pointer flex-col gap-2.5 rounded-card border border-line bg-surface px-4 py-3.5 text-left shadow-hairline transition-colors hover:border-line-strong hover:bg-hover/30"
    >
      <div className="flex items-start gap-2.5">
        <span
          className={cn(
            'mt-2 size-[7px] shrink-0 rounded-full',
            hasAlertDot ? (pendingFlag ? 'bg-warn' : 'bg-brand') : 'bg-transparent',
          )}
          aria-hidden="true"
        />
        <span
          className="mt-0.5 inline-flex size-7 shrink-0 items-center justify-center rounded-full text-[12px] font-semibold text-brand-fg"
          style={{ backgroundColor: detail?.avatarColor ?? '#0F766E' }}
        >
          {initial}
        </span>

        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="break-words text-[14px] font-semibold text-ink">{project.title}</span>
            <div className="flex shrink-0 items-center gap-1.5">
              <Badge tone={pendingFlag ? 'warn' : look.tone}>
                {pendingFlag
                  ? `待你拍板 ${Math.max(1, project.pending_count)}`
                  : project.running_count > 0
                    ? `推进中 ${project.running_count}`
                    : '待命'}
              </Badge>
              <span className="text-[11px] text-ink-3 tabular-nums">
                {formatRelativeTime(project.updated_at)}
              </span>
            </div>
          </div>

          <div className="v2-meta-row mt-1 text-[12px] text-ink-3 tabular-nums">
            <span>
              目标 {doneGoals}/{totalGoals}
            </span>
            <span>后台托管 {delegatedCount}</span>
            <span>我在手 {ownerCount}</span>
          </div>

          {project.lead_attention ? (
            <p className="mt-1.5 mb-0 text-[12px] leading-relaxed text-ink-2">
              {project.lead_attention}
            </p>
          ) : null}

          <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-inset">
            <div
              className="h-full rounded-full bg-brand transition-[width] duration-(--v2-dur-size)"
              style={{ width: `${pct}%` }}
            />
          </div>
        </div>
      </div>
    </button>
  );
});

const DeskTopicRow = React.memo(function DeskTopicRow({
  topicId,
  inManualGroup,
}: {
  topicId: string;
  inManualGroup: boolean;
}): React.ReactElement | null {
  useWorkspaceScope(`extra:${topicId}`);
  const topic = useTopic(topicId);
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();
  const { busyTopicId, toggleCustody } = useTopicCustodyToggle();
  if (!topic) return null;

  const extra = engine.getTopicExtra(topicId);
  const watchers = engine.getWatchers(topicId);
  const nearSettle = isNearAutoSettle(topic, {
    extra,
    inManualGroup,
    hasActiveWatcher: watchers.some((w) => w.topicId === topicId),
  });
  const look = STATE_LOOK[topic.tone] ?? STATE_LOOK.idle;
  const dotColor = getTopicStatusDotClass(topic.tone);

  const openTopic = (): void => {
    const path = buildTopicPath(topic.id);
    store.openWorkTab({
      id: `topic:${topic.id}`,
      path,
      title: topic.title || '话题',
      kind: 'topic',
      preview: true,
      topicNumber: topic.number,
    });
    navigate(path);
  };

  const handleCloseDesk = async (): Promise<void> => {
    try {
      await engine.setTopicDesk(topic.id, false, 'owner');
      toast.success(`已结案「${topic.title}」`, {
        action: {
          label: '撤销',
          onClick: () => {
            void engine.setTopicDesk(topic.id, true).catch((err) => {
              toast.error(err instanceof Error ? err.message : '撤销结案失败');
            });
          },
        },
      });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '结案失败');
    }
  };

  return (
    <div
      role="group"
      data-desk-topic={topic.id}
      onClick={(e) => {
        if (isInteractiveClickTarget(e.target, e.currentTarget)) return;
        openTopic();
      }}
      className="group flex cursor-pointer flex-col gap-2 rounded-ctl border border-line bg-surface px-3.5 py-3 transition-colors hover:border-line-strong hover:bg-hover/30 md:flex-row md:items-center md:justify-between md:gap-3 md:py-2.5"
    >
      {/* 手机两行布局（标题通栏防孤字）；桌面单行并保留统一左侧状态圆点 */}
      <div className="flex min-w-0 flex-1 items-start gap-2.5 md:items-center">
        <span
          className={cn(
            'mt-1.5 hidden size-[7px] shrink-0 rounded-full md:mt-0 md:inline-block',
            dotColor,
          )}
          aria-hidden="true"
        />
        <div className="flex min-w-0 flex-1 flex-col gap-1.5 md:flex-row md:items-center md:gap-2.5">
          <button
            type="button"
            onClick={openTopic}
            className="v2-focus min-w-0 cursor-pointer border-0 bg-transparent p-0 text-left text-[14px] font-medium leading-snug text-ink pointer-coarse:flex pointer-coarse:min-h-(--v2-hit) pointer-coarse:items-center md:flex-1 md:truncate"
          >
            {topic.title || '未命名话题'}
          </button>

          <div className="v2-meta-row shrink-0 text-[12px] text-ink-3">
            {topic.number ? (
              <span className="font-mono text-[12px] font-medium text-brand-ink tabular-nums">
                T{topic.number}
              </span>
            ) : null}
            <Badge tone={look.tone}>{look.word}</Badge>
            {topic.unread ? (
              <span className="size-1.5 shrink-0 rounded-full bg-brand" aria-label="未读" />
            ) : null}
            {topic.pinned_at ? (
              <span className="inline-flex items-center gap-0.5 text-[11px] text-ink-3">
                <Pin className="size-3" />
                置顶
              </span>
            ) : null}
            {nearSettle ? <Badge tone="warn">明天自动沉降</Badge> : null}
            <span className="text-[11px] tabular-nums">{formatRelativeTime(topic.updated_at)}</span>
          </div>
        </div>
      </div>

      {/* 快捷操作：标已读/未读、交回托管、结案、侧栏看 */}
      <div className="flex flex-wrap items-center gap-1 md:shrink-0">
        <Button
          variant="quiet"
          size="sm"
          title={topic.unread ? '标已读' : '标回未读'}
          onClick={() =>
            void engine.setTopicRead(topic.id, !topic.unread).catch((err) => {
              toast.error(err instanceof Error ? err.message : '更新已读状态失败');
            })
          }
        >
          {topic.unread ? <MailOpen className="size-3.5" /> : <Mail className="size-3.5" />}
          <span className="md:hidden">{topic.unread ? '已读' : '未读'}</span>
        </Button>

        {topic.project_id && !inManualGroup ? (
          <Button
            variant="quiet"
            size="sm"
            title="交回负责人托管"
            disabled={busyTopicId === topic.id}
            onClick={() => void toggleCustody(topic.id, topic.custody, 'lead')}
          >
            <ArrowRightLeft className="size-3.5" />
            <span>交回托管</span>
          </Button>
        ) : null}

        <Button variant="quiet" size="sm" title="结案并收起" onClick={() => void handleCloseDesk()}>
          <Archive className="size-3.5" />
          <span>结案</span>
        </Button>

        <Button
          variant="quiet"
          size="sm"
          onClick={() =>
            store.openRightRail('topic_ctx', topic.id, {
              title: topic.number ? `T${topic.number} · ${topic.title}` : topic.title,
              meta: { topicNumber: topic.number },
            })
          }
        >
          <PanelRight className="size-3.5" />
          <span>侧栏看</span>
        </Button>
      </div>
    </div>
  );
});

const ClosedTopicRow = React.memo(function ClosedTopicRow({
  topicId,
}: {
  topicId: string;
}): React.ReactElement | null {
  useWorkspaceScope(`extra:${topicId}`);
  const topic = useTopic(topicId);
  const desk = useTopicDesk(topicId);
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();
  if (!topic || !isTopicClosed(topic, desk)) return null;

  const extra = engine.getTopicExtra(topicId);
  const closedByLabel = extra.deskClosedBy === 'auto' ? '3 天自动沉降' : '手动结案';

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[13px]">
      <button
        type="button"
        onClick={() => {
          const path = buildTopicPath(topic.id);
          store.openWorkTab({
            id: `topic:${topic.id}`,
            path,
            title: topic.title || '话题',
            kind: 'topic',
            preview: true,
            topicNumber: topic.number,
          });
          navigate(path);
        }}
        className="v2-focus flex min-w-0 flex-1 cursor-pointer items-center gap-2 border-0 bg-transparent p-0 text-left text-ink-2 hover:text-ink pointer-coarse:min-h-(--v2-hit)"
      >
        {topic.number ? (
          <span className="shrink-0 font-mono text-[12px] text-ink-3 tabular-nums">
            T{topic.number}
          </span>
        ) : null}
        <span className="min-w-0 flex-1 truncate">{topic.title}</span>
        <Badge tone="neutral">{closedByLabel}</Badge>
      </button>
      <Button
        variant="secondary"
        size="sm"
        onClick={() => {
          void engine
            .setTopicDesk(topic.id, true)
            .then(() => toast.success('已重开到在手话题'))
            .catch((err) => toast.error(err instanceof Error ? err.message : '重开失败'));
        }}
      >
        <RotateCcw className="size-3.5" />
        <span>重开</span>
      </Button>
    </div>
  );
});

const ManualGroupCard = React.memo(function ManualGroupCard({
  project,
}: {
  project: ProjectEntity;
}): React.ReactElement {
  useWorkspaceScope(`project:${project.id}`);
  const topicIds = useProjectTopicIds(project.id);
  const store = useStore();
  const navigate = useNavigate();
  const { engine } = useWorkspace();
  const detail = engine.getProjectDetail(project.id);

  return (
    <button
      type="button"
      onClick={() => {
        const path = buildProjectPath(project.id);
        store.openWorkTab({
          id: `project:${project.id}`,
          path,
          title: project.title,
          kind: 'project',
          preview: false,
        });
        navigate(path);
      }}
      className="v2-focus flex cursor-pointer flex-col gap-2 rounded-card border border-line bg-surface p-3.5 text-left shadow-hairline transition-colors hover:border-line-strong hover:bg-hover/30"
    >
      <div className="flex items-center gap-2.5">
        <span
          className="inline-flex size-7 shrink-0 items-center justify-center rounded-[7px] text-brand-fg"
          style={{ backgroundColor: detail?.avatarColor ?? '#475569' }}
        >
          <GroupIcon iconKey={detail?.avatarIcon ?? 'folder'} className="size-3.5" />
        </span>
        <span className="min-w-0 flex-1 truncate text-[14px] font-semibold text-ink">
          {project.title}
        </span>
        <Badge tone="neutral">{topicIds.length} 话题</Badge>
      </div>
      <div className="v2-meta-row text-[12px] text-ink-3">
        <span>纯归类分组</span>
        <span>不自动沉降</span>
        <span className="tabular-nums">{formatRelativeTime(project.updated_at)}</span>
      </div>
    </button>
  );
});

export function CockpitPage(): React.ReactElement {
  const conn = useConnMeta();
  const pendingQuestionIds = usePendingQuestionIds();
  const projectIds = useProjectIds();
  const deskTopicIds = useDeskTopicIds();
  const allTopicIds = useAllTopicIds();
  const activeRunIds = useActiveRunIds();
  const { engine } = useWorkspace();

  const [searchParams, setSearchParams] = useSearchParams();
  const projectStatusFilter = parseProjectStatusParam(searchParams.get('pstatus'));

  const projects = useEntitiesByIds('project', projectIds);
  const deskTopics = useEntitiesByIds('topic', deskTopicIds);
  const pendingQuestions = useEntitiesByIds('question', pendingQuestionIds);
  const allTopics = useEntitiesByIds('topic', allTopicIds);
  const allDesks = useTopicDesksByIds(allTopicIds);

  const [createGroupOpen, setCreateGroupOpen] = React.useState(false);
  const [closedOpen, setClosedOpen] = React.useState(false);
  const [closedLimit, setClosedLimit] = React.useState(CLOSED_PAGE_STEP);

  const pendingQuestionProjectIds = React.useMemo(() => {
    const set = new Set<string>();
    for (const q of pendingQuestions) {
      if (q.status === 'open' && q.project_id) set.add(q.project_id);
    }
    return set;
  }, [pendingQuestions]);

  const managedProjects = React.useMemo(
    () =>
      filterAndSortCockpitProjects(projects, pendingQuestionProjectIds, {
        statusFilter: projectStatusFilter,
      }),
    [pendingQuestionProjectIds, projectStatusFilter, projects],
  );

  const manualGroups = React.useMemo(
    () => projects.filter((p) => p.mode === 'group' && p.status !== 'archived'),
    [projects],
  );
  const groupIdSet = React.useMemo(() => new Set(manualGroups.map((g) => g.id)), [manualGroups]);

  const buckets = React.useMemo(() => bucketDeskTopics(deskTopics), [deskTopics]);

  const closedTopicIds = React.useMemo(() => {
    const ids: string[] = [];
    for (const t of allTopics) {
      if (isTopicClosed(t, allDesks.get(t.id))) ids.push(t.id);
    }
    return ids;
  }, [allDesks, allTopics]);

  const setProjectStatusFilter = (next: ProjectStatusFilter): void => {
    const params = new URLSearchParams(searchParams);
    if (next === 'active') params.delete('pstatus');
    else params.set('pstatus', next);
    setSearchParams(params, { replace: true });
  };

  const isEmpty =
    allTopicIds.length === 0 && projectIds.length === 0 && pendingQuestionIds.length === 0;

  return (
    <div data-cockpit-page="true" className="flex flex-col gap-6 pb-8">
      {/* 顶栏标题与主动作 */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="m-0 text-[20px] font-semibold text-ink">驾驶舱</h1>
          <p className="mt-1 mb-0 text-[13px] text-ink-3">
            {pendingQuestionIds.length > 0
              ? `现在有 ${pendingQuestionIds.length} 件事等你拍板，${activeRunIds.length} 条任务在做。`
              : activeRunIds.length > 0
                ? `全部待办已清空，当前 ${activeRunIds.length} 条任务正在后台推进。`
                : '今天很安静，随时可以开启新话题或按分组整理手头事项。'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <NewTopicButton />
          <Button variant="secondary" size="sm" onClick={() => setCreateGroupOpen(true)}>
            <FolderPlus className="size-3.5" />
            <span>新建分组</span>
          </Button>
          {isEmpty && !conn.bootstrapped ? (
            <Button variant="quiet" size="sm" onClick={() => engine.loadDemoBootstrap()}>
              载入演示数据
            </Button>
          ) : null}
        </div>
      </div>

      <FailedOpsRetryBar />

      {/* 第一层：现在等你拍板（双列横排） */}
      <section aria-label="现在等你拍板" className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <h2 className="m-0 text-[14px] font-semibold text-ink">
            现在等你拍板（{pendingQuestionIds.length}）
          </h2>
        </div>
        {pendingQuestionIds.length === 0 ? (
          <div className="flex items-center gap-2 rounded-card border border-line bg-surface px-4 py-3 text-[13px] text-ink-2">
            <Check className="size-4 shrink-0 text-ok-ink" />
            <span>当前没有等你拍板的审批或问题卡。</span>
          </div>
        ) : (
          <div
            className={cn(
              'grid grid-cols-1 gap-3.5',
              pendingQuestionIds.length > 1 && 'lg:grid-cols-2',
            )}
          >
            {pendingQuestionIds.map((qid) => (
              <QuestionCard key={qid} questionId={qid} compact />
            ))}
          </div>
        )}
      </section>

      {/* 第二层：我的专项 · 委托推进中（含 4 态筛选 + 待决置顶） */}
      <section aria-label="我的专项" className="flex flex-col gap-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="m-0 text-[14px] font-semibold text-ink">
            我的专项 · 委托推进中（{managedProjects.length}）
          </h2>
          <div
            role="group"
            aria-label="按专项状态筛选"
            className="v2-scroll-fade-x flex items-center gap-1 pr-4"
          >
            {PROJECT_STATUS_TABS.map((item) => {
              const active = projectStatusFilter === item.value;
              return (
                <button
                  key={item.value}
                  type="button"
                  aria-pressed={active}
                  data-project-status-filter={item.value}
                  onClick={() => setProjectStatusFilter(item.value)}
                  className={cn(
                    'v2-focus inline-flex h-7 shrink-0 cursor-pointer items-center whitespace-nowrap rounded-full border px-2.5 text-[12px] font-medium transition-colors pointer-coarse:min-h-(--v2-hit)',
                    active
                      ? 'border-brand-line bg-brand-tint text-brand-ink'
                      : 'border-line bg-surface text-ink-2 hover:border-line-strong hover:bg-hover hover:text-ink',
                  )}
                >
                  {item.label}
                </button>
              );
            })}
          </div>
        </div>
        {managedProjects.length === 0 ? (
          <div className="rounded-card border border-line bg-surface px-4 py-3 text-[13px] text-ink-3">
            {projectStatusFilter === 'active'
              ? '还没有开启负责人的活跃专项，可以先建手动分组，需要推进时再一键开启负责人。'
              : '该状态下暂时没有专项。'}
          </div>
        ) : (
          <div className="flex flex-col gap-2.5">
            {managedProjects.map((proj) => (
              <ProjectStripRow
                key={proj.id}
                projectId={proj.id}
                hasPendingQuestion={pendingQuestionProjectIds.has(proj.id)}
              />
            ))}
          </div>
        )}
      </section>

      {/* 第三层：我的在手话题 · 亲自下场中 */}
      <section aria-label="我的在手话题" className="flex flex-col gap-3">
        <div className="flex items-center justify-between">
          <h2 className="m-0 text-[14px] font-semibold text-ink">
            我的在手话题 · 亲自下场中（{deskTopics.length}）
          </h2>
        </div>

        {deskTopics.length === 0 ? (
          <div className="rounded-card border border-line bg-surface px-4 py-3 text-[13px] text-ink-3">
            手头没有打开的话题，点上方「+ 新话题」即可开始。
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {buckets.action.length > 0 ? (
              <div className="flex flex-col gap-2">
                <div className="text-[12px] font-semibold text-warn-ink">
                  待你处理（{buckets.action.length}）
                </div>
                {buckets.action.map((t) => (
                  <DeskTopicRow
                    key={t.id}
                    topicId={t.id}
                    inManualGroup={Boolean(t.project_id && groupIdSet.has(t.project_id))}
                  />
                ))}
              </div>
            ) : null}

            {buckets.running.length > 0 ? (
              <div className="flex flex-col gap-2">
                <div className="text-[12px] font-semibold text-brand-ink">
                  在做（{buckets.running.length}）
                </div>
                {buckets.running.map((t) => (
                  <DeskTopicRow
                    key={t.id}
                    topicId={t.id}
                    inManualGroup={Boolean(t.project_id && groupIdSet.has(t.project_id))}
                  />
                ))}
              </div>
            ) : null}

            {buckets.continue.length > 0 ? (
              <div className="flex flex-col gap-2">
                <div className="text-[12px] font-semibold text-ink-3">
                  待你继续 · 已读不消失（{buckets.continue.length}）
                </div>
                {buckets.continue.map((t) => (
                  <DeskTopicRow
                    key={t.id}
                    topicId={t.id}
                    inManualGroup={Boolean(t.project_id && groupIdSet.has(t.project_id))}
                  />
                ))}
              </div>
            ) : null}
          </div>
        )}

        {/* 近期已结案折叠区 */}
        {closedTopicIds.length > 0 ? (
          <div className="rounded-ctl border border-line bg-surface">
            <button
              type="button"
              aria-expanded={closedOpen}
              onClick={() => setClosedOpen((v) => !v)}
              className="v2-focus flex min-h-9 w-full cursor-pointer items-center gap-2 border-0 bg-transparent px-3.5 py-2 text-left text-[13px] font-medium text-ink-2 hover:bg-hover pointer-coarse:min-h-(--v2-hit)"
            >
              <ChevronRight
                className={cn(
                  'size-4 shrink-0 text-ink-3 transition-transform duration-(--v2-dur-color)',
                  closedOpen && 'rotate-90',
                )}
              />
              <span>近期已结案（{closedTopicIds.length}）</span>
              <span className="text-[11px] font-normal text-ink-3">
                点开预览不顶替当前标签，发一句话自动重开
              </span>
            </button>
            {closedOpen ? (
              <div className="flex flex-col gap-1.5 border-t border-line p-2.5">
                {closedTopicIds.slice(0, closedLimit).map((tid) => (
                  <ClosedTopicRow key={tid} topicId={tid} />
                ))}
                {closedTopicIds.length > closedLimit ? (
                  <Button
                    variant="quiet"
                    size="sm"
                    onClick={() => setClosedLimit((n) => n + CLOSED_PAGE_STEP)}
                  >
                    显示更早 {Math.min(CLOSED_PAGE_STEP, closedTopicIds.length - closedLimit)} 条（共剩余 {closedTopicIds.length - closedLimit} 条）
                  </Button>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}
      </section>

      {/* 第四层：手动分组 · 纯归类 */}
      <section aria-label="手动分组" className="flex flex-col gap-2.5">
        <div className="flex items-center justify-between">
          <h2 className="m-0 text-[14px] font-semibold text-ink">
            手动分组 · 纯归类（{manualGroups.length}）
          </h2>
          <Button variant="quiet" size="sm" onClick={() => setCreateGroupOpen(true)}>
            <FolderPlus className="size-3.5" />
            <span>新建分组</span>
          </Button>
        </div>
        {manualGroups.length === 0 ? (
          <div className="rounded-card border border-line bg-surface px-4 py-3 text-[13px] text-ink-3">
            还没有手动分组，可随时把零散话题收进同一个文件夹。
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            {manualGroups.map((g) => (
              <ManualGroupCard key={g.id} project={g} />
            ))}
          </div>
        )}
      </section>

      <CreateGroupDialog open={createGroupOpen} onOpenChange={setCreateGroupOpen} />
    </div>
  );
}
