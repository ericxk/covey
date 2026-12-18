/**
 * 插件面板独立分屏文档签承载页（/docs/panel/:topicKey/:pluginId/:panelId）：
 * - 供桌面右侧栏点击「新窗格分屏展开」后在多窗格舞台中独立并排查看；
 * - 顶栏提供深链标签（点击复制 `?panel=<pluginId>:<panelId>`）与「收回到右侧栏」一键停靠回 GlobalNoteRail。
 */
import React, { useEffect, useMemo } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowLeft, PanelRight } from 'lucide-react';
import { toast } from 'sonner';
import type { SnapshotResponse, SnapshotTopic } from '@shared/api.interface';
import { openQuestionsByTopicOf, useSnapshot, useSnapshotLive } from '@client/src/hooks/use-workbench';
import { copyText } from '@client/src/lib/clipboard';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { panelDocKey } from './docRoute';
import { topicAllows } from './groups';
import { setGlobalNoteRailOpen } from './noteStore';
import { usePaneId } from './PaneContext';
import { formatPanelKey, resolveTopicPanels } from './panelModel';
import { setActivePanelForTopic } from './panelStore';
import { SandboxPanelHost } from './SandboxPanelHost';
import { Head } from './Shell';
import { closePaneTab, focusedPaneOf, paneTargetPath, setWorkTabTitle } from './splitLayout';
import { tabId } from './workTabs';
import { selectTopicView } from './topicSelectors';
import './panel.css';

export interface PanelDocViewProps {
  topicKey: string;
  pluginId: string;
  panelId: string;
  inSplit: boolean;
  desktop: boolean;
}

export const PanelDocView: React.FC<PanelDocViewProps> = ({
  topicKey,
  pluginId,
  panelId,
  inSplit,
  desktop,
}) => {
  const topNav = useNavigate();
  const paneId: string = usePaneId();
  const paneActive: boolean = usePaneActive();
  const { data: snap } = useSnapshot();
  const snapLive: boolean = useSnapshotLive();
  const docKey: string = panelDocKey(topicKey, pluginId, panelId);

  const topic: SnapshotTopic | undefined = useMemo(
    () => snap?.topics.find((t: SnapshotTopic) => t.key === topicKey),
    [snap?.topics, topicKey],
  );
  const panelRef = useMemo(
    () => resolveTopicPanels(topic).find((r) => r.plugin_id === pluginId && r.panel_id === panelId),
    [topic, pluginId, panelId],
  );
  const panelTitle: string = panelRef?.title || panelId;
  const pendingQuestion: boolean = useMemo(() => {
    if (!snap) return false;
    const asks = openQuestionsByTopicOf((snap as SnapshotResponse).questions).get(topicKey);
    return Boolean(asks && asks.length > 0);
  }, [snap, topicKey]);
  const topicRunning: boolean = useMemo(() => {
    if (!topic) return false;
    return selectTopicView(topic, { live: snapLive }).doing;
  }, [topic, snapLive]);
  const readOnly: boolean = Boolean(topic && !topicAllows(topic, 'say'));
  const backHref = `/topics/${encodeURIComponent(topicKey)}`;
  const deepLinkText = `?panel=${formatPanelKey(pluginId, panelId)}`;

  useEffect(() => {
    setWorkTabTitle({ type: 'doc', key: docKey }, panelTitle);
  }, [docKey, panelTitle]);

  const handleDockToRail = (): void => {
    setActivePanelForTopic(topicKey, { pluginId, panelId });
    setGlobalNoteRailOpen(
      true,
      { scope: 'topic', key: topicKey, topicKey, projectKey: topic?.project_key },
      'panel',
    );
    const next = closePaneTab(tabId({ type: 'doc', key: docKey }), paneId);
    if (inSplit) {
      void topNav(paneTargetPath(focusedPaneOf(next).target), { replace: true });
      return;
    }
    void topNav(`${backHref}${deepLinkText}`, { replace: true });
  };

  const handleCopyDeepLink = (): void => {
    const origin = typeof window !== 'undefined' ? window.location.origin : '';
    void copyText(`${origin}${backHref}${deepLinkText}`, { readonly: true }).then((ok: boolean) => {
      if (ok) toast.success('已复制面板深链');
      else toast.error('没复制上，请手动复制地址');
    });
  };

  return (
    <div className="pa-doc-page" data-testid="doc-panel-page">
      {!inSplit ? (
        <Head
          title={panelTitle}
          back={desktop ? undefined : backHref}
          right={desktop ? (
            <>
              <button
                type="button"
                className="pa-doc-deeplink"
                title={`点击复制深链 ${deepLinkText}`}
                onClick={handleCopyDeepLink}
              >
                {deepLinkText}
              </button>
              <button
                type="button"
                className="btn sm"
                data-testid="panel-dock-to-rail"
                onClick={handleDockToRail}
              >
                <PanelRight strokeWidth={1.6} aria-hidden="true" />
                <span>收回到右侧栏</span>
              </button>
              <Link className="btn sm" to={backHref}>
                <ArrowLeft strokeWidth={1.6} aria-hidden="true" />
                <span>回到话题</span>
              </Link>
            </>
          ) : undefined}
        />
      ) : (
        <div className="pa-doc-split-bar" data-testid="panel-split-bar">
          <button
            type="button"
            className="pa-doc-deeplink"
            title={`点击复制深链 ${deepLinkText}`}
            onClick={handleCopyDeepLink}
          >
            {deepLinkText}
          </button>
          <button
            type="button"
            className="btn sm"
            data-testid="panel-dock-to-rail"
            onClick={handleDockToRail}
          >
            <PanelRight strokeWidth={1.6} aria-hidden="true" />
            <span>收回到右侧栏</span>
          </button>
        </div>
      )}
      <div className="pa-doc-body">
        <SandboxPanelHost
          key={topicKey}
          topicKey={topicKey}
          topic={topic}
          layout="split"
          readOnly={readOnly}
          topicRunning={topicRunning}
          pendingQuestion={pendingQuestion}
          fixedPanel={{ pluginId, panelId }}
          visible={paneActive}
          paused={!paneActive}
        />
      </div>
    </div>
  );
};
