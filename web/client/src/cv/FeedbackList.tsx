/**
 * 「我的反馈」列表（共享于设置页 /settings/feedback 与反馈弹窗页签）：
 * - 读取 GET /api/feedback（弱 ETag），处理 404 不支持、null 空态、网络错与正常态
 * - 展示状态徽标、分类、描述、转交状态、结论、来源/排查话题直达链接与 history 状态时间线
 */
import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertCircle, ArrowUpRight, ChevronDown, ChevronRight, Info, RefreshCw } from 'lucide-react';
import type { FeedbackItem } from '@shared/api.interface';
import { useFeedback, useSnapshot } from '@client/src/hooks/use-workbench';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { Button } from '@/components/ui/button';
import { Segmented } from '@/components/ui/tabs';
import { shortWhen } from './format';
import { topicPath } from './topicsList';
import { rememberTopicHint } from './archiveFetchState';
import { preloadRoute } from './pages';
import { focusedPaneOf, openTargetInGroup, openWorkTabPermanent, paneTargetPath, parsePaneTarget, targetToWorkTab } from './splitLayout';
import {
  FEEDBACK_CATEGORY_WORDS,
  FEEDBACK_HANDED_NOTE,
  FEEDBACK_STATE_WORDS,
  FEEDBACK_VIA_WORDS,
  feedbackStateTone,
  filterFeedbackItems,
  type FeedbackListFilter,
} from './feedback';
import './feedback.css';

export interface FeedbackListProps {
  /** 是否允许开启轮询（弹层打开或位于设置页时传 true） */
  active?: boolean;
  /** 高亮并默认展开时间线的反馈编号（如刚提交的 F12） */
  highlightId?: string;
  /** 筛选受控值（设置页可同步到 URL ?filter=） */
  filter?: FeedbackListFilter;
  onFilterChange?: (next: FeedbackListFilter) => void;
  /** 点击“提交反馈”空态引导时的回调 */
  onOpenSubmit?: () => void;
  /** 空态按钮是否用主按钮样式（页面右上角已有主按钮时传 false，保证一屏最多一个主按钮） */
  emptyPrimary?: boolean;
  /** 跳转话题前关闭弹层（位于弹窗/抽屉内时传入） */
  onNavigateTopic?: () => void;
}

const FILTER_ITEMS: readonly { value: FeedbackListFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'open', label: '处理中' },
  { value: 'done', label: '已结束' },
];

const useDelayedLoading = (loading: boolean, ms = 200): boolean => {
  const [shown, setShown] = useState<boolean>(false);
  useEffect(() => {
    if (!loading) {
      setShown(false);
      return undefined;
    }
    const id = window.setTimeout(() => setShown(true), ms);
    return () => window.clearTimeout(id);
  }, [loading, ms]);
  return shown;
};

