import React, { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpLeft, X } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useCatalogRow, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { Head } from './Shell';
import { RoleAvatar } from './RoleAvatar';
import { summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { BREAK_KEY, SEND_KEY } from './composerText';
import {
  branchOriginLabel,
  clearBranchDraft,
  clipBranchExcerpt,
  parseBranchParams,
  readBranchDraft,
  type BranchLaunchContext,
  type BranchSourceHint,
} from './branchContext';
import { repoLabel } from './launchRepos';
import './launch.css';

/** 新话题草稿页：从侧栏 + 或任意话题「带上下文另开话题 / 另开话题聊」进入，支持继承原话题分组或专项归属（不叫醒负责人）与换模型。 */
const DRAFT_KEY = '__new_topic__';

interface BranchLocState {
  branchExcerpt?: string;
  branchSource?: BranchSourceHint;
}

const NewTopicPage: React.FC = () => {
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const loc = usePaneLocation();
  const nav = usePaneNavigate();
  const parsed = useMemo(() => parseBranchParams(loc.search), [loc.search]);
  const locState = (loc.state && typeof loc.state === 'object' ? loc.state : null) as BranchLocState | null;
  const savedDraft = useMemo(
    () => readBranchDraft(parsed.fromTopic, parsed.fromSeq),
    [parsed.fromTopic, parsed.fromSeq],
  );
  const sourceTopic: SnapshotTopic | undefined = useMemo(
    () => (parsed.fromTopic ? (snap?.topics ?? []).find((t: SnapshotTopic) => t.key === parsed.fromTopic) : undefined),
    [parsed.fromTopic, snap?.topics],
  );
  const catalogRow = useCatalogRow(parsed.fromTopic);

  const [picked, setPicked] = useState<string>(parsed.projectKey || sourceTopic?.project_key || '');
  const [userEditedTarget, setUserEditedTarget] = useState<boolean>(false);
  const [dropExcerpt, setDropExcerpt] = useState<boolean>(false);

  // URL 切换来源话题或指定专项时同步归属并重置摘录移除态
  useEffect(() => {
    setPicked(parsed.projectKey || sourceTopic?.project_key || '');
    setUserEditedTarget(false);
    setDropExcerpt(false);
  }, [parsed.projectKey, parsed.fromTopic, parsed.fromSeq]);

  // 快照稍后才补齐 sourceTopic 时，若用户未手工改过归属且 URL 未显式指定，则自动继承原话题分组/专项
  useEffect(() => {
    if (!userEditedTarget && !parsed.projectKey && sourceTopic?.project_key) {
      setPicked(sourceTopic.project_key);
    }
  }, [userEditedTarget, parsed.projectKey, sourceTopic?.project_key]);

  const supportsProject: boolean = Boolean(useSettings().data?.data?.launch?.supports_project);
  const availableContainers: SnapshotProject[] = useMemo(
    () => (snap?.projects ?? []).filter((p: SnapshotProject) => {
      if (p.status === '做完' || p.status === '已取消') return false;
      return supportsProject || p.mode === 'group';
    }),
    [snap?.projects, supportsProject],
  );
  const selectedContainer: SnapshotProject | undefined = useMemo(
    () => (picked ? availableContainers.find((p: SnapshotProject) => p.key === picked) : undefined),
    [picked, availableContainers],
  );
  const selectedIsGroup: boolean = selectedContainer?.mode === 'group';

  const rawExcerpt: string = useMemo(() => {
    if (!parsed.fromTopic || dropExcerpt) return '';
    return clipBranchExcerpt(parsed.excerptParam || locState?.branchExcerpt || savedDraft?.excerpt || '');
  }, [parsed.fromTopic, parsed.excerptParam, locState?.branchExcerpt, savedDraft?.excerpt, dropExcerpt]);

  const branchContext: BranchLaunchContext | null = useMemo(() => {
    if (!parsed.fromTopic) return null;
    return {
      from_topic: parsed.fromTopic,
      ...(parsed.fromSeq ? { from_seq: parsed.fromSeq } : {}),
      ...(rawExcerpt ? { excerpt: rawExcerpt } : {}),
    };
  }, [parsed.fromTopic, parsed.fromSeq, rawExcerpt]);

  const box = useLaunchBox(selectedContainer?.key ?? null, branchContext, selectedIsGroup);

  if (!box) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title={parsed.fromTopic ? '另开话题' : '新话题'} back={desktop ? undefined : '/lobby'} />
        <p className="t3" style={{ padding: 24 }}>尚未收到新话题配置，更新 Covey 后即可使用。</p>
      </div>
    );
  }

  const sourceHint: BranchSourceHint | null = parsed.fromTopic
    ? {
        key: parsed.fromTopic,
        number: sourceTopic?.number ?? locState?.branchSource?.number ?? savedDraft?.source?.number ?? catalogRow?.number ?? null,
        title: sourceTopic?.title || locState?.branchSource?.title || savedDraft?.source?.title || catalogRow?.title || '',
      }
    : null;
  const sourceLabel: string = sourceHint ? branchOriginLabel(sourceHint) : '';
  const inheritedRepos = sourceTopic?.repos?.length
    ? sourceTopic.repos
    : (locState?.branchSource?.repos ?? savedDraft?.source?.repos ?? []);
  const inheritedReposText: string = inheritedRepos.length ? repoLabel(inheritedRepos) : '';

  const pickTarget = (nextKey: string): void => {
    setUserEditedTarget(true);
    setPicked(nextKey);
    const next = new URLSearchParams(loc.search);
    if (nextKey) next.set('project', nextKey);
    else next.delete('project');
    const qs: string = next.toString();
    void nav(qs ? `/new?${qs}` : '/new', { replace: true, state: loc.state });
  };

  const clearBranchOrigin = (): void => {
    if (parsed.fromTopic) clearBranchDraft(parsed.fromTopic, parsed.fromSeq);
    const next = new URLSearchParams(loc.search);
    next.delete('from');
    next.delete('seq');
    next.delete('excerpt');
    const qs: string = next.toString();
    void nav(qs ? `/new?${qs}` : '/new', { replace: true });
  };

  const fallbackNote: string = picked && !supportsProject && !selectedContainer
    ? '当前 Covey 版本暂不支持开新话题时直接归入专项，将作为管家独立话题创建。'
    : picked && snap && !selectedContainer
      ? '所选分组或专项已结束或不可用，已切换为管家独立话题。'
      : '';

  const backTo: string | undefined = desktop
    ? undefined
    : parsed.fromTopic
      ? `/topics/${encodeURIComponent(parsed.fromTopic)}`
      : selectedContainer
        ? `/projects/${encodeURIComponent(selectedContainer.key)}`
        : '/lobby';

  const headTitle: string = parsed.fromTopic ? (desktop ? '带上下文另开话题' : '另开话题') : '新话题';
  const headSub: string = selectedContainer
    ? `${selectedIsGroup ? '归属分组' : '归属专项'} · ${selectedContainer.title}`
    : '归属 · 管家（独立话题）';

  const draftKey: string = parsed.fromTopic ? `__branch__:${parsed.fromTopic}` : DRAFT_KEY;
  const placeholder: string = parsed.fromTopic
    ? `基于 ${sourceLabel}，写下你想单独聊的问题…`
    : selectedContainer
      ? `在「${selectedContainer.title}」下描述要做的事…`
      : '描述要做的事…';

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
      <Head title={headTitle} sub={headSub} back={backTo} />
      <div className="lx-page">
        <div className="lx-page-in">
          {sourceHint ? (
            <div className="lx-from-card" data-testid="new-topic-branch-bar">
              <div className="lx-from-head">
                <Link
                  to={`/topics/${encodeURIComponent(sourceHint.key)}`}
                  className="lx-from-link"
                  data-testid="new-topic-branch-origin"
                >
                  <ArrowUpLeft size={14} aria-hidden="true" />
                  <span className="lx-from-title">
                    将带上 {sourceLabel}{sourceHint.title ? `「${sourceHint.title}」` : ' '}的背景
                  </span>
                </Link>
                <button
                  type="button"
                  className="lx-from-clear"
                  onClick={clearBranchOrigin}
                  aria-label="移除原话题背景"
                  title="改为普通新话题"
                  data-testid="new-topic-branch-clear"
                >
                  <X size={14} aria-hidden="true" />
                  <span>移除</span>
                </button>
              </div>
              <div className="lx-from-sub">
                AI 按需查阅原话题只读记录，不影响原话题{parsed.fromSeq ? ` · 承接第 ${parsed.fromSeq} 轮` : ''}
                {inheritedReposText ? ` · 参考${inheritedReposText}（只读）` : ''}
              </div>
              {rawExcerpt ? (
                <div className="lx-from-excerpt" data-testid="new-topic-branch-excerpt">
                  <div className="lx-from-excerpt-tx">{rawExcerpt}</div>
                  <button
                    type="button"
                    className="lx-from-excerpt-x"
                    onClick={() => setDropExcerpt(true)}
                    aria-label="移除摘录"
                    title="移除该轮摘录（仍保留原话题背景）"
                  >
                    <X size={12} aria-hidden="true" />
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
          <div className="lx-scope-card" data-testid="new-topic-scope-bar">
            <div className="lx-scope-row">
              <span className="lx-scope-lbl">归属</span>
              <span className="lx-scope-av">
                <RoleAvatar name={selectedContainer ? selectedContainer.avatar : 'butler'} size={20} />
              </span>
              {availableContainers.length > 0 ? (
                <select
                  className="lx-scope-sel"
                  aria-label="选择新话题归属"
                  data-testid="new-topic-target"
                  value={selectedContainer?.key ?? ''}
                  onChange={(e: React.ChangeEvent<HTMLSelectElement>) => pickTarget(e.target.value)}
                >
                  <option value="">管家（独立话题）</option>
                  {availableContainers.map((p: SnapshotProject) => (
                    <option key={p.key} value={p.key}>
                      {p.mode === 'group' ? `${p.title}（分组）` : p.title}
                    </option>
                  ))}
                </select>
              ) : (
                <span className="lx-scope-static" data-testid="new-topic-target-static">管家（独立话题）</span>
              )}
            </div>
            {selectedContainer ? (
              <div className="lx-scope-hint" data-testid="new-topic-project-hint">
                {selectedIsGroup
                  ? '归入该分组管理，不配负责人'
                  : '第一轮自动带入该专项的目标、规矩与记忆，默认不叫醒负责人'}
              </div>
            ) : fallbackNote ? (
              <div className="lx-scope-hint warn" role="status">{fallbackNote}</div>
            ) : null}
          </div>
          <div className="lx-newbox">
            <Composer
              topicKey={draftKey}
              maxSeq={0}
              placeholder={placeholder}
              launch={box}
              launchOnly
              sendLabel={parsed.fromTopic ? '另开话题' : '开始任务'}
              extra={summaryTags(box.data, box.sel).join(' · ')}
              hint={`${SEND_KEY} ${parsed.fromTopic ? '另开话题' : '开始任务'} · ${BREAK_KEY} 换行 · 支持粘贴图片或拖入文件`}
            />
          </div>
          <div style={{ marginTop: 8 }}>
            <LaunchNote box={box} />
          </div>
          <LaunchPanel box={box} className="flat lx-cfg" />
        </div>
      </div>
    </div>
  );
};
export default NewTopicPage;
