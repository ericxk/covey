/**
 * 全局一键反馈弹层：电脑用 Base UI Dialog，手机用底部 Sheet。
 * - 自动从当前聚焦窗格解析 topic_key / label / 最近失败轮 job_id（若调用方已显式传入则优先采用）
 * - 支持在「提交反馈」与「我的反馈」间原位切换，旧服务端 404 自动隐藏「我的反馈」页签
 */
import React, { useEffect, useMemo, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { ExternalLink, X } from 'lucide-react';
import type { TurnsResponse } from '@shared/api.interface';
import { turnsKey, useFeedback, useSnapshot, useWebOps } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { Button, IconButton } from '@/components/ui/button';
import { Segmented } from '@/components/ui/tabs';
import { Sheet } from './m/Sheet';
import { readTopicHint } from './archiveFetchState';
import { lastAgent } from './topicText';
import { isFailedTurn } from './topicSelectors';
import {
  focusedPaneOf,
  parsePaneTarget,
  usePaneLayout,
  useSplitViewport,
  visiblePanesOf,
  type PaneTarget,
} from './splitLayout';
import { feedbackListVisible, parsePositiveJobId } from './feedback';
import {
  closeFeedbackDialog,
  setFeedbackDialogBusy,
  setFeedbackDialogTab,
  useFeedbackDialogState,
  type FeedbackDialogSnapshot,
  type FeedbackDialogTab,
} from './feedbackDialogState';
import { FeedbackForm } from './FeedbackForm';
import { FeedbackList } from './FeedbackList';
import './feedback.css';

function useActiveTopicContext(desktop: boolean): { topicKey: string; topicLabel: string; jobId?: number } {
  const loc = useLocation();
  const split = usePaneLayout();
  const { viewportWidth } = useSplitViewport();
  const { data: snap } = useSnapshot();
  const qc = useQueryClient();

  const paneTarget: PaneTarget | null = useMemo(() => {
    if (desktop && visiblePanesOf(split, viewportWidth).length > 1) {
      return focusedPaneOf(split).target;
    }
    return parsePaneTarget(loc.pathname, loc.search, loc.hash);
  }, [desktop, split, viewportWidth, loc.pathname, loc.search, loc.hash]);

  return useMemo(() => {
    let topicKey = '';
    let topicLabel = '';
    if (paneTarget?.kind === 'topic') {
      topicKey = paneTarget.key;
      const t = snap?.topics.find((x) => x.key === topicKey);
      if (t) topicLabel = t.number ? `T${t.number} ${t.title}` : t.title;
      else topicLabel = readTopicHint(topicKey)?.title || topicKey;
    } else if (paneTarget?.kind === 'butler') {
      topicKey = snap?.butler_key ?? '';
      topicLabel = '管家';
    } else if (paneTarget?.kind === 'project') {
      const p = snap?.projects.find((x) => x.key === paneTarget.key);
      topicKey = p?.lead_topic_key ?? '';
      topicLabel = p ? `${p.title} · 负责人` : '';
    }
    if (!topicKey) return { topicKey: '', topicLabel: '' };

    // 优先从当前话题已加载轮次取最近一轮失败的 job_id，没加载则回退快照里的 latest_job_id
    let jobId: number | undefined;
    const cachedTurns = qc.getQueryData<TurnsResponse>(turnsKey(topicKey));
    const latest = cachedTurns?.turns ? lastAgent(cachedTurns.turns) : undefined;
    if (latest && (isFailedTurn(latest.status) || Boolean(latest.failure))) {
      jobId = parsePositiveJobId(latest.job_id);
    }
    if (!jobId) {
      const t = snap?.topics.find((x) => x.key === topicKey);
      if (t && !t.running && (isFailedTurn(t.latest_status) || Boolean(t.latest_failure))) {
        jobId = parsePositiveJobId(t.latest_job_id);
      }
    }
    return { topicKey, topicLabel, jobId };
  }, [paneTarget, snap, qc]);
}

const FeedbackDialogInner: React.FC<{ dlg: FeedbackDialogSnapshot }> = ({ dlg }) => {
  const desktop: boolean = useIsDesktop();
  const nav = useNavigate();
  const webOps = useWebOps();
  const { data: snap } = useSnapshot();
  const fbQ = useFeedback(true, true);
  const autoCtx = useActiveTopicContext(desktop);
  const [highlightId, setHighlightId] = useState<string | undefined>(undefined);

  useEffect(() => {
    setHighlightId(undefined);
  }, [dlg.seq]);

  const submitting: boolean = dlg.busy;
  const listAvailable: boolean = feedbackListVisible(webOps, fbQ.data);
  const activeTab: FeedbackDialogTab = dlg.tab === 'list' && listAvailable ? 'list' : 'submit';
  const serverData = fbQ.data?.supported ? fbQ.data.response?.data ?? null : null;
  const totalCount: number = serverData?.total ?? 0;

  // 若调用方只传了 topicKey 没传 topicLabel，尝试从快照补上 T 号与标题
  const resolved = useMemo(() => {
    const key: string = dlg.explicitContext ? dlg.topicKey : (dlg.topicKey || autoCtx.topicKey);
    let label: string = dlg.explicitContext ? dlg.topicLabel : (dlg.topicLabel || autoCtx.topicLabel);
    if (key && !label) {
      const t = snap?.topics.find((x) => x.key === key);
      if (t) label = t.kind === 'butler' ? '管家' : (t.number ? `T${t.number} ${t.title}` : t.title);
      else label = readTopicHint(key)?.title || key;
    }
    const jobId: number | undefined = dlg.explicitContext ? dlg.jobId : (dlg.jobId ?? autoCtx.jobId);
    return { topicKey: key, topicLabel: label, jobId };
  }, [dlg, autoCtx, snap?.topics]);

  const tabItems = useMemo(() => [
    { value: 'submit' as const, label: '提交反馈', disabled: submitting && activeTab !== 'submit' },
    {
      value: 'list' as const,
      label: totalCount > 0 ? `我的反馈 (${totalCount})` : '我的反馈',
      disabled: submitting && activeTab !== 'list',
    },
  ], [totalCount, submitting, activeTab]);

  // 表单常驻挂载、按页签隐藏：切去「我的反馈」再切回不丢描述、分类与打码截图草稿
  const bodyNode = (
    <>
      <div className="fb-tab-pane" hidden={activeTab !== 'submit'} data-testid="feedback-tab-submit">
        <FeedbackForm
          key={dlg.seq}
          initialTopicKey={resolved.topicKey}
          initialTopicLabel={resolved.topicLabel}
          initialJobId={resolved.jobId}
          initialCategory={dlg.category}
          serverData={serverData}
          listAvailable={listAvailable}
          onSubmittingChange={setFeedbackDialogBusy}
          onViewList={(id) => {
            setHighlightId(id);
            setFeedbackDialogTab('list');
          }}
          onClose={closeFeedbackDialog}
        />
      </div>
      {activeTab === 'list' ? (
        <div className="fb-tab-pane" data-testid="feedback-tab-list">
          <FeedbackList
            active
            highlightId={highlightId}
            onOpenSubmit={() => setFeedbackDialogTab('submit')}
            onNavigateTopic={closeFeedbackDialog}
          />
        </div>
      ) : null}
    </>
  );

  if (!desktop) {
    return (
      <Sheet
        open
        onClose={closeFeedbackDialog}
        closeOnEscape={!submitting}
        closeOnRouteChange={!submitting}
        dismissible={!submitting}
        title="反馈问题"
      >
        {listAvailable ? (
          <div className="fb-sheet-bar">
            <Segmented
              size="sm"
              label="切换提交或查看反馈"
              value={activeTab}
              onValueChange={setFeedbackDialogTab}
              items={tabItems}
            />
          </div>
        ) : null}
        {bodyNode}
      </Sheet>
    );
  }

  return (
    <Dialog
      open
      disablePointerDismissal={submitting}
      onOpenChange={(next, details) => {
        if (!next && submitting) {
          details.cancel();
          return;
        }
        if (!next) closeFeedbackDialog();
      }}
    >
      <DialogContent
        title="反馈问题"
        size="lg"
        noPadding
        hideHeader
        data-testid="feedback-dialog"
      >
        <div className="fb-dlg-box">
          <div className="fb-dlg-head">
            <div className="fb-dlg-head-l">
              <h2 className="fb-dlg-title">反馈问题</h2>
              {listAvailable ? (
                <Segmented
                  size="sm"
                  label="切换提交或查看反馈"
                  value={activeTab}
                  onValueChange={setFeedbackDialogTab}
                  items={tabItems}
                />
              ) : null}
            </div>
            <div className="fb-dlg-head-r">
              {activeTab === 'list' && listAvailable ? (
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  data-testid="feedback-open-settings"
                  disabled={submitting}
                  onClick={() => {
                    if (submitting) return;
                    closeFeedbackDialog();
                    void nav('/settings/feedback');
                  }}
                >
                  <span>设置页打开</span>
                  <ExternalLink aria-hidden="true" />
                </Button>
              ) : null}
              <IconButton
                label="关闭"
                size="sm"
                data-testid="feedback-dialog-close"
                disabled={submitting}
                onClick={closeFeedbackDialog}
              >
                <X />
              </IconButton>
            </div>
          </div>
          <div className="fb-dlg-body">{bodyNode}</div>
        </div>
      </DialogContent>
    </Dialog>
  );
};

export const FeedbackDialog: React.FC = () => {
  const dlg = useFeedbackDialogState();
  if (!dlg.open) return null;
  return <FeedbackDialogInner dlg={dlg} />;
};
