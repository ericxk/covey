/**
 * Covey 2.0 聊天框高频提效弹层/贴底抽屉共用视图（桌面 Popover 与手机 Drawer 复用同一套面板）：
 * - ComposerPlusPanel：+ 附件与快捷菜单（图片、文件、@/#// 入口及窄屏快捷入口）；
 * - ComposerTriPanel：@ 引用 | / 指令 | # 产物与变更 三合一快捷面板（支持键盘上下选择与实时筛选）；
 * - ComposerContextPanel：上下文用量环拆解（零假百分比，仅绘真实 5 段细账）与自动压缩说明；
 * - ComposerAutonomyPanel：真实 5 档话题托管模式盾牌（随档位换图标、写清拦截边界、支持真点「先等我」）。
 */
import * as React from 'react';
import {
  AlertCircle,
  AtSign,
  Check,
  ExternalLink,
  FileCode2,
  FileText,
  FolderGit2,
  GitCommitHorizontal,
  Hash,
  Image as ImageIcon,
  Info,
  Loader2,
  Minimize2,
  Paperclip,
  RotateCw,
  Search,
  Shield,
  ShieldAlert,
  ShieldCheck,
  ShieldOff,
  ShieldPlus,
  Slash,
  Terminal,
  X,
} from 'lucide-react';
import type {
  CheckpointEntity,
  TopicEntity,
  TurnEntity,
  TurnStepEntity,
} from '@v2/shared';
import {
  useActiveRunIds,
  useAllTopicIds,
  useProjectIds,
  useTimerIds,
} from '@v2/store';
import { Badge, cn } from '@v2/ui';
import { useEntitiesByIds, useTurnStepsForJobKeys } from '../runtime/storeHooks';
import {
  formatFileSize,
  type ComposerAttachment,
} from './composerAttachments';
import {
  AUTONOMY_MODES,
  buildAtCandidates,
  buildHashCandidates,
  buildSlashCommands,
  formatTokenCount,
  type AtCandidateItem,
  type AutonomyModeKey,
  type ContextUsageView,
  type HashCandidateItem,
  type SlashCommandContext,
  type SlashCommandItem,
  type TopicAutonomyView,
  type TriPanelTab,
} from './composerP1Logic';

/** 根据真实 5 档托管模式渲染差异化盾牌图标（未上报时用中性盾牌）。 */
export function AutonomyShieldIcon({
  mode,
  className = 'size-4',
}: {
  mode: AutonomyModeKey | null;
  className?: string;
}): React.ReactElement {
  switch (mode) {
    case 'manual':
      return <ShieldOff className={className} aria-hidden="true" />;
    case 'light':
      return <ShieldPlus className={className} aria-hidden="true" />;
    case 'standard':
      return <ShieldCheck className={className} aria-hidden="true" />;
    case 'trust':
      return <ShieldAlert className={className} aria-hidden="true" />;
    default:
      return <Shield className={className} aria-hidden="true" />;
  }
}

/** 上下文用量圆环（仅有真实 pct 时才绘制进度弧，绝不画假比例）。 */
export function ContextRingSvg({
  pct,
  tone,
  className = 'size-4',
}: {
  pct: number | null;
  tone: ContextUsageView['tone'];
  className?: string;
}): React.ReactElement {
  const radius = 6.8;
  const circumference = 2 * Math.PI * radius;
  const clamped = pct === null ? 0 : Math.max(0, Math.min(100, pct));
  const strokeDash = (clamped / 100) * circumference;
  const arcColor =
    tone === 'err'
      ? 'text-err'
      : tone === 'warn'
        ? 'text-warn'
        : 'text-brand';

  return (
    <svg
      viewBox="0 0 20 20"
      className={cn(className, 'shrink-0')}
      aria-hidden="true"
    >
      <circle
        cx="10"
        cy="10"
        r={radius}
        fill="none"
        stroke="currentColor"
        strokeOpacity="0.22"
        strokeWidth="2.2"
        strokeDasharray={pct === null ? '2.5 2.5' : undefined}
      />
      {pct !== null && clamped > 0 ? (
        <circle
          cx="10"
          cy="10"
          r={radius}
          fill="none"
          className={arcColor}
          stroke="currentColor"
          strokeWidth="2.2"
          strokeLinecap="round"
          strokeDasharray={`${strokeDash.toFixed(2)} ${circumference.toFixed(2)}`}
          transform="rotate(-90 10 10)"
        />
      ) : null}
    </svg>
  );
}

// ── 1. + 附件与工具菜单 ────────────────────────────────────────────────────────

export interface ComposerPlusPanelProps {
  contextLabel: string;
  autonomyShortLabel: string;
  autonomyMode: AutonomyModeKey | null;
  oldPageUrl?: string | null;
  onPickImage: () => void;
  onPickFile: () => void;
  onOpenTri: (tab: TriPanelTab) => void;
  onOpenContext: () => void;
  onOpenAutonomy: () => void;
}

