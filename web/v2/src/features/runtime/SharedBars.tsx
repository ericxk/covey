/**
 * 三角色共享顶底栏组件：
 * - FailoverBar：备用模型接管横幅 + 一键切回原模型；
 * - ModelConfigBar：统一底部配置栏（分块排版，折行绝不在行首出现孤立前导点）；
 * - SessionChip：上下文水位胶囊，点击打开统一运行监视抽屉；
 * - NewTopicDialog：全站统一“+ 新话题”创建弹窗。
 */
import * as React from 'react';
import { useNavigate } from 'react-router-dom';
import { Activity, AlertTriangle, Plus, RotateCcw, SlidersHorizontal } from 'lucide-react';
import { toast } from 'sonner';
import { useProjectIds, useStore } from '@v2/store';
import {
  Badge,
  Button,
  cn,
  Dialog,
  DialogContent,
  DialogFooter,
  Input,
} from '@v2/ui';
import { buildTopicPath } from '../../routeTable';
import { useWorkspace, useWorkspaceVersion } from './WorkspaceContext';

const SCOPE_LABELS: Record<string, string> = {
  global: '全局主配置',
  follow_global: '跟随全局',
  project_override: '本专项单设',
  topic_override: '本话题单设',
};

export function FailoverBar({ scopeKey }: { scopeKey: string }): React.ReactElement | null {
  useWorkspaceVersion();
  const { engine } = useWorkspace();
  const health = engine.getSessionHealth(scopeKey);
  const [busy, setBusy] = React.useState(false);

  if (!health.failover?.active) return null;
  const fo = health.failover;

  const handleRevert = async (): Promise<void> => {
    setBusy(true);
    try {
      await engine.revertFailover(scopeKey);
      toast.success(`已切回原模型 ${fo.fromModel}`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '切回原模型失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="status"
      data-failover-bar={scopeKey}
      className="flex flex-wrap items-center justify-between gap-2.5 rounded-ctl border border-warn-line bg-warn-tint px-3.5 py-2.5 text-[13px] text-warn-ink"
    >
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
        <AlertTriangle className="size-4 shrink-0" />
        <span className="font-semibold">已切到备用模型</span>
        <Badge tone="warn">{fo.scope}</Badge>
        <span className="text-[12px] text-ink-2">
          {fo.fromModel} → {fo.toModel}（{fo.reason}）
        </span>
      </div>
      <Button variant="secondary" size="sm" disabled={busy} onClick={() => void handleRevert()}>
        <RotateCcw className="size-3.5" />
        <span>切回原模型</span>
      </Button>
    </div>
  );
}

export function ModelConfigBar({
  scopeKey,
  className,
}: {
  scopeKey: string;
  className?: string;
}): React.ReactElement {
  useWorkspaceVersion();
  const { engine } = useWorkspace();
  const health = engine.getSessionHealth(scopeKey);
  const [busy, setBusy] = React.useState(false);
  const isOverridden =
    health.configScope === 'project_override' || health.configScope === 'topic_override';

  const handleRestore = async (): Promise<void> => {
    setBusy(true);
    try {
      await engine.restoreFollowGlobalConfig(scopeKey);
      toast.success('已恢复跟随全局主配置');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '恢复跟随失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-model-config-bar={scopeKey}
      className={cn(
        'flex flex-wrap items-center justify-between gap-2 rounded-ctl border border-line bg-page px-3 py-2 text-[12px] text-ink-2',
        className,
      )}
    >
      {/* 严格分块排版，绝不拼接子项前导点“· ”以防折行后行首悬空 */}
      <div className="v2-meta-row min-w-0 flex-1">
        <span className="inline-flex items-center gap-1.5 font-medium text-ink">
          <SlidersHorizontal className="size-3.5 shrink-0 text-ink-3" />
          <span>{health.harness}</span>
        </span>
        <span className="rounded-[4px] bg-inset px-1.5 py-0.5 text-ink-2">{health.provider}</span>
        <span className="font-medium text-ink">{health.model}</span>
        <span className="rounded-[4px] bg-inset px-1.5 py-0.5 font-mono text-[11px] text-ink-3">
          {health.thinking}
        </span>
        {health.compactThreshold ? (
          <span className="rounded-[4px] bg-inset px-1.5 py-0.5 text-ink-3">
            {health.compactThreshold}
          </span>
        ) : null}
        <Badge tone={isOverridden ? 'brand' : 'neutral'}>
          {SCOPE_LABELS[health.configScope] ?? '跟随全局'}
        </Badge>
        {health.runMode ? <Badge tone="neutral">{health.runMode}</Badge> : null}
      </div>

      {isOverridden ? (
        <Button variant="quiet" size="sm" disabled={busy} onClick={() => void handleRestore()}>
          恢复跟随
        </Button>
      ) : null}
    </div>
  );
}

export function SessionChip({
  scopeKey,
  targetId,
}: {
  scopeKey: string;
  targetId: string;
}): React.ReactElement {
  useWorkspaceVersion();
  const store = useStore();
  const { engine } = useWorkspace();
  const health = engine.getSessionHealth(scopeKey);
  const tone =
    health.contextPct >= 80 ? 'err' : health.contextPct >= 65 ? 'warn' : 'brand';

  return (
    <button
      type="button"
      onClick={() =>
        store.openRightRail('runtime', targetId, {
          title: '运行监视',
          meta: { scopeKey },
        })
      }
      className="v2-focus inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full border border-line bg-surface px-2.5 text-[12px] font-medium text-ink-2 transition-colors hover:border-line-strong hover:bg-hover hover:text-ink pointer-coarse:min-h-(--v2-hit)"
      title={`上下文已用 ${health.usedTokensLabel} / ${health.maxTokensLabel}，点此打开运行监视`}
    >
      <Activity
        className={cn(
          'size-3.5 shrink-0',
          tone === 'err' ? 'text-err-ink' : tone === 'warn' ? 'text-warn-ink' : 'text-brand-ink',
        )}
      />
      <span className="font-mono tabular-nums text-ink">{health.contextPct}%</span>
    </button>
  );
}

export function NewTopicButton({
  projectId = null,
  variant = 'brand',
  size = 'sm',
}: {
  projectId?: string | null;
  variant?: 'brand' | 'secondary' | 'quiet';
  size?: 'sm' | 'md';
}): React.ReactElement {
  const { openNewTopicDialog } = useWorkspace();
  return (
    <Button
      variant={variant}
      size={size}
      data-new-topic-btn="true"
      onClick={() => openNewTopicDialog(projectId)}
    >
      <Plus className="size-3.5" />
      <span>新话题</span>
    </Button>
  );
}

export function NewTopicDialog(): React.ReactElement {
  const store = useStore();
  const navigate = useNavigate();
  const projectIds = useProjectIds();
  const { engine, newTopicOpen, newTopicProjectId, closeNewTopicDialog } = useWorkspace();
  const [title, setTitle] = React.useState('');
  const [prompt, setPrompt] = React.useState('');
  const [projectId, setProjectId] = React.useState<string>('');
  const [busy, setBusy] = React.useState(false);

  React.useEffect(() => {
    if (newTopicOpen) {
      setTitle('');
      setPrompt('');
      setProjectId(newTopicProjectId ?? '');
    }
  }, [newTopicOpen, newTopicProjectId]);

  const handleCreate = async (e: React.FormEvent): Promise<void> => {
    e.preventDefault();
    if (!title.trim() && !prompt.trim()) return;
    setBusy(true);
    try {
      const topicId = await engine.launchTopic({
        title: title.trim() || prompt.trim().slice(0, 28),
        prompt: prompt.trim(),
        projectId: projectId || null,
      });
      const topic = store.getEntity('topic', topicId);
      const path = buildTopicPath(topicId);
      store.openWorkTab({
        id: `topic:${topicId}`,
        path,
        title: topic?.title || '新话题',
        kind: 'topic',
        preview: false,
        topicNumber: topic?.number ?? null,
      });
      closeNewTopicDialog();
      toast.success('已开启新话题');
      navigate(path);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '开启新话题失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog open={newTopicOpen} onOpenChange={(open) => !open && closeNewTopicDialog()}>
      <DialogContent title="+ 新话题" size="md">
        <form onSubmit={(e) => void handleCreate(e)} className="flex flex-col gap-3.5">
          <div className="flex flex-col gap-1.5">
            <label htmlFor="v2-new-topic-title" className="text-[12px] font-medium text-ink-2">
              话题标题
            </label>
            <Input
              id="v2-new-topic-title"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="一句话写清要办的事"
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="v2-new-topic-project" className="text-[12px] font-medium text-ink-2">
              归属专项或分组（可选）
            </label>
            <select
              id="v2-new-topic-project"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
              className="v2-focus h-(--v2-ctl-md) w-full rounded-ctl border border-line bg-field px-3 text-[14px] text-ink outline-none pointer-coarse:h-(--v2-hit) pointer-coarse:text-[16px]"
            >
              <option value="">独立话题（不归入专项）</option>
              {projectIds.map((pid) => {
                const proj = store.getEntity('project', pid);
                if (!proj) return null;
                return (
                  <option key={pid} value={pid}>
                    {proj.title}（{proj.mode === 'group' ? '手动分组' : '专项'}）
                  </option>
                );
              })}
            </select>
          </div>

          <div className="flex flex-col gap-1.5">
            <label htmlFor="v2-new-topic-prompt" className="text-[12px] font-medium text-ink-2">
              第一句说明（可选，留空先建空白话题）
            </label>
            <textarea
              id="v2-new-topic-prompt"
              rows={3}
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              placeholder="说明目标、背景或要核查的文件…"
              className="v2-focus w-full resize-y rounded-ctl border border-line bg-field p-3 text-[14px] text-ink outline-none placeholder:text-placeholder pointer-coarse:text-[16px]"
            />
          </div>

          <DialogFooter>
            <Button type="button" variant="secondary" onClick={closeNewTopicDialog}>
              取消
            </Button>
            <Button
              type="submit"
              variant="brand"
              disabled={busy || (!title.trim() && !prompt.trim())}
            >
              开启话题
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
