/**
 * 手动分组新建与生命周期管理弹窗（GroupDialogs）：
 * - 新建分组：名称（≤40 字）+ 8 色（44px 触控热区）× 8 线性图标 + 候选话题虚拟化列表（上限 20 个）；
 * - 开启负责人转为专项：静默就绪（推荐）或立即整理，实时订阅活跃专项配额（50/50 满额拦截）；
 * - 解散分组二次确认弹窗：明示不可撤销但保留全部话题与历史对话，防一击即删。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { useVirtualizer } from '@tanstack/react-virtual';
import {
  Bookmark,
  Briefcase,
  Compass,
  Folder,
  Inbox,
  Layers,
  Sparkles,
  Tag,
} from 'lucide-react';
import { toast } from 'sonner';
import { useAllTopicIds, useProjectIds, useStore } from '@v2/store';
import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogFooter,
  Input,
} from '@v2/ui';
import { buildProjectPath } from '../../routeTable';
import { codePointLength } from '../branch/branchLogic';
import { useImeGuard } from '../runtime/sharedHelpers';
import { useEntitiesByIds } from '../runtime/storeHooks';
import { useWorkspace } from '../runtime/WorkspaceContext';
import {
  checkActiveProjectCap,
  GROUP_AVATAR_COLORS,
  GROUP_AVATAR_ICONS,
  GROUP_CREATE_TOPICS_MAX,
  GROUP_TITLE_MAX_CHARS,
  MAX_ACTIVE_PROJECTS,
} from './cockpitLogic';

export function GroupIcon({
  iconKey,
  className = 'size-4',
}: {
  iconKey: string;
  className?: string;
}): React.ReactElement {
  switch (iconKey) {
    case 'layers':
      return <Layers className={className} />;
    case 'bookmark':
      return <Bookmark className={className} />;
    case 'compass':
      return <Compass className={className} />;
    case 'briefcase':
      return <Briefcase className={className} />;
    case 'tag':
      return <Tag className={className} />;
    case 'inbox':
      return <Inbox className={className} />;
    case 'sparkles':
      return <Sparkles className={className} />;
    default:
      return <Folder className={className} />;
  }
}

export function CreateGroupDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const allTopicIds = useAllTopicIds();
  const allTopics = useEntitiesByIds('topic', allTopicIds, open);
  const { engine } = useWorkspace();
  const ime = useImeGuard();
  const listScrollRef = React.useRef<HTMLDivElement | null>(null);

  const [title, setTitle] = React.useState('');
  const [color, setColor] = React.useState<string>(GROUP_AVATAR_COLORS[0]);
  const [iconKey, setIconKey] = React.useState<string>(GROUP_AVATAR_ICONS[0].key);
  const [search, setSearch] = React.useState('');
  const [selectedIds, setSelectedIds] = React.useState<string[]>([]);
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (open) {
      setTitle('');
      setColor(GROUP_AVATAR_COLORS[0]);
      setIconKey(GROUP_AVATAR_ICONS[0].key);
      setSearch('');
      setSelectedIds([]);
    }
  }, [open]);

  const candidateTopics = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    return allTopics
      .filter((t) => !t.project_id)
      .filter((t) => {
        if (!q) return true;
        return (
          t.title.toLowerCase().includes(q) ||
          (t.number !== null && `t${t.number}`.includes(q))
        );
      });
  }, [allTopics, search]);

  const virtualizer = useVirtualizer({
    count: candidateTopics.length,
    getScrollElement: () => listScrollRef.current,
    estimateSize: () => 34,
    overscan: 6,
  });

  // 弹窗首开挂载后在下一帧重新测量滚动容器，防止初始虚拟列表高度停在 0
  React.useEffect(() => {
    if (!open || typeof window === 'undefined') return undefined;
    const raf = window.requestAnimationFrame(() => {
      virtualizer.measure();
    });
    return () => window.cancelAnimationFrame(raf);
  }, [candidateTopics.length, open, virtualizer]);

  const titleLen = codePointLength(title.trim());
  const titleTooLong = titleLen > GROUP_TITLE_MAX_CHARS;
  const atTopicCap = selectedIds.length >= GROUP_CREATE_TOPICS_MAX;

  const toggleTopic = (tid: string): void => {
    setSelectedIds((prev) => {
      if (prev.includes(tid)) return prev.filter((id) => id !== tid);
      if (prev.length >= GROUP_CREATE_TOPICS_MAX) {
        toast.error(`新建分组一次最多装入 ${GROUP_CREATE_TOPICS_MAX} 个话题`);
        return prev;
      }
      return [...prev, tid];
    });
  };

  const handleSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (!title.trim() || titleTooLong || busy) return;
    setBusy(true);
    try {
      const id = await engine.createGroup({
        title,
        avatarColor: color,
        avatarIcon: iconKey,
        topicIds: selectedIds,
      });
      const path = buildProjectPath(id);
      store.openWorkTab({
        id: `project:${id}`,
        path,
        title: title.trim(),
        kind: 'project',
        preview: false,
      });
      onOpenChange(false);
      toast.success(`已新建手动分组「${title.trim()}」`);
      navigate(path);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '新建分组失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !(!next && busy) && onOpenChange(next)}>
      <DialogContent title="新建手动分组" size="md">
        <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between text-[12px]">
              <label htmlFor="v2-group-title" className="font-medium text-ink-2">
                分组名称
              </label>
              <span
                className={cn(
                  'font-mono text-[11px] tabular-nums',
                  titleTooLong ? 'font-semibold text-err-ink' : 'text-ink-3',
                )}
              >
                {titleLen} / {GROUP_TITLE_MAX_CHARS}
              </span>
            </div>
            <Input
              id="v2-group-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              onKeyDown={(e) => {
                ime.guardFormEnter(e);
              }}
              placeholder="例如：本周发布清单、日常巡检"
              aria-invalid={titleTooLong}
            />
            <span className="text-[11px] text-ink-3">
              纯归类分组不启负责人、不额外消耗模型，随时可一键开启负责人转为专项。
            </span>
          </div>

          <div className="flex flex-col gap-2">
            <span className="text-[12px] font-medium text-ink-2">图标与底色</span>
            <div className="flex flex-wrap items-center gap-1.5">
              {GROUP_AVATAR_COLORS.map((hex) => (
                <button
                  key={hex}
                  type="button"
                  aria-label={`选择颜色 ${hex}`}
                  aria-pressed={color === hex}
                  onClick={() => setColor(hex)}
                  className="v2-focus inline-flex size-8 cursor-pointer items-center justify-center rounded-full border-0 bg-transparent p-0 pointer-coarse:size-11"
                >
                  <span
                    className={cn(
                      'size-6 rounded-full border-2 transition-transform',
                      color === hex ? 'scale-110 border-ink' : 'border-transparent',
                    )}
                    style={{ backgroundColor: hex }}
                  />
                </button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {GROUP_AVATAR_ICONS.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  aria-label={item.label}
                  onClick={() => setIconKey(item.key)}
                  className={cn(
                    'v2-focus inline-flex size-8 cursor-pointer items-center justify-center rounded-ctl border transition-colors pointer-coarse:size-11',
                    iconKey === item.key
                      ? 'border-brand-line bg-brand-tint text-brand-ink'
                      : 'border-line bg-page text-ink-2 hover:bg-hover',
                  )}
                >
                  <GroupIcon iconKey={item.key} className="size-4" />
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between text-[12px]">
              <span className="font-medium text-ink-2">可选：立刻装入独立话题</span>
              <span
                className={cn(
                  'font-mono tabular-nums',
                  atTopicCap ? 'font-semibold text-warn-ink' : 'text-ink-3',
                )}
              >
                已选 {selectedIds.length} / {GROUP_CREATE_TOPICS_MAX} 个
              </span>
            </div>
            <Input
              variant="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              onKeyDown={(e) => {
                // 输入法组字中按回车先放行选词，非组字态回车仅筛选绝不触发外层建组提交
                if (ime.isComposing(e)) return;
                if (e.key === 'Enter') {
                  e.preventDefault();
                }
              }}
              placeholder="搜独立话题标题或 T 号…"
            />
            <div
              ref={listScrollRef}
              className="max-h-40 overflow-y-auto rounded-ctl border border-line bg-page p-1.5"
            >
              {candidateTopics.length === 0 ? (
                <div className="p-2 text-center text-[12px] text-ink-3">没有可装入的独立话题</div>
              ) : (
                <div
                  className="relative w-full"
                  style={{ height: `${virtualizer.getTotalSize()}px` }}
                >
                  {virtualizer.getVirtualItems().map((vRow) => {
                    const t = candidateTopics[vRow.index];
                    if (!t) return null;
                    const checked = selectedIds.includes(t.id);
                    const disabled = !checked && atTopicCap;
                    return (
                      <label
                        key={t.id}
                        style={{ transform: `translateY(${vRow.start}px)` }}
                        className={cn(
                          'absolute top-0 left-0 flex h-[34px] w-full items-center gap-2 rounded-[6px] px-2 text-[12px]',
                          disabled
                            ? 'cursor-not-allowed opacity-50'
                            : 'cursor-pointer hover:bg-hover',
                        )}
                      >
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={disabled}
                          onChange={() => toggleTopic(t.id)}
                        />
                        {t.number ? (
                          <span className="font-mono text-[11px] text-brand-ink">T{t.number}</span>
                        ) : null}
                        <span className="min-w-0 flex-1 truncate text-ink">{t.title}</span>
                      </label>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          <DialogFooter>
            <Button type="button" variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              type="submit"
              variant="brand"
              disabled={busy || !title.trim() || titleTooLong}
            >
              创建分组
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function UpgradeGroupDialog({
  projectId,
  title,
  open,
  onOpenChange,
}: {
  projectId: string;
  title: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): React.ReactElement {
  const { engine } = useWorkspace();
  const projectIds = useProjectIds();
  const projects = useEntitiesByIds('project', projectIds, open);
  const [mode, setMode] = React.useState<'silent' | 'tidy_now'>('silent');
  const [busy, setBusy] = React.useState(false);

  const cap = React.useMemo(
    () => checkActiveProjectCap(projects, projectId),
    [projectId, projects],
  );
  const atCap = !cap.ok;

  const handleUpgrade = async (): Promise<void> => {
    if (atCap || busy) return;
    setBusy(true);
    try {
      await engine.upgradeGroupToProject(projectId, mode);
      onOpenChange(false);
      toast.success(`已为「${title}」开启负责人`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '开启负责人失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !(!next && busy) && onOpenChange(next)}>
      <DialogContent title="开启负责人，转为专项" size="sm">
        <div className="flex flex-col gap-3">
          {atCap ? (
            <div className="rounded-ctl border border-err-line bg-err-tint p-3 text-[12px] text-err-ink">
              当前活跃专项已达上限（{cap.activeCount}/{MAX_ACTIVE_PROJECTS}），请先收起或降为分组后再开启。
            </div>
          ) : (
            <p className="m-0 text-[13px] text-ink-2">
              开启后，负责人会围绕「{title}」跟进目标检查表、自动汇总进展并在需要你拍板时提请确认（当前活跃专项 {cap.activeCount}/{MAX_ACTIVE_PROJECTS}）。
            </p>
          )}

          <label className="flex cursor-pointer items-start gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]">
            <input
              type="radio"
              name="v2-upgrade-mode"
              checked={mode === 'silent'}
              onChange={() => setMode('silent')}
              className="mt-0.5"
            />
            <span>
              <span className="font-semibold text-ink">静默就绪（推荐）</span>
              <span className="mt-0.5 block text-ink-3">开启时不消耗模型，等你下一次发话或派活时再开始动作。</span>
            </span>
          </label>

          <label className="flex cursor-pointer items-start gap-2 rounded-ctl border border-line bg-page p-2.5 text-[12px]">
            <input
              type="radio"
              name="v2-upgrade-mode"
              checked={mode === 'tidy_now'}
              onChange={() => setMode('tidy_now')}
              className="mt-0.5"
            />
            <span>
              <span className="font-semibold text-ink">开启后立即整理组内话题</span>
              <span className="mt-0.5 block text-ink-3">由负责人立刻读取组内话题并生成首版项目简报。</span>
            </span>
          </label>

          <DialogFooter>
            <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button variant="brand" disabled={atCap || busy} onClick={() => void handleUpgrade()}>
              开启负责人
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
}

/** 解散手动分组二次确认弹窗：明示不可撤销但完整保留组内所有话题与历史对话。 */
export function DissolveGroupDialog({
  title,
  topicCount,
  open,
  busy,
  onOpenChange,
  onConfirm,
}: {
  title: string;
  topicCount: number;
  open: boolean;
  busy: boolean;
  onOpenChange: (open: boolean) => void;
  onConfirm: () => void;
}): React.ReactElement {
  return (
    <Dialog open={open} onOpenChange={(next) => !(!next && busy) && onOpenChange(next)}>
      <DialogContent title="确认解散手动分组" size="sm">
        <div data-dissolve-group-dialog="true" className="flex flex-col gap-3">
          <p className="m-0 text-[13px] leading-relaxed text-ink-2">
            即将解散分组「<strong className="font-semibold text-ink">{title}</strong>」。
            解散后无法撤销，但组内全部 {topicCount} 个话题与历史对话都会完整保留为独立话题，不会删除任何记录。
          </p>
          <DialogFooter>
            <Button variant="secondary" disabled={busy} onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button
              variant="danger"
              disabled={busy}
              data-confirm-dissolve-group="true"
              onClick={onConfirm}
            >
              {busy ? '解散中…' : '确认解散'}
            </Button>
          </DialogFooter>
        </div>
      </DialogContent>
    </Dialog>
  );
}
