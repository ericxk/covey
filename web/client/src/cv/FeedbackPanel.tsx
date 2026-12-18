/** 设置页「我的反馈」子页（/settings/feedback）：与弹窗共用 FeedbackList，筛选状态写入 URL ?filter= */
import React, { useCallback } from 'react';
import { useSearchParams } from 'react-router-dom';
import { MessageSquarePlus } from 'lucide-react';
import { useWebOps } from '@client/src/hooks/use-workbench';
import { Button } from '@/components/ui/button';
import { canDo } from './webOps';
import { FEEDBACK_TAB, type FeedbackListFilter } from './feedback';
import { openFeedbackDialog } from './feedbackDialogState';
import { FeedbackList } from './FeedbackList';
import './feedback.css';

const VALID_FILTERS = new Set<string>(['all', 'open', 'done']);

export const FeedbackPanel: React.FC = () => {
  const [sp, setSp] = useSearchParams();
  const webOps = useWebOps();
  const canSubmit: boolean = canDo(webOps, 'feedback_submit');
  const rawFilter: string = sp.get('filter') ?? 'all';
  const filter: FeedbackListFilter = VALID_FILTERS.has(rawFilter) ? (rawFilter as FeedbackListFilter) : 'all';

  const handleFilterChange = useCallback((next: FeedbackListFilter): void => {
    const updated = new URLSearchParams(sp);
    if (next === 'all') updated.delete('filter');
    else updated.set('filter', next);
    setSp(updated, { replace: true });
  }, [sp, setSp]);

  return (
    <div data-testid="settings-feedback-panel">
      <div className="fb-panel-head">
        <h2 className="st-ph">{FEEDBACK_TAB.label}</h2>
        {canSubmit ? (
          <Button
            type="button"
            variant="brand"
            size="sm"
            data-testid="settings-feedback-new-btn"
            onClick={() => openFeedbackDialog({ tab: 'submit', explicitContext: true })}
          >
            <MessageSquarePlus aria-hidden="true" />
            <span>提交反馈</span>
          </Button>
        ) : null}
      </div>
      <p className="fb-panel-sub">
        提交的反馈会自动附上脱敏诊断摘要并交由管家安排只读排查；状态每次推进都会更新在这里。
      </p>
      <FeedbackList
        active
        filter={filter}
        onFilterChange={handleFilterChange}
        emptyPrimary={false}
        onOpenSubmit={canSubmit ? () => openFeedbackDialog({ tab: 'submit', explicitContext: true }) : undefined}
      />
    </div>
  );
};
