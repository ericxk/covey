/**
 * 统一文档签承载页（WorkTabKind = 'doc'）：
 * - /docs/note/:scope/:targetKey：独立全幅/分屏飞书直连笔记（支持一键收回到右侧全局宽笔记栏）；
 * - /docs/artifact/:topicKey/:jobId/:artifactKey：预留产物文档签路由占位，供后续接入产物内嵌阅读器。
 */
import React, { useMemo } from 'react';
import { Link, Navigate } from 'react-router-dom';
import { ArrowLeft, FileText, PanelRight } from 'lucide-react';
import type { SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { isLeftGroup, topicAllows } from './groups';
import { Head } from './Shell';
import { PaneRedirect, usePaneInSplit, usePaneLocation, usePaneNavigate } from './PaneContext';
import { parseDocRoute, resolveDocDisplayMeta, type DocRouteTarget } from './docRoute';
import { isProjectNoteEnded } from './noteModel';
import { setGlobalNoteRailOpen } from './noteStore';
import { NoteBody } from './NoteBody';

const DocTabPage: React.FC = () => {
  const loc = usePaneLocation();
  const nav = usePaneNavigate();
  const inSplit: boolean = usePaneInSplit();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();

  const route: DocRouteTarget | null = useMemo(() => parseDocRoute(loc.pathname), [loc.pathname]);

  if (!route) {
    return inSplit ? <PaneRedirect to="/" replace /> : <Navigate to="/" replace />;
  }

  if (route.docKind === 'artifact') {
    const topic: SnapshotTopic | undefined = snap?.topics.find((t: SnapshotTopic) => t.key === route.topicKey);
    const backPath: string = `/topics/${encodeURIComponent(route.topicKey)}`;
    const title: string = route.artifactKey || '产物文档';
    return (
      <div className="doc-tab-page" data-testid="doc-artifact-placeholder">
        {!inSplit ? (
          <Head
            title={title}
            back={desktop ? undefined : backPath}
            right={(
              <Link className="btn sm" to={backPath}>
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>{topic?.number ? `返回 T${topic.number}` : '返回原话题'}</span>
              </Link>
            )}
          />
        ) : null}
        <div className="doc-placeholder-body">
          <div className="nr-setup-card">
            <div className="nr-setup-head">
              <FileText strokeWidth={1.6} aria-hidden="true" />
              <span>{title}</span>
            </div>
            <p className="nr-setup-desc">
              产物文档签路由已就绪（任务 {route.jobId}），内嵌产物阅读器将在下一批接入；目前可先返回原话题查看产物清单。
            </p>
            <div className="nr-state-acts">
              <Link className="btn sm pri" to={backPath}>
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>返回原话题</span>
              </Link>
            </div>
          </div>
        </div>
      </div>
    );
  }

  const topic: SnapshotTopic | undefined = route.scope === 'topic'
    ? snap?.topics.find((t: SnapshotTopic) => t.key === route.targetKey)
    : undefined;
  const projectKey: string = route.scope === 'project' ? route.targetKey : (topic?.project_key ?? '');
  const project: SnapshotProject | undefined = projectKey
    ? snap?.projects.find((p: SnapshotProject) => p.key === projectKey)
    : undefined;

  const meta = resolveDocDisplayMeta(route.key, snap);
  const backHref: string = route.scope === 'project'
    ? `/projects/${encodeURIComponent(route.targetKey)}`
    : `/topics/${encodeURIComponent(route.targetKey)}`;

  const topicReadOnly: boolean = route.scope === 'project'
    ? isProjectNoteEnded(project)
    : Boolean(topic && !topicAllows(topic, 'say'));
  const noteReadOnly: boolean = route.scope === 'project'
    ? isProjectNoteEnded(project)
    : isLeftGroup(topic);

  const handleDockToRail = (): void => {
    setGlobalNoteRailOpen(true, {
      scope: route.scope,
      key: route.targetKey,
      ...(route.scope === 'topic' ? { topicKey: route.targetKey, projectKey } : { projectKey: route.targetKey }),
    });
    if (!inSplit) {
      nav(backHref);
    }
  };

  return (
    <div className="doc-tab-page" data-testid="doc-note-page">
      {!inSplit ? (
        <Head
          title={meta.title}
          back={desktop ? undefined : backHref}
          right={desktop ? (
            <>
              <button
                type="button"
                className="btn sm"
                data-testid="doc-dock-to-rail"
                onClick={handleDockToRail}
              >
                <PanelRight strokeWidth={1.6} aria-hidden="true" />
                <span>收回到笔记栏</span>
              </button>
              <Link className="btn sm" to={backHref}>
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>{route.scope === 'project' ? '回到专项' : '回到话题'}</span>
              </Link>
            </>
          ) : undefined}
        />
      ) : null}
      <div className="doc-tab-body">
        <NoteBody
          standalone
          topic={topic}
          topicKey={route.scope === 'topic' ? route.targetKey : ''}
          topicTitle={topic?.title || ''}
          project={project}
          projectKey={projectKey}
          fixedScope={route.scope === 'project' ? 'project' : undefined}
          topicReadOnly={topicReadOnly}
          noteReadOnly={noteReadOnly}
          mobile={!desktop}
          onNavigateTopic={(tk: string) => nav(`/topics/${encodeURIComponent(tk)}`)}
        />
      </div>
    </div>
  );
};

export default DocTabPage;
