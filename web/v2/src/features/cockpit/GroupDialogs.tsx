/**
 * 手动分组新建与生命周期管理弹窗（GroupDialogs）：
 * - 新建分组：名称 + 8 色 × 8 线性图标 + 全量话题勾选（无 6 条上限）；
 * - 升级为专项：静默就绪（推荐）或立即梳理，内置 50/50 活跃专项满额拦截；
 * - 降级为分组：不放 7 天撤销条，随时可一键开启负责人升回；
 * - 解散分组：绝不删除任何对话，话题安全退回独立话题。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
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
import { useAllTopicIds, useStore } from '@v2/store';
import {
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogFooter,
  Input,
} from '@v2/ui';
import { buildProjectPath } from '../../routeTable';
import { MAX_ACTIVE_PROJECTS } from '../runtime/mockWorkspace';
import { useWorkspace } from '../runtime/WorkspaceContext';
import { GROUP_AVATAR_COLORS, GROUP_AVATAR_ICONS } from './cockpitLogic';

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
  const { engine } = useWorkspace();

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
    return allTopicIds
      .map((id) => store.getEntity('topic', id))
      .filter((t): t is NonNullable<typeof t> => Boolean(t && !t.project_id))
      .filter((t) => {
        if (!q) return true;
        return (
          t.title.toLowerCase().includes(q) ||
          (t.number !== null && `t${t.number}`.includes(q))
        );
      });
  }, [allTopicIds, search, store]);

  const toggleTopic = (tid: string): void => {
    setSelectedIds((prev) =>
      prev.includes(tid) ? prev.filter((id) => id !== tid) : [...prev, tid],
    );
  };

  const handleSubmit = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (!title.trim() || busy) return;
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
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="新建手动分组" size="md">
        <form onSubmit={(e) => void handleSubmit(e)} className="flex flex-col gap-4">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="v2-group-title" className="text-[12px] font-medium text-ink-2">
              分组名称
            </label>
            <Input
              id="v2-group-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：本周发布清单、日常巡检"
            />
            <span className="text-[11px] text-ink-3">
              纯归类分组不启负责人、零额外模型消耗，随时可一键开启负责人升级为专项。
            </span>
          </div>

          <div className="flex flex-col gap-2">
            <span className="text-[12px] font-medium text-ink-2">图标与底色</span>
            <div className="flex flex-wrap items-center gap-2">
              {GROUP_AVATAR_COLORS.map((hex) => (
                <button
                  key={hex}
                  type="button"
                  aria-label={`选择颜色 ${hex}`}
                  onClick={() => setColor(hex)}
                  className={cn(
                    'v2-focus size-6 cursor-pointer rounded-full border-2 transition-transform',
                    color === hex ? 'scale-110 border-ink' : 'border-transparent',
                  )}
                  style={{ backgroundColor: hex }}
                />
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
              <span className="font-mono text-ink-3 tabular-nums">已选 {selectedIds.length} 个</span>
            </div>
            <Input
              variant="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜独立话题标题或 T 号…"
            />
            <div className="max-h-40 overflow-y-auto rounded-ctl border border-line bg-page p-1.5">
              {candidateTopics.length === 0 ? (
                <div className="p-2 text-center text-[12px] text-ink-3">没有可装入的独立话题</div>
              ) : (
                candidateTopics.map((t) => {
                  const checked = selectedIds.includes(t.id);
                  return (
                    <label
                      key={t.id}
                      className="flex cursor-pointer items-center gap-2 rounded-[6px] px-2 py-1.5 text-[12px] hover:bg-hover"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleTopic(t.id)}
                      />
                      {t.number ? (
                        <span className="font-mono text-[11px] text-brand-ink">T{t.number}</span>
                      ) : null}
                      <span className="min-w-0 flex-1 truncate text-ink">{t.title}</span>
                    </label>
                  );
                })
              )}
            </div>
          </div>

          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
              取消
            </Button>
            <Button type="submit" variant="brand" disabled={busy || !title.trim()}>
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
  const [mode, setMode] = React.useState<'silent' | 'tidy_now'>('silent');
  const [busy, setBusy] = React.useState(false);
  const activeCount = engine.countActiveProjects();
  const atCap = activeCount >= MAX_ACTIVE_PROJECTS;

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
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent title="开启负责人，升级为专项" size="sm">
        <div className="flex flex-col gap-3">
          {atCap ? (
            <div className="rounded-ctl border border-err-line bg-err-tint p-3 text-[12px] text-err-ink">
              当前活跃专项已达上限（{activeCount}/{MAX_ACTIVE_PROJECTS}），请先收起或降级已有专项后再开启。
            </div>
          ) : (
            <p className="m-0 text-[13px] text-ink-2">
              开启后，负责人会围绕「{title}」跟进目标检查表、自动汇总进展并在需要你拍板时提请确认（当前活跃专项 {activeCount}/{MAX_ACTIVE_PROJECTS}）。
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
              <span className="mt-0.5 block text-ink-3">零启动模型消耗，等你下一次发话或派活时再开始动作。</span>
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
              <span className="font-semibold text-ink">开启后立即梳理组内话题</span>
              <span className="mt-0.5 block text-ink-3">由负责人立刻读取组内话题并生成首版项目简报。</span>
            </span>
          </label>

          <DialogFooter>
            <Button variant="secondary" onClick={() => onOpenChange(false)}>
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