const FeedbackCard: React.FC<{
  item: FeedbackItem;
  highlighted: boolean;
  defaultOpenHistory: boolean;
  onJump: (key: string, label: string) => void;
}> = ({ item, highlighted, defaultOpenHistory, onJump }) => {
  const [histOpen, setHistOpen] = useState<boolean>(defaultOpenHistory);
  useEffect(() => {
    if (defaultOpenHistory) setHistOpen(true);
  }, [defaultOpenHistory]);

  const tone = feedbackStateTone(item.state);
  const stateLabel: string = item.state_words || FEEDBACK_STATE_WORDS[item.state] || item.state;
  const catLabel: string = item.category_words || FEEDBACK_CATEGORY_WORDS[item.category] || item.category;
  const viaLabel: string = FEEDBACK_VIA_WORDS[item.via] || '网页';
  const handedNote: string = item.handed && item.handed !== 'sent' ? (FEEDBACK_HANDED_NOTE[item.handed] ?? '') : '';
  const whenSec: number = item.updated_at || item.created_at;
  const whenText: string = whenSec > 0 ? shortWhen(whenSec) : '';

  // 排查链接去重，避免同一话题重复展示
  const linkedTopics = useMemo(() => {
    const seen = new Set<string>();
    const out: { key: string; label: string }[] = [];
    for (const lk of item.links ?? []) {
      if (!lk.key || seen.has(lk.key)) continue;
      seen.add(lk.key);
      out.push({ key: lk.key, label: lk.label || (lk.key.length > 8 ? `${lk.key.slice(0, 8)}…` : lk.key) });
    }
    return out;
  }, [item.links]);

  const history = item.history ?? [];

  return (
    <article className={`fb-item${highlighted ? ' is-hi' : ''}`} data-testid={`feedback-item-${item.id}`}>
      <div className="fb-item-head">
        <span className="fb-id short">{item.id}</span>
        <span className={`fb-st-badge short tone-${tone}`} data-testid={`feedback-state-${item.id}`}>
          <span className="fb-st-dot" aria-hidden="true" />
          <span>{stateLabel}</span>
        </span>
        <span className="fb-cat-tag short">{catLabel}</span>
        <span className="fb-via-tag short">
          {viaLabel}
          {item.images > 0 ? ` · ${item.images} 张截图` : ''}
        </span>
        {whenText ? <span className="fb-when short">{whenText}</span> : null}
      </div>

      {item.text ? (
        <p className="fb-item-text">{item.text}</p>
      ) : (
        <p className="fb-item-text is-empty">（未填写补充描述，已附话题脱敏诊断）</p>
      )}

      {handedNote ? <div className="fb-handed" role="status">{handedNote}</div> : null}

      {item.conclusion ? (
        <div className="fb-conclusion" data-testid={`feedback-conclusion-${item.id}`}>
          <span className="fb-conclusion-k">{item.state === 'wontfix' ? '不修原因' : '排查结论'}</span>
          <p className="fb-conclusion-v">{item.conclusion}</p>
        </div>
      ) : null}

      {item.topic || linkedTopics.length > 0 ? (
        <div className="fb-links">
          {item.topic ? (
            <>
              <span className="fb-links-lbl">来源</span>
              <button
                type="button"
                className="fb-topic-pill short"
                data-testid={`feedback-origin-${item.id}`}
                onClick={() => onJump(item.topic!.key, item.topic!.label || item.topic!.key)}
              >
                <span>
                  {item.topic.label || '话题'}
                  {item.job_id > 0 ? ` #${item.job_id}` : ''}
                </span>
                <ArrowUpRight aria-hidden="true" />
              </button>
            </>
          ) : null}
          {linkedTopics.length > 0 ? (
            <>
              <span className="fb-links-lbl">排查话题</span>
              {linkedTopics.map((lk) => (
                <button
                  key={lk.key}
                  type="button"
                  className="fb-topic-pill short"
                  data-testid={`feedback-link-${item.id}-${lk.label}`}
                  onClick={() => onJump(lk.key, lk.label)}
                >
                  <span>{lk.label}</span>
                  <ArrowUpRight aria-hidden="true" />
                </button>
              ))}
            </>
          ) : null}
        </div>
      ) : null}

      {history.length > 0 ? (
        <>
          <button
            type="button"
            className="fb-hist-toggle"
            aria-expanded={histOpen}
            data-testid={`feedback-hist-toggle-${item.id}`}
            onClick={() => setHistOpen((v) => !v)}
          >
            {histOpen ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
            <span>状态时间线（{history.length} 步）</span>
          </button>
          {histOpen ? (
            <ol className="fb-hist-list" data-testid={`feedback-hist-${item.id}`}>
              {history.map((step, idx) => {
                const isLatest: boolean = idx === history.length - 1;
                const stepWhen: string = step.at > 0 ? shortWhen(step.at) : '';
                return (
                  <li key={`${step.state}-${step.at}-${idx}`} className={`fb-hist-step${isLatest ? ' is-latest' : ''}`}>
                    <span className="fb-hist-dot" aria-hidden="true" />
                    <div className="fb-hist-top">
                      <span className="fb-hist-word">{step.words || FEEDBACK_STATE_WORDS[step.state] || step.state}</span>
                      {stepWhen ? <span className="fb-hist-at">{stepWhen}</span> : null}
                    </div>
                    {step.note ? <p className="fb-hist-note">{step.note}</p> : null}
                  </li>
                );
              })}
            </ol>
          ) : null}
        </>
      ) : null}
    </article>
  );
};

export const FeedbackList: React.FC<FeedbackListProps> = ({
  active = true,
  highlightId,
  filter: controlledFilter,
  onFilterChange,
  onOpenSubmit,
  emptyPrimary = true,
  onNavigateTopic,
}) => {
  const nav = useNavigate();
  const desktop: boolean = useIsDesktop();
  const { data: snap } = useSnapshot();
  const q = useFeedback(true, active);
  const [innerFilter, setInnerFilter] = useState<FeedbackListFilter>('all');
  const filter: FeedbackListFilter = controlledFilter ?? innerFilter;
  const setFilter = useCallback((next: FeedbackListFilter): void => {
    if (onFilterChange) onFilterChange(next);
    else setInnerFilter(next);
  }, [onFilterChange]);

  const showSkel: boolean = useDelayedLoading(q.isLoading, 200);

  const jumpTopic = useCallback((key: string, label: string): void => {
    const hit = snap?.topics.find((x) => x.key === key);
    const to: string = hit ? topicPath(hit) : `/topics/${encodeURIComponent(key)}`;
    const numMatch = /^T(\d+)\b/u.exec(label.trim());
    const hintNum: number | null = hit?.number ?? (numMatch ? Number(numMatch[1]) : null);
    const hintTitle: string = hit?.title || (numMatch ? label.replace(/^T\d+\s*/u, '') : label);
    rememberTopicHint(key, { number: hintNum, title: hintTitle });
    onNavigateTopic?.();
    preloadRoute(to);
    if (desktop) {
      const target = parsePaneTarget(to);
      if (target) {
        const wt = targetToWorkTab(target);
        if (wt) openWorkTabPermanent(wt);
        const { state: nextState } = openTargetInGroup(target);
        void nav(paneTargetPath(focusedPaneOf(nextState).target));
        return;
      }
    }
    void nav(to);
  }, [snap?.topics, onNavigateTopic, desktop, nav]);

  if (q.isLoading) {
    return showSkel ? (
      <div className="fb-skel" aria-busy="true" aria-label="正在读取我的反馈">
        <div className="fb-skel-row" />
        <div className="fb-skel-row" />
      </div>
    ) : null;
  }

  if (q.isError && !q.data) {
    return (
      <div className="fb-notice is-err" role="alert" data-testid="feedback-list-error">
        <AlertCircle aria-hidden="true" />
        <div className="fb-notice-tx">
          <div>没读到反馈列表，请检查网络后再试。</div>
          <div style={{ marginTop: 8 }}>
            <Button type="button" variant="secondary" size="sm" onClick={() => void q.refetch()}>
              <RefreshCw aria-hidden="true" />
              <span>重新加载</span>
            </Button>
          </div>
        </div>
      </div>
    );
  }

  if (q.data && !q.data.supported) {
    return (
      <div className="fb-notice is-warn" role="status" data-testid="feedback-list-unsupported">
        <Info aria-hidden="true" />
        <span className="fb-notice-tx">
          当前网页服务端版本还不支持「我的反馈」，升级网页服务并刷新后再试。
        </span>
      </div>
    );
  }

  const fbData = q.data?.supported ? q.data.response?.data ?? null : null;
  const allItems: readonly FeedbackItem[] = fbData?.items ?? [];
  const total: number = fbData?.total ?? allItems.length;
  // 已有列表数据时后台刷新失败仅做轻提示，保留上次结果，不整页打成报错态
  const refreshWarnNode: React.ReactNode = q.isError ? (
    <div className="fb-notice is-warn fb-refresh-warn" role="status" data-testid="feedback-list-refresh-error">
      <AlertCircle aria-hidden="true" />
      <span className="fb-notice-tx">刷新反馈列表失败，当前显示上次结果。</span>
      <Button type="button" variant="secondary" size="sm" onClick={() => void q.refetch()}>
        <RefreshCw aria-hidden="true" />
        <span>重试</span>
      </Button>
    </div>
  ) : null;

  if (!allItems.length) {
    return (
      <div>
        {refreshWarnNode}
        <div className="fb-empty" data-testid="feedback-list-empty">
          <h3 className="fb-empty-title">还没有提交过反馈</h3>
          <p className="fb-empty-sub">
            遇到报错、卡住或不好用的地方，可以随时提交；Covey 会自动附上脱敏诊断并交给管家安排只读排查。
          </p>
          {onOpenSubmit ? (
            <Button
              type="button"
              variant={emptyPrimary ? 'brand' : 'secondary'}
              size="sm"
              data-testid="feedback-empty-submit"
              onClick={onOpenSubmit}
            >
              提交一条反馈
            </Button>
          ) : null}
        </div>
      </div>
    );
  }

  const shownItems = filterFeedbackItems(allItems, filter);
  const summaryText: string = total > allItems.length
    ? `显示最近 ${allItems.length} 条，共 ${total} 条反馈`
    : `共 ${total} 条反馈`;

  return (
    <div data-testid="feedback-list">
      {refreshWarnNode}
      <div className="fb-list-bar">
        <span className="fb-list-summary">{summaryText}</span>
        {allItems.length > 1 ? (
          <Segmented
            size="sm"
            label="按状态筛选反馈"
            value={filter}
            onValueChange={setFilter}
            items={FILTER_ITEMS}
          />
        ) : null}
      </div>

      {shownItems.length === 0 ? (
        <div className="fb-empty" data-testid="feedback-list-filter-empty">
          <h3 className="fb-empty-title">这个筛选下没有反馈</h3>
          <p className="fb-empty-sub">切回“全部”可以看到所有历史反馈记录。</p>
          <Button type="button" variant="secondary" size="sm" onClick={() => setFilter('all')}>
            查看全部
          </Button>
        </div>
      ) : (
        <div className="fb-list">
          {shownItems.map((it, idx) => (
            <FeedbackCard
              key={it.id}
              item={it}
              highlighted={highlightId === it.id}
              defaultOpenHistory={highlightId ? highlightId === it.id : idx === 0}
              onJump={jumpTopic}
            />
          ))}
        </div>
      )}
    </div>
  );
};