export function ComposerPlusPanel({
  contextLabel,
  autonomyShortLabel,
  autonomyMode,
  oldPageUrl,
  onPickImage,
  onPickFile,
  onOpenTri,
  onOpenContext,
  onOpenAutonomy,
}: ComposerPlusPanelProps): React.ReactElement {
  return (
    <div data-composer-panel="plus" className="flex flex-col gap-1">
      <div className="flex items-center justify-between gap-2 px-1 pb-1">
        <span className="text-[13px] font-semibold text-ink">添加附件或快捷入口</span>
        <Badge tone="neutral">上限 9 项 · 20 MB</Badge>
      </div>

      <button
        type="button"
        data-plus-action="image"
        onClick={onPickImage}
        className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
      >
        <span className="v2-comp-pop-icon">
          <ImageIcon className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-ink">添加图片或截图…</span>
          <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
            当前直连暂不能随消息发出，预览后可单点移除
          </span>
        </span>
      </button>

      <button
        type="button"
        data-plus-action="file"
        onClick={onPickFile}
        className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
      >
        <span className="v2-comp-pop-icon">
          <Paperclip className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-ink">添加文件或日志…</span>
          <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
            单文件不超过 20 MB；当前直连暂不能随消息发出
          </span>
        </span>
      </button>

      <div className="my-0.5 border-t border-line" />

      <button
        type="button"
        data-plus-action="at"
        onClick={() => onOpenTri('at')}
        className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
      >
        <span className="v2-comp-pop-icon">
          <AtSign className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-ink">引用话题或运行中任务</span>
          <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
            插入已加载话题 T 号、运行中任务或长命令
          </span>
        </span>
        <span className="v2-comp-kbd">@</span>
      </button>

      <button
        type="button"
        data-plus-action="hash"
        onClick={() => onOpenTri('hash')}
        className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
      >
        <span className="v2-comp-pop-icon">
          <Hash className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-ink">引用本话题改动与产物</span>
          <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
            从真实产物、提交或步骤文件生成可移除引用标签
          </span>
        </span>
        <span className="v2-comp-kbd">#</span>
      </button>

      <button
        type="button"
        data-plus-action="slash"
        onClick={() => onOpenTri('slash')}
        className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
      >
        <span className="v2-comp-pop-icon">
          <Slash className="size-4" />
        </span>
        <span className="min-w-0 flex-1">
          <span className="block text-[13px] font-semibold text-ink">唤出快捷指令</span>
          <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
            /effort、/model、/harness、/stop
          </span>
        </span>
        <span className="v2-comp-kbd">/</span>
      </button>

      {/* 手机窄屏在运行有草稿态会收起部分图标钮，这里始终保留直达入口 */}
      <div className="my-0.5 border-t border-line md:hidden" />
      <div className="flex flex-col gap-1 md:hidden">
        <button
          type="button"
          data-plus-action="context"
          onClick={onOpenContext}
          className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
        >
          <span className="v2-comp-pop-icon">
            <Minimize2 className="size-4" />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block text-[13px] font-semibold text-ink">上下文用量</span>
            <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
              查看当前窗口占比与分段细账
            </span>
          </span>
          <Badge tone="neutral">{contextLabel}</Badge>
        </button>

        <button
          type="button"
          data-plus-action="autonomy"
          onClick={onOpenAutonomy}
          className="v2-comp-pop-item v2-focus flex w-full cursor-pointer items-center gap-2.5 rounded-[13px] border border-transparent bg-transparent px-2.5 py-2 text-left transition-colors hover:bg-hover"
        >
          <span className="v2-comp-pop-icon">
            <AutonomyShieldIcon mode={autonomyMode} className="size-4" />
          </span>
          <span className="min-w-0 flex-1">
            <span className="block text-[13px] font-semibold text-ink">托管权限模式</span>
            <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
              查看问题卡自动推进档位与拦截边界
            </span>
          </span>
          <Badge tone="neutral">{autonomyShortLabel}</Badge>
        </button>
      </div>

      {oldPageUrl ? (
        <a
          href={oldPageUrl}
          target="_blank"
          rel="noreferrer"
          className="v2-focus mt-1 flex w-full items-center justify-between gap-2 rounded-[10px] border-t border-line px-2 pt-2 pb-1 text-[12px] text-ink-3 no-underline hover:text-ink pointer-coarse:min-h-(--v2-hit)"
        >
          <span>需要发本地二进制文件附件？去旧页面发送</span>
          <ExternalLink className="size-3.5 shrink-0" />
        </a>
      ) : null}
    </div>
  );
}

// ── 2. @ / # 三合一快捷面板 ───────────────────────────────────────────────────

export interface ComposerTriPanelProps {
  tab: TriPanelTab;
  query: string;
  showSearchInput?: boolean;
  activeIndex: number;
  atItems: readonly AtCandidateItem[];
  slashItems: readonly SlashCommandItem[];
  hashItems: readonly HashCandidateItem[];
  oldPageUrl?: string | null;
  onTabChange: (tab: TriPanelTab) => void;
  onQueryChange?: (next: string) => void;
  onCompositionStart?: () => void;
  onCompositionEnd?: () => void;
  onHoverIndex: (idx: number) => void;
  onSelectAt: (item: AtCandidateItem) => void;
  onSelectSlash: (item: SlashCommandItem) => void;
  onSelectHash: (item: HashCandidateItem) => void;
}

