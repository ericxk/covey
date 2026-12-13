/** 看板右上角一行入口「全部话题 N 个 >」与全部话题页底部「编号去向」小字组件：
 *  - 看板常态不展开七行总账，仅在没列上或空号 > 0 时附带温和提醒；
 *  - 完整编号去向（七行分布 + 编号前老话题）收纳在 /topics 底部小字，点击可按需展开明细。 */
import React, { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight } from 'lucide-react';
import { Fold } from '@/components/ui/motion';
import {
  formatCount,
  formatTopicNo,
  type BoardLedgerView,
  type LedgerRowView,
} from './boardLedger';

export interface BoardLedgerEntryProps {
  view: BoardLedgerView;
  mobile?: boolean;
}

/** 看板右上角一行入口「全部话题 N 个 >」；仅当没列上或空号 > 0 时附提醒跳向 /topics#ledger */
export const BoardLedgerEntry: React.FC<BoardLedgerEntryProps> = ({ view, mobile = false }) => (
  <div className={`nb-lg-entry${mobile ? ' is-mobile' : ''}`} data-testid={mobile ? 'board-ledger-mobile' : 'board-ledger-entry'}>
    {view.boardAlertText ? (
      <Link
        to="/topics#ledger"
        className="nb-lg-alert short"
        data-testid="board-ledger-alert"
        title="查看编号去向明细"
      >
        <i className="nb-lg-dot is-warn" aria-hidden="true" />
        <span>{view.boardAlertText}</span>
      </Link>
    ) : null}
    <Link
      to="/topics"
      className={`nb-lg-go${mobile ? ' is-mobile' : ''}`}
      data-testid={mobile ? 'board-all-topics-mobile' : 'board-all-topics-link'}
      data-mode={view.mode}
    >
      <span className="short">
        全部话题 <b>{formatCount(view.allTotal)}</b> 个
      </span>
      <ChevronRight className="nb-lg-chev" aria-hidden="true" />
    </Link>
  </div>
);

export interface TopicsLedgerFooterProps {
  view: BoardLedgerView;
  retrying?: boolean;
  defaultOpen?: boolean;
  onRetry: () => void;
}

/** 全部话题页（/topics）底部小字编号去向：默认一行轻摘要，可原地展开七行分布与编号前老话题 */
export const TopicsLedgerFooter: React.FC<TopicsLedgerFooterProps> = ({
  view,
  retrying = false,
  defaultOpen = false,
  onRetry,
}) => {
  const [open, setOpen] = useState<boolean>(defaultOpen);
  const drawerId: string = useId();

  if (view.mode === 'loading') {
    return (
      <footer className="tl-lg-foot" id="ledger" data-testid="topics-ledger-footer" data-mode="loading">
        <span className="tl-lg-summary">{view.topicsFooterSummary}</span>
      </footer>
    );
  }

  if (view.mode === 'fallback' || !view.ledger) {
    return (
      <footer className="tl-lg-foot" id="ledger" data-testid="topics-ledger-footer" data-mode="fallback">
        <div className="tl-lg-bar-row">
          <span className="tl-lg-summary">{view.topicsFooterSummary}</span>
          <button
            type="button"
            className="tl-lg-btn short"
            data-testid="board-ledger-retry"
            disabled={retrying}
            onClick={onRetry}
          >
            {retrying ? '获取中…' : '重新获取'}
          </button>
        </div>
      </footer>
    );
  }

  const ledger = view.ledger;
  const oldCount: number = ledger.old_on_board;
  const hasLatest: boolean = view.latest > 0;

  const renderRow = (row: LedgerRowView): React.ReactNode => (
    <div
      key={row.key}
      className={`tl-lg-row${row.isZero ? ' is-zero' : ''}${row.isAlert ? ' is-alert' : ''}`}
      data-testid={`topics-ledger-row-${row.key}`}
    >
      <div className="tl-lg-row-l">
        <span className="tl-lg-row-name short">{row.name}</span>
        <span className="tl-lg-row-desc">{row.desc}</span>
        {row.outsideChips.length > 0 ? (
          <div className="tl-lg-subchips" data-testid="topics-ledger-outside-chips">
            {row.outsideChips.map((chip) => (
              <span key={chip.kind} className="tl-lg-sub short">
                {chip.label} <b>{formatCount(chip.count)}</b>
              </span>
            ))}
          </div>
        ) : null}
      </div>
      <span className="tl-lg-num short">{formatCount(row.count)}</span>
    </div>
  );

  return (
    <footer
      className={`tl-lg-foot${view.alertCount > 0 ? ' is-alert' : ''}`}
      id="ledger"
      data-testid="topics-ledger-footer"
      data-mode={view.mode}
    >
      <div className="tl-lg-bar-row">
        <span className="tl-lg-summary" data-testid="topics-ledger-summary">
          {view.alertCount > 0 ? <i className="tl-lg-dot is-warn" aria-hidden="true" /> : null}
          <span>{view.topicsFooterSummary}</span>
        </span>
        <button
          type="button"
          className="tl-lg-btn short"
          aria-expanded={open}
          aria-controls={drawerId}
          data-testid="topics-ledger-toggle"
          onClick={() => setOpen((v: boolean) => !v)}
        >
          <span>{open ? '收起明细' : '编号去向'}</span>
          <ChevronDown className={`tl-lg-chev${open ? ' is-open' : ''}`} aria-hidden="true" />
        </button>
      </div>
      <Fold open={open} className="tl-lg-fold">
        <div id={drawerId} className="tl-lg-detail" data-testid="topics-ledger-detail">
          {view.barSegments.length > 0 ? (
            <div className="tl-lg-bar" role="img" aria-label={`T1 到 ${formatTopicNo(view.latest)} 去向比例`}>
              {view.barSegments.map((seg) => (
                <span
                  key={seg.tone}
                  className={`tl-lg-bar-seg is-${seg.tone}`}
                  style={{ width: `${seg.pct.toFixed(2)}%` }}
                />
              ))}
            </div>
          ) : null}
          <div className="tl-lg-rows">
            {view.rows.map(renderRow)}
          </div>
          <div className="tl-lg-sum">
            <span>
              {view.alertCount > 0
                ? `有 ${formatCount(view.alertCount)} 个编号待核查`
                : hasLatest
                  ? `七行加起来 ${formatCount(view.rowSum)}，正好对上 ${formatTopicNo(view.latest)}`
                  : '还没有分配 T 号的话题'}
            </span>
            {oldCount > 0 ? (
              <span className="tl-lg-old">另含编号前老话题 +{formatCount(oldCount)}</span>
            ) : null}
          </div>
        </div>
      </Fold>
    </footer>
  );
};
