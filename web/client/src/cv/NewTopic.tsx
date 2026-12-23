import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowUpLeft, X } from 'lucide-react';
import { BRANCH_LONG_SOURCE_ROUNDS, type SnapshotProject, type SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useCatalogRow, useSettings, useSnapshot, useTurns } from '@client/src/hooks/use-workbench';
import { usePaneLocation, usePaneNavigate } from './PaneContext';
import { Head } from './Shell';
import { RoleAvatar } from './RoleAvatar';
import { summaryTags, useLaunchBox } from './launch';
import { Composer } from './Composer';
import { LaunchNote, LaunchPanel } from './LaunchPanel';
import { BREAK_KEY, SEND_KEY } from './composerText';
import {
  branchOriginLabel,
  branchOriginPath,
  branchOriginWord,
  branchSourceOf,
  canBranchFromKind,
  clearBranchDraft,
  clipBranchExcerpt,
  parseBranchParams,
  readBranchDraft,
  type BranchLaunchContext,
  type BranchSourceHint,
} from './branchContext';
import { repoLabel } from './launchRepos';
import { TopicText } from './TopicChip';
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
    [parsed.fromTopic, parsed.fromSeq, loc.key],
  );
  const sourceTopic: SnapshotTopic | undefined = useMemo(
    () => (parsed.fromTopic ? (snap?.topics ?? []).find((t: SnapshotTopic) => t.key === parsed.fromTopic) : undefined),
    [parsed.fromTopic, snap?.topics],
  );
  const catalogRow = useCatalogRow(parsed.fromTopic);
  // 管家和负责人的对话（kind 才有）：名称、链接和仓库都不看话题记录，后端只带它们自己声明用的仓库
  const knownSource: BranchSourceHint | undefined = sourceTopic
    ? branchSourceOf(sourceTopic)
    : (locState?.branchSource ?? savedDraft?.source);
  const localRepos = knownSource?.repos ?? [];
  const needSourceTurns: boolean = Boolean(parsed.fromTopic && !localRepos.length && !knownSource?.kind);
  const { data: sourceTurns } = useTurns(parsed.fromTopic, needSourceTurns);

  const [picked, setPicked] = useState<string>(parsed.projectKey || sourceTopic?.project_key || '');
  const [userEditedTarget, setUserEditedTarget] = useState<boolean>(false);
  const [dropExcerpt, setDropExcerpt] = useState<boolean>(false);
  const [excerptExpanded, setExcerptExpanded] = useState<boolean>(false);
  const internalNavRef = useRef<boolean>(false);

  // 每次从外部进入 /new（含 KeepAlive 复用下 /new?project=P1 -> /new 或同原话题重开）重置归属与摘录状态；
  // 本页内 pickTarget / clearBranchOrigin 触发的 replace 导航通过 internalNavRef 跳过，不弹回「管家」也不复活已删摘录
  useEffect(() => {
    if (internalNavRef.current) {
      internalNavRef.current = false;
      return;
    }
    setDropExcerpt(false);
    setExcerptExpanded(false);
    setUserEditedTarget(false);
    setPicked(parsed.projectKey || sourceTopic?.project_key || '');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [parsed.fromTopic, parsed.fromSeq, parsed.projectKey, loc.key]);

  // 外部链接带着新的非空 ?project= 跳入时同步；仅在 URL 的 projectKey 真正变化时覆盖，防止切回「管家」异步导航过渡帧弹回原专项
  const prevUrlProjectRef = useRef<string>(parsed.projectKey);
  useEffect(() => {
    if (parsed.projectKey === prevUrlProjectRef.current) return;
    prevUrlProjectRef.current = parsed.projectKey;
    if (parsed.projectKey && parsed.projectKey !== picked) {
      setPicked(parsed.projectKey);
      setUserEditedTarget(false);
    }
  }, [parsed.projectKey, picked]);

  // 快照稍后才补齐 sourceTopic 时，仅在用户从未手工改过且 URL 未显式指定时自动继承原话题分组/专项
  useEffect(() => {
    if (!userEditedTarget && !parsed.projectKey && !picked && sourceTopic?.project_key) {
      setPicked(sourceTopic.project_key);
    }
  }, [userEditedTarget, parsed.projectKey, picked, sourceTopic?.project_key]);

  const launchCatalog = useSettings().data?.data?.launch;
  const supportsProject: boolean = Boolean(launchCatalog?.supports_project);
  const supportsBranch: boolean = canBranchFromKind(launchCatalog, knownSource?.kind ?? 'topic');
  const branchUnsupported: boolean = Boolean(parsed.fromTopic && !supportsBranch);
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
    if (!parsed.fromTopic || dropExcerpt || branchUnsupported) return '';
    return clipBranchExcerpt(locState?.branchExcerpt || savedDraft?.excerpt || '');
  }, [parsed.fromTopic, dropExcerpt, branchUnsupported, locState?.branchExcerpt, savedDraft?.excerpt]);
  const excerptChars: number = useMemo(() => Array.from(rawExcerpt).length, [rawExcerpt]);
  const excerptNeedsToggle: boolean = excerptChars > 80 || rawExcerpt.includes('\n');

  const branchContext: BranchLaunchContext | null = useMemo(() => {
    if (!parsed.fromTopic || !supportsBranch) return null;
    return {
      from_topic: parsed.fromTopic,
      ...(parsed.fromSeq ? { from_seq: parsed.fromSeq } : {}),
      ...(rawExcerpt ? { excerpt: rawExcerpt } : {}),
    };
  }, [parsed.fromTopic, parsed.fromSeq, rawExcerpt, supportsBranch]);

  const box = useLaunchBox(selectedContainer?.key ?? null, branchContext, selectedIsGroup);

  if (!box) {
    return (
      <div style={{ display: 'flex', flexDirection: 'column', flex: 1, minHeight: 0 }}>
        <Head title={parsed.fromTopic ? '另开话题' : '新话题'} back={desktop ? undefined : '/lobby'} />
        <p className="t3" style={{ padding: 24 }}>尚未收到新话题配置，更新 Covey 后即可使用。</p>
      </div>
    );
  }

  const sourceProject: string = knownSource?.kind === 'lead' ? (knownSource.project_key ?? '') : '';
  const sourceHint: BranchSourceHint | null = !parsed.fromTopic
    ? null
    : knownSource?.kind
      ? {
          ...knownSource,
          key: parsed.fromTopic,
          title: (snap?.projects ?? []).find((p: SnapshotProject) => p.key === sourceProject)?.title ?? '',
        }
      : {
          key: parsed.fromTopic,
          number: sourceTopic?.number ?? sourceTurns?.topic?.number ?? locState?.branchSource?.number ?? savedDraft?.source?.number ?? catalogRow?.number ?? null,
          title: sourceTopic?.title || sourceTurns?.topic?.title || locState?.branchSource?.title || savedDraft?.source?.title || catalogRow?.title || '',
        };
  const sourceLabel: string = sourceHint ? branchOriginLabel(sourceHint) : '';
  const inheritedRepos = localRepos.length ? localRepos : (sourceTurns?.topic?.repos ?? []);
  const inheritedReposText: string = inheritedRepos.length ? repoLabel(inheritedRepos) : '';

  const pickTarget = (nextKey: string): void => {
    setUserEditedTarget(true);
    setPicked(nextKey);
    const next = new URLSearchParams(loc.search);
    if (nextKey) next.set('project', nextKey);
    else next.delete('project');
    const qs: string = next.toString();
    const nextSearch: string = qs ? `?${qs}` : '';
    const curSearch: string = loc.search ? `?${new URLSearchParams(loc.search).toString()}` : '';
    if (nextSearch !== curSearch) {
      internalNavRef.current = true;
      void nav(qs ? `/new?${qs}` : '/new', { replace: true, state: loc.state });
    }
  };

  const clearBranchOrigin = (): void => {
    if (parsed.fromTopic) clearBranchDraft(parsed.fromTopic, parsed.fromSeq);
    const next = new URLSearchParams(loc.search);
    next.delete('from');
    next.delete('seq');
    next.delete('excerpt');
    const qs: string = next.toString();
    const nextSearch: string = qs ? `?${qs}` : '';
    const curSearch: string = loc.search ? `?${new URLSearchParams(loc.search).toString()}` : '';
    if (nextSearch !== curSearch) {
      internalNavRef.current = true;
      void nav(qs ? `/new?${qs}` : '/new', { replace: true });
    }
  };

  const fallbackNote: string = picked && !supportsProject && !selectedContainer
    ? '当前 Covey 版本暂不支持开新话题时直接归入专项，将作为管家独立话题创建。'
    : picked && snap && !selectedContainer
      ? '所选分组或专项已结束或不可用，已切换为管家独立话题。'
      : '';

  const backTo: string | undefined = desktop
    ? undefined
    : sourceHint
      ? branchOriginPath(sourceHint)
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
                  to={branchOriginPath(sourceHint)}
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
                  aria-label={`移除${branchOriginWord(sourceHint)}背景`}
                  title="改为普通新话题"
                  data-testid="new-topic-branch-clear"
                >
                  <X size={14} aria-hidden="true" />
                  <span>移除</span>
                </button>
              </div>
              {branchUnsupported ? (
                <div className="lx-from-warn" role="alert" data-testid="new-topic-branch-unsupported">
                  当前 Covey 版本暂不支持从{knownSource?.kind ? sourceLabel : '话题'}带上下文另开，请先升级 Covey；或点击右上角“移除”改为普通新话题。
                </div>
              ) : (
                <div className="lx-from-sub">
                  静默支线只在网页工作台更新，不往飞书大厅发顶层卡 · AI 按需查阅{sourceHint.kind ? `${sourceLabel}最近 ${BRANCH_LONG_SOURCE_ROUNDS} 轮的` : '原话题'}只读记录{parsed.fromSeq ? ' · 从你点的那条接着聊' : ''}
                  {inheritedReposText ? ` · 参考${inheritedReposText}（只读）` : ''}
                </div>
              )}
              {rawExcerpt ? (
                <div className="lx-from-excerpt" data-testid="new-topic-branch-excerpt">
                  <div className="lx-from-excerpt-main">
                    <div className="lx-from-excerpt-meta">
                      <span data-testid="new-topic-branch-excerpt-count">将随首轮带入摘录 · 共 {excerptChars} 字</span>
                      {excerptNeedsToggle ? (
                        <button
                          type="button"
                          className="lx-from-excerpt-more"
                          onClick={() => setExcerptExpanded((v) => !v)}
                          data-testid="new-topic-branch-excerpt-toggle"
                        >
                          {excerptExpanded ? '收起' : '展开全文'}
                        </button>
                      ) : null}
                    </div>
                    <div className={`lx-from-excerpt-tx${excerptExpanded ? ' is-expanded' : ''}`}><TopicText text={rawExcerpt} /></div>
                  </div>
                  <button
                    type="button"
                    className="lx-from-excerpt-x"
                    onClick={() => setDropExcerpt(true)}
                    aria-label="移除摘录"
                    title={`移除该轮摘录（仍保留${branchOriginWord(sourceHint)}背景）`}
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
                  ? '归入该分组'
                  : '归入该专项，新建时不打扰负责人'}
              </div>
            ) : fallbackNote ? (
              <div className="lx-scope-hint warn" role="status">{fallbackNote}</div>
            ) : null}
          </div>
          <div className="lx-newbox">
            <Composer
              topicKey={draftKey}
              maxSeq={0}
              placeholder={branchUnsupported ? '请先升级 Covey，或点击上方“移除”改为普通新话题…' : placeholder}
              launch={box}
              launchOnly
              canSubmit={branchUnsupported ? false : undefined}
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