function hashIconFor(kind: HashCandidateItem['kind']): React.ReactElement {
  if (kind === 'commit') return <GitCommitHorizontal className="size-3.5" />;
  if (kind === 'repo') return <FolderGit2 className="size-3.5" />;
  if (kind === 'file') return <FileCode2 className="size-3.5" />;
  return <FileText className="size-3.5" />;
}

export function ComposerTriPanel({
  tab,
  query,
  showSearchInput = false,
  activeIndex,
  atItems,
  slashItems,
  hashItems,
  oldPageUrl,
  onTabChange,
  onQueryChange,
  onCompositionStart,
  onCompositionEnd,
  onHoverIndex,
  onSelectAt,
  onSelectSlash,
  onSelectHash,
}: ComposerTriPanelProps): React.ReactElement {
  const count = tab === 'at' ? atItems.length : tab === 'slash' ? slashItems.length : hashItems.length;

  return (
    <div data-composer-panel="tri" data-tri-tab={tab} className="flex flex-col gap-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          role="tablist"
          aria-label="快捷引用与指令切换"
          className="inline-flex items-center gap-0.5 rounded-full border border-line bg-inset p-0.5"
        >
          {(
            [
              { id: 'at', label: '@ 引用' },
              { id: 'slash', label: '/ 指令' },
              { id: 'hash', label: '# 产物与变更' },
            ] as const
          ).map((t) => {
            const active = tab === t.id;
            return (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={active}
                data-tri-tab-btn={t.id}
                onClick={() => onTabChange(t.id)}
                className={cn(
                  'v2-focus v2-hit h-7 cursor-pointer rounded-full border-0 px-2.5 text-[12px] font-medium transition-colors max-md:min-h-(--v2-hit) pointer-coarse:min-h-(--v2-hit)',
                  active
                    ? 'bg-surface text-ink shadow-hairline'
                    : 'bg-transparent text-ink-3 hover:text-ink',
                )}
              >
                {t.label}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-1.5">
          {!showSearchInput && query ? (
            <Badge tone="brand">筛选：{query}</Badge>
          ) : null}
          <Badge tone="neutral">{count} 项</Badge>
        </div>
      </div>

      {showSearchInput && onQueryChange ? (
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-3 size-3.5 -translate-y-1/2 text-ink-3" />
          <input
            type="text"
            value={query}
            data-tri-search="true"
            onChange={(e) => onQueryChange(e.target.value)}
            onCompositionStart={onCompositionStart}
            onCompositionEnd={onCompositionEnd}
            placeholder={
              tab === 'at'
                ? '筛选话题 T 号、标题或运行中任务…'
                : tab === 'slash'
                  ? '筛选快捷指令…'
                  : '筛选产物、提交或文件路径…'
            }
            className="v2-focus h-8.5 w-full rounded-full border border-line bg-field pr-3 pl-8.5 text-[13px] text-ink outline-none placeholder:text-placeholder pointer-coarse:h-10 pointer-coarse:text-[16px]"
          />
        </div>
      ) : null}

      <div className="flex max-h-[340px] flex-col gap-1 overflow-y-auto max-md:max-h-[46vh]">
        {tab === 'slash' ? (
          slashItems.length === 0 ? (
            <div className="rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
              没有匹配的快捷指令
            </div>
          ) : (
            slashItems.map((item, idx) => (
              <button
                key={item.id}
                type="button"
                disabled={item.disabled}
                data-tri-item={`slash:${item.id}`}
                data-active={idx === activeIndex ? 'true' : 'false'}
                onMouseEnter={() => onHoverIndex(idx)}
                onClick={() => onSelectSlash(item)}
                className={cn(
                  'v2-comp-pop-item v2-focus flex w-full shrink-0 cursor-pointer items-center gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-45',
                  idx === activeIndex
                    ? 'border-line-strong bg-page'
                    : 'border-transparent bg-transparent hover:bg-hover',
                )}
              >
                <span className="v2-comp-pop-icon font-mono text-[12px]">
                  <Terminal className="size-3.5" />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block font-mono text-[13px] font-semibold text-ink">
                    {item.title}
                  </span>
                  <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
                    {item.description}
                  </span>
                </span>
                <Badge tone={item.valueTone}>{item.currentValue}</Badge>
              </button>
            ))
          )
        ) : tab === 'at' ? (
          atItems.length === 0 ? (
            <div className="rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
              {query ? '没有匹配的话题或运行中任务' : '当前尚未加载可引用的话题或运行中任务'}
            </div>
          ) : (
            atItems.map((item, idx) => {
              const showGroup = idx === 0 || atItems[idx - 1].group !== item.group;
              return (
                <React.Fragment key={item.id}>
                  {showGroup ? (
                    <div className="shrink-0 px-2 pt-1.5 pb-0.5 text-[11px] font-medium text-ink-3">
                      {item.group}
                    </div>
                  ) : null}
                  <button
                    type="button"
                    data-tri-item={item.id}
                    data-active={idx === activeIndex ? 'true' : 'false'}
                    onMouseEnter={() => onHoverIndex(idx)}
                    onClick={() => onSelectAt(item)}
                    className={cn(
                      'v2-comp-pop-item v2-focus flex w-full shrink-0 cursor-pointer items-center gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                      idx === activeIndex
                        ? 'border-line-strong bg-page'
                        : 'border-transparent bg-transparent hover:bg-hover',
                    )}
                  >
                    <span className="v2-comp-pop-icon font-mono text-[11px] tabular-nums">
                      {item.badge}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-[13px] font-semibold text-ink">
                        {item.title}
                      </span>
                      <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
                        {item.subtitle}
                      </span>
                    </span>
                    <Badge tone={item.kind === 'run' ? 'brand' : 'neutral'}>{item.tag}</Badge>
                  </button>
                </React.Fragment>
              );
            })
          )
        ) : hashItems.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-ctl border border-line bg-page px-3 py-5 text-center text-[12.5px] text-ink-3">
            <span>
              {query
                ? '没有匹配的产物、提交或文件'
                : '本话题暂未读到可引用的产物、提交记录或步骤文件'}
            </span>
            <span className="text-[11.5px]">
              展开上方任务的执行过程或产出文件后，会自动出现在这里供一键引用
            </span>
            {oldPageUrl ? (
              <a
                href={oldPageUrl}
                target="_blank"
                rel="noreferrer"
                className="v2-focus inline-flex items-center gap-1 rounded-full border border-line bg-surface px-3 py-1 text-[12px] font-medium text-brand-ink no-underline hover:bg-hover"
              >
                <span>去旧页面查看产物</span>
                <ExternalLink className="size-3" />
              </a>
            ) : null}
          </div>
        ) : (
          hashItems.map((item, idx) => {
            const showGroup = idx === 0 || hashItems[idx - 1].group !== item.group;
            return (
              <React.Fragment key={item.id}>
                {showGroup ? (
                  <div className="shrink-0 px-2 pt-1.5 pb-0.5 text-[11px] font-medium text-ink-3">
                    {item.group}
                  </div>
                ) : null}
                <button
                  type="button"
                  data-tri-item={item.id}
                  data-active={idx === activeIndex ? 'true' : 'false'}
                  onMouseEnter={() => onHoverIndex(idx)}
                  onClick={() => onSelectHash(item)}
                  className={cn(
                    'v2-comp-pop-item v2-focus flex w-full shrink-0 cursor-pointer items-center gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                    idx === activeIndex
                      ? 'border-line-strong bg-page'
                      : 'border-transparent bg-transparent hover:bg-hover',
                  )}
                >
                  <span className="v2-comp-pop-icon">{hashIconFor(item.kind)}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-mono text-[12.5px] font-semibold text-ink">
                      {item.title}
                    </span>
                    <span className="mt-0.5 block truncate text-[11.5px] text-ink-3">
                      {item.subtitle}
                    </span>
                  </span>
                  <Badge tone="neutral">{item.tag}</Badge>
                </button>
              </React.Fragment>
            );
          })
        )}
      </div>

      <div className="hidden items-center justify-between border-t border-line px-1 pt-1.5 text-[11px] text-ink-3 md:flex">
        <span>↑↓ 选择 · Enter 确认 · Esc 关闭</span>
        <span>
          {tab === 'hash'
            ? '选中后加入顶部引用标签条'
            : tab === 'at'
              ? '选中后插入正文引用'
              : '选中后打开对应配置或立即执行'}
        </span>
      </div>
    </div>
  );
}


export interface TriPanelKeyboardHandle {
  move: (delta: -1 | 1) => boolean;
  selectActive: () => boolean;
}

export interface ConnectedComposerTriPanelProps {
  topicId: string;
  topic: TopicEntity | null | undefined;
  turns: readonly TurnEntity[];
  topicCheckpoints: readonly CheckpointEntity[];
  turnSteps: readonly TurnStepEntity[];
  slashContext: SlashCommandContext;
  tab: TriPanelTab;
  query: string;
  showSearchInput: boolean;
  oldPageUrl?: string | null;
  keyboardHandleRef: React.MutableRefObject<TriPanelKeyboardHandle | null>;
  onTabChange: (tab: TriPanelTab) => void;
  onQueryChange: (next: string) => void;
  onCompositionStart: () => void;
  onCompositionEnd: () => void;
  onSelectAt: (item: AtCandidateItem) => void;
  onSelectSlash: (item: SlashCommandItem) => void;
  onSelectHash: (item: HashCandidateItem) => void;
}

/**
 * 仅在 @ / # 三合一面板打开时挂载的订阅容器：
 * - 全部话题、专项、运行中任务与长命令订阅全部收口在这里，面板未打开时 TopicPage 与 TopicComposer 零订阅、零重渲染；
 * - `#` 面板严格只消费本话题轮次的 topicCheckpoints，绝不混入别的话题运行中任务检查点。
 */
export function ConnectedComposerTriPanel({
  topicId,
  topic,
  turns,
  topicCheckpoints,
  turnSteps,
  slashContext,
  tab,
  query,
  showSearchInput,
  oldPageUrl,
  keyboardHandleRef,
  onTabChange,
  onQueryChange,
  onCompositionStart,
  onCompositionEnd,
  onSelectAt,
  onSelectSlash,
  onSelectHash,
}: ConnectedComposerTriPanelProps): React.ReactElement {
  const allTopicIds = useAllTopicIds();
  const allTopics = useEntitiesByIds('topic', allTopicIds);
  const projectIds = useProjectIds();
  const allProjects = useEntitiesByIds('project', projectIds);
  const activeRunIds = useActiveRunIds();
  const allActiveRuns = useEntitiesByIds('turn', activeRunIds);
  const timerIds = useTimerIds();
  const allTimers = useEntitiesByIds('timer', timerIds);

  const runJobKeys = React.useMemo(
    () => Array.from(new Set(allActiveRuns.map((r) => r.job_key).filter(Boolean))),
    [allActiveRuns],
  );
  const runCheckpoints = useEntitiesByIds('checkpoint', runJobKeys);

  const currentTopicJobKeys = React.useMemo(
    () => Array.from(new Set(turns.map((t) => t.job_key).filter(Boolean))),
    [turns],
  );
  const storeTopicCheckpoints = useEntitiesByIds(
    'checkpoint',
    currentTopicJobKeys,
    topicCheckpoints.length === 0 && currentTopicJobKeys.length > 0,
  );
  const storeTopicTurnSteps = useTurnStepsForJobKeys(
    currentTopicJobKeys,
    turnSteps.length === 0 && currentTopicJobKeys.length > 0,
  );
  const effectiveTopicCheckpoints =
    topicCheckpoints.length > 0 ? topicCheckpoints : storeTopicCheckpoints;
  const effectiveTopicTurnSteps = turnSteps.length > 0 ? turnSteps : storeTopicTurnSteps;

  const [activeIndex, setActiveIndex] = React.useState(0);

  React.useEffect(() => {
    setActiveIndex(0);
  }, [query, tab]);

  const slashItems = React.useMemo(
    () => buildSlashCommands(slashContext, tab === 'slash' ? query : ''),
    [query, slashContext, tab],
  );

  const atItems = React.useMemo(
    () =>
      buildAtCandidates({
        currentTopicId: topicId,
        topics: allTopics.length > 0 ? allTopics : topic ? [topic] : [],
        activeRuns: allActiveRuns,
        checkpoints: runCheckpoints,
        timers: allTimers,
        projects: allProjects,
        query: tab === 'at' ? query : '',
      }),
    [allActiveRuns, allProjects, allTimers, allTopics, query, runCheckpoints, tab, topic, topicId],
  );

  const hashItems = React.useMemo(
    () =>
      buildHashCandidates({
        topic,
        turns,
        checkpoints: effectiveTopicCheckpoints,
        turnSteps: effectiveTopicTurnSteps,
        query: tab === 'hash' ? query : '',
      }),
    [effectiveTopicCheckpoints, effectiveTopicTurnSteps, query, tab, topic, turns],
  );

  const currentLen =
    tab === 'slash' ? slashItems.length : tab === 'at' ? atItems.length : hashItems.length;
  const safeIdx = currentLen === 0 ? -1 : Math.min(activeIndex, currentLen - 1);

  React.useLayoutEffect(() => {
    keyboardHandleRef.current = {
      move(delta) {
        if (currentLen <= 0) return false;
        setActiveIndex((cur) => (cur + delta + currentLen) % currentLen);
        return true;
      },
      selectActive() {
        if (safeIdx < 0) return false;
        if (tab === 'slash' && slashItems[safeIdx]) {
          onSelectSlash(slashItems[safeIdx]);
          return true;
        }
        if (tab === 'at' && atItems[safeIdx]) {
          onSelectAt(atItems[safeIdx]);
          return true;
        }
        if (tab === 'hash' && hashItems[safeIdx]) {
          onSelectHash(hashItems[safeIdx]);
          return true;
        }
        return false;
      },
    };
    return () => {
      keyboardHandleRef.current = null;
    };
  }, [
    atItems,
    currentLen,
    hashItems,
    keyboardHandleRef,
    onSelectAt,
    onSelectHash,
    onSelectSlash,
    safeIdx,
    slashItems,
    tab,
  ]);

  return (
    <ComposerTriPanel
      tab={tab}
      query={query}
      showSearchInput={showSearchInput}
      activeIndex={safeIdx}
      atItems={atItems}
      slashItems={slashItems}
      hashItems={hashItems}
      oldPageUrl={oldPageUrl}
      onTabChange={onTabChange}
      onQueryChange={onQueryChange}
      onCompositionStart={onCompositionStart}
      onCompositionEnd={onCompositionEnd}
      onHoverIndex={setActiveIndex}
      onSelectAt={onSelectAt}
      onSelectSlash={onSelectSlash}
      onSelectHash={onSelectHash}
    />
  );
}

// ── 3. 上下文用量环面板（零假百分比，诚实说明直连暂不支持发起压缩） ────────────

export interface ComposerContextPanelProps {
  contextView: ContextUsageView;
  oldPageUrl?: string | null;
}

export function ComposerContextPanel({
  contextView,
  oldPageUrl,
}: ComposerContextPanelProps): React.ReactElement {
  return (
    <div data-composer-panel="context" className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-2 px-0.5">
        <span className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-ink">
          <ContextRingSvg pct={contextView.pct} tone={contextView.tone} className="size-4" />
          <span>上下文窗口</span>
        </span>
        <span
          data-context-header-value="true"
          className={cn(
            'font-mono text-[12px] font-medium tabular-nums',
            contextView.tone === 'err'
              ? 'text-err-ink'
              : contextView.tone === 'warn'
                ? 'text-warn-ink'
                : 'text-ink-2',
          )}
        >
          {contextView.headerText}
        </span>
      </div>

      {/* 仅在后端返回真实细账时才画分段条，绝不编造假比例 */}
      {contextView.segments.length > 0 ? (
        <div data-context-breakdown="real" className="flex flex-col gap-2">
          <div className="flex h-2 overflow-hidden rounded-full bg-inset gap-0.5">
            {contextView.segments.map((seg) => (
              <span
                key={seg.key}
                style={{
                  width: `${Math.max(2, seg.pct)}%`,
                  backgroundColor: `var(${seg.colorVar})`,
                }}
                title={`${seg.label}：${formatTokenCount(seg.tokens)} (${seg.pct}%)`}
                className="block h-full"
              />
            ))}
          </div>

          <div className="flex flex-col gap-1">
            {contextView.segments.map((seg) => (
              <div
                key={seg.key}
                className="flex items-center justify-between gap-2 px-0.5 text-[12px]"
              >
                <span className="inline-flex min-w-0 items-center gap-1.5 text-ink-2">
                  <span
                    style={{ backgroundColor: `var(${seg.colorVar})` }}
                    className="size-2 shrink-0 rounded-full"
                    aria-hidden="true"
                  />
                  <span className="truncate">{seg.label}</span>
                </span>
                <span className="shrink-0 font-mono text-[11.5px] text-ink-3 tabular-nums">
                  {formatTokenCount(seg.tokens)} · {seg.pct}%
                </span>
              </div>
            ))}
          </div>

          {contextView.breakdownEstimated ? (
            <div className="text-[11px] text-ink-3">
              分段占比按最近一轮实测上下文归一化估算
            </div>
          ) : null}
        </div>
      ) : contextView.latestUsage ? (
        <div
          data-context-breakdown="usage_only"
          className="flex flex-col gap-1 rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-2"
        >
          <div className="font-medium text-ink">最近一轮 Token 统计</div>
          <div className="flex flex-wrap gap-x-3 gap-y-1 font-mono text-[11.5px] text-ink-3 tabular-nums">
            {typeof contextView.latestUsage.input === 'number' ? (
              <span>输入 {formatTokenCount(contextView.latestUsage.input)}</span>
            ) : null}
            {typeof contextView.latestUsage.output === 'number' ? (
              <span>输出 {formatTokenCount(contextView.latestUsage.output)}</span>
            ) : null}
            {typeof contextView.latestUsage.cache_read === 'number' ? (
              <span>缓存读取 {formatTokenCount(contextView.latestUsage.cache_read)}</span>
            ) : null}
          </div>
          <div className="text-[11px] text-ink-3">直连服务暂未下发分段细账</div>
        </div>
      ) : (
        <div
          data-context-breakdown="unavailable"
          className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page px-3 py-2.5 text-[12px] text-ink-3"
        >
          <div className="flex items-start gap-1.5 text-ink-2">
            <Info className="mt-0.5 size-3.5 shrink-0 text-ink-3" />
            <span>
              直连服务暂未上报本话题的上下文用量与分段细账，不展示估算百分比（本话题已加载{' '}
              <span className="font-mono tabular-nums">{contextView.turnCount}</span> 轮）。
            </span>
          </div>
          {oldPageUrl ? (
            <a
              href={oldPageUrl}
              target="_blank"
              rel="noreferrer"
              className="v2-focus inline-flex items-center gap-1 self-start font-medium text-brand-ink no-underline hover:underline"
            >
              <span>去旧页面查看完整会话用量</span>
              <ExternalLink className="size-3" />
            </a>
          ) : null}
        </div>
      )}

      {contextView.compactions !== null && contextView.compactions > 0 ? (
        <div className="px-0.5 text-[11.5px] text-ink-3">
          本会话已压缩 <span className="font-mono tabular-nums">{contextView.compactions}</span> 次
        </div>
      ) : null}

      {/* 目前没有手动压缩入口，直白说明由 Harness 自动压缩 */}
      <div
        data-context-compact-unsupported="true"
        className="flex items-start gap-1.5 border-t border-line pt-2.5 text-[12px] text-ink-2"
      >
        <Info className="mt-0.5 size-3.5 shrink-0 text-ink-3" />
        <span>快到窗口上限时，Harness 会自己压缩，会话照常接着用；目前没有手动压缩入口。</span>
      </div>
    </div>
  );
}

// ── 4. 托管权限模式盾牌面板 ───────────────────────────────────────────────────

export interface ComposerAutonomyPanelProps {
  view: TopicAutonomyView;
  holdingAuto: boolean;
  oldPageUrl?: string | null;
  onSelectMode: (mode: AutonomyModeKey) => void;
  onResetPreview: () => void;
  onHoldAutoAdvance?: (token: string) => void;
}

export function ComposerAutonomyPanel({
  view,
  holdingAuto,
  oldPageUrl,
  onSelectMode,
  onResetPreview,
  onHoldAutoAdvance,
}: ComposerAutonomyPanelProps): React.ReactElement {
  return (
    <div data-composer-panel="autonomy" className="flex flex-col gap-2.5">
      <div className="flex items-center justify-between gap-2 px-0.5">
        <span className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-ink">
          <AutonomyShieldIcon mode={view.displayMode} className="size-4 text-ink-2" />
          <span>托管权限模式</span>
        </span>
        {view.isPreview && view.spec ? (
          <Badge tone="warn">预览 · {view.spec.shortLabel}</Badge>
        ) : view.source === 'topic' && view.spec ? (
          <Badge tone="ok">当前 · {view.spec.shortLabel}</Badge>
        ) : view.source === 'question' ? (
          <Badge tone="brand">{view.shortLabel}</Badge>
        ) : (
          <Badge tone="neutral">暂未上报</Badge>
        )}
      </div>

      {/* 真实状态摘要 + 如有当前可暂停的自动推进问题卡，提供真实 1 键「先等我」 */}
      <div className="flex flex-col gap-1.5 rounded-ctl border border-line bg-page px-2.5 py-2 text-[12px] text-ink-2">
        <div className="flex items-start gap-1.5">
          <Info className="mt-0.5 size-3.5 shrink-0 text-ink-3" />
          <span className="min-w-0 break-words">{view.statusSummary}</span>
        </div>
        {view.custodyNote ? (
          <div className="flex items-start gap-1.5 text-warn-ink">
            <AlertCircle className="mt-0.5 size-3.5 shrink-0" />
            <span className="min-w-0 break-words">{view.custodyNote}</span>
          </div>
        ) : null}
        {view.holdableQuestion && onHoldAutoAdvance ? (
          <button
            type="button"
            disabled={holdingAuto}
            data-autonomy-hold-now="true"
            onClick={() => onHoldAutoAdvance(view.holdableQuestion!.token)}
            className="v2-focus v2-hit mt-0.5 inline-flex h-8 cursor-pointer items-center justify-center gap-1.5 rounded-ctl border border-warn-line bg-warn-tint px-2.5 text-[12px] font-medium text-warn-ink hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50 max-md:min-h-(--v2-hit) pointer-coarse:min-h-(--v2-hit)"
          >
            {holdingAuto ? (
              <Loader2 className="v2-spin size-3.5" />
            ) : (
              <ShieldOff className="size-3.5" />
            )}
            <span>{holdingAuto ? '正在暂停自动推进…' : '先等我（暂停本卡自动推进）'}</span>
          </button>
        ) : null}
      </div>

      {/* 后端真实 5 档模式卡：写清放行范围与硬拦截边界 */}
      <div className="flex max-h-[280px] flex-col gap-1.5 overflow-y-auto max-md:max-h-[42vh]">
        {AUTONOMY_MODES.map((m) => {
          const isTopicReal = view.source === 'topic' && view.realMode === m.id;
          const isQuestionLevel = view.source === 'question' && view.questionMode === m.id;
          const selected = view.isPreview ? view.displayMode === m.id : isTopicReal;
          return (
            <button
              key={m.id}
              type="button"
              data-autonomy-option={m.id}
              aria-pressed={selected}
              onClick={() => onSelectMode(m.id)}
              className={cn(
                'v2-comp-pop-item v2-focus flex w-full shrink-0 cursor-pointer items-start gap-2.5 rounded-[13px] border px-2.5 py-2 text-left transition-colors',
                selected
                  ? 'border-line-strong bg-page'
                  : 'border-transparent bg-transparent hover:bg-hover',
              )}
            >
              <span
                data-shield-tone={m.tone}
                className="v2-comp-pop-icon mt-0.5"
              >
                <AutonomyShieldIcon mode={m.id} className="size-4" />
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex flex-wrap items-center gap-1.5 text-[13px] font-semibold text-ink">
                  <span>{m.title}</span>
                  {isTopicReal ? <Badge tone="ok">生效中</Badge> : null}
                  {isQuestionLevel ? <Badge tone="brand">本卡按{m.shortLabel}推进</Badge> : null}
                  {selected && view.isPreview ? <Badge tone="warn">预览</Badge> : null}
                </span>
                <span className="mt-0.5 block text-[11.5px] leading-snug text-ink-2">
                  {m.summary}
                </span>
                <span className="mt-1 block text-[11px] leading-snug text-ink-3">
                  拦截边界：{m.blocks}
                </span>
              </span>
              {selected ? <Check className="mt-1 size-4 shrink-0 text-brand-ink" /> : null}
            </button>
          );
        })}
      </div>

      {view.isPreview ? (
        <button
          type="button"
          data-composer-reset-autonomy="true"
          onClick={onResetPreview}
          className="v2-focus self-start cursor-pointer rounded-full border border-line bg-surface px-2.5 py-1 text-[11.5px] font-medium text-ink-2 hover:bg-hover hover:text-ink max-md:min-h-(--v2-hit) pointer-coarse:min-h-(--v2-hit)"
        >
          恢复真实显示
        </button>
      ) : null}

      <div
        data-composer-autonomy-notice="true"
        className="flex items-center justify-between gap-2 rounded-ctl border border-line bg-page px-2.5 py-1.5 text-[11.5px] text-ink-3"
      >
        <span className="inline-flex min-w-0 items-center gap-1.5">
          <Info className="size-3.5 shrink-0 text-ink-3" />
          <span>话题档位改写暂未接直连服务，真正生效请到旧页面改</span>
        </span>
        {oldPageUrl ? (
          <a
            href={oldPageUrl}
            target="_blank"
            rel="noreferrer"
            className="v2-focus inline-flex shrink-0 items-center gap-0.5 font-medium text-brand-ink no-underline hover:underline"
          >
            <span>去旧页面</span>
            <ExternalLink className="size-3" />
          </a>
        ) : null}
      </div>
    </div>
  );
}


// ── 5. 已选附件与引用预览标签条（支持单点 × 移除与失败重传） ───────────────────

export function ComposerAttachmentStrip({
  items,
  oldPageUrl,
  onRemove,
  onRetryFile,
}: {
  items: readonly ComposerAttachment[];
  oldPageUrl?: string | null;
  onRemove: (id: string) => void;
  onRetryFile: (id: string) => void;
}): React.ReactElement | null {
  if (items.length === 0) return null;

  const hasUnsupported = items.some((it) => it.kind === 'file' && it.status === 'unsupported');
  const hasUploadedBlocked = items.some((it) => it.kind === 'file' && it.status === 'uploaded');

  return (
    <div data-composer-attachments="true">
      {hasUnsupported || hasUploadedBlocked ? (
        <div data-composer-upload-hint="true" className="v2-comp-att-hint">
          <span>
            {hasUnsupported
              ? '当前直连服务未开放本地文件上传，请移除本地文件后再发话，或前往旧页面带附件发送。'
              : '文件已传至存储，但当前直连发话接口暂不支持携带本地文件附件，请移除本地文件后再发话，或前往旧页面带附件发送。'}
          </span>
          {oldPageUrl ? (
            <a
              href={oldPageUrl}
              target="_blank"
              rel="noreferrer"
              className="v2-focus inline-flex shrink-0 items-center gap-0.5 font-semibold text-inherit underline"
            >
              <span>去旧页面</span>
              <ExternalLink className="size-3" />
            </a>
          ) : null}
        </div>
      ) : null}

      <div className="v2-comp-att-row" role="list" aria-label="已选附件与引用">
        {items.map((item) => {
          if (item.kind === 'ref') {
            return (
              <span
                key={item.id}
                role="listitem"
                data-attachment-chip={item.id}
                data-attachment-kind="ref"
                data-status="ready"
                title={item.detail ? `${item.label} · ${item.detail}` : item.label}
                className="v2-comp-att-chip"
              >
                <span className="text-brand-ink" aria-hidden="true">
                  {hashIconFor(item.refKind)}
                </span>
                <span className="max-w-[180px] truncate font-mono text-[12px] font-medium">
                  {item.label}
                </span>
                <button
                  type="button"
                  data-attachment-remove={item.id}
                  aria-label={`移除引用 ${item.label}`}
                  title="移除"
                  onClick={() => onRemove(item.id)}
                  className="v2-comp-att-btn v2-focus v2-hit"
                >
                  <X className="size-3.5" />
                </button>
              </span>
            );
          }

          const statusText =
            item.status === 'uploading'
              ? '上传中…'
              : item.status === 'uploaded'
                ? '已暂存 · 发话暂不支持'
                : item.status === 'unsupported'
                  ? '直连暂不支持'
                  : item.error || '上传失败';

          return (
            <span
              key={item.id}
              role="listitem"
              data-attachment-chip={item.id}
              data-attachment-kind="file"
              data-status={item.status}
              title={item.error ? `${item.name}：${item.error}` : `${item.name}（${formatFileSize(item.size)}）`}
              className="v2-comp-att-chip"
            >
              {item.isImage && item.previewUrl ? (
                <img src={item.previewUrl} alt="" className="v2-comp-att-thumb" />
              ) : (
                <span className="text-ink-3" aria-hidden="true">
                  {item.isImage ? <ImageIcon className="size-3.5" /> : <Paperclip className="size-3.5" />}
                </span>
              )}
              <span className="min-w-0">
                <span className="block max-w-[160px] truncate font-medium">{item.name}</span>
                <span className="block font-mono text-[10.5px] opacity-80 tabular-nums">
                  {formatFileSize(item.size)} · {statusText}
                </span>
              </span>
              {item.status === 'uploading' ? (
                <Loader2 className="v2-spin size-3.5 shrink-0 text-brand-ink" aria-hidden="true" />
              ) : null}
              {item.status === 'failed' ? (
                <button
                  type="button"
                  data-attachment-retry={item.id}
                  aria-label={`重传 ${item.name}`}
                  title="重新上传"
                  onClick={() => onRetryFile(item.id)}
                  className="v2-comp-att-btn v2-focus v2-hit"
                >
                  <RotateCw className="size-3" />
                </button>
              ) : null}
              <button
                type="button"
                data-attachment-remove={item.id}
                aria-label={`移除附件 ${item.name}`}
                title="移除"
                onClick={() => onRemove(item.id)}
                className="v2-comp-att-btn v2-focus v2-hit"
              >
                <X className="size-3.5" />
              </button>
            </span>
          );
        })}
      </div>
    </div>
  );
}
