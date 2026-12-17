import React from 'react';
import { AlertCircle, CornerDownLeft, CornerUpLeft, RotateCw, SlidersHorizontal, Trash2 } from 'lucide-react';
import { failHead, keptInHistory, type FailFix } from './failedSay';

/** 失败发言气泡底下那一块：红字写“未发送”和 Covey 的完整原因（换行写全，不截断），下面一排顺手的修法。
 *  刚发出的待发气泡和历史里的残留行共用，四类对话（话题、负责人、管家、全部动态）长得一样 */
export const SayFail: React.FC<{
  reason: string;
  fix?: FailFix | null;
  onFix?: () => void;
  onResend?: () => void;
  /** 重试按钮展示文案（默认「重试」，带外发去向时写明「重试并发回「X」」） */
  resendLabel?: string;
  /** 重试会怎么发（按新一轮、作为补充、重新提交答题），写在悬停提示里 */
  resendTitle?: string;
  /** 历史残留行上的外发去向提示（待发气泡已在正文上方展示 .um-ext-note，不重复画） */
  externalNote?: string;
  onRestore?: () => void;
  onDelete?: () => void;
}> = ({ reason, fix, onFix, onResend, resendLabel, resendTitle, externalNote, onRestore, onDelete }) => {
  // 话已记进历史、只是这一轮没开始的，不给重试（再发一遍历史里就有两句）
  const resend: (() => void) | undefined = keptInHistory(reason) ? undefined : onResend;
  return (
    <div className="um-fail" role="alert" data-testid="say-fail">
      {externalNote ? (
        <div className="um-fail-ext" data-testid="say-fail-ext-target">
          <CornerUpLeft aria-hidden="true" />
          <span>{externalNote}</span>
        </div>
      ) : null}
      <p className="um-fail-why">
        <AlertCircle aria-hidden="true" />
        <span>
          <b>{failHead(reason)}</b>
          <span className="um-fail-sep" aria-hidden="true"> · </span>
          <span className="um-fail-txt" data-testid="say-fail-reason">{reason}</span>
        </span>
      </p>
      {fix || resend || onRestore || onDelete ? (
        <div className="um-fail-acts">
          {fix && onFix ? (
            <button type="button" className="um-fail-btn pri" onClick={onFix} data-testid="say-fail-fix">
              <SlidersHorizontal aria-hidden="true" />
              <span>{fix.label}</span>
            </button>
          ) : null}
          {resend ? (
            <button type="button" className="um-fail-btn" onClick={resend} title={resendTitle} data-testid="pending-resend-new">
              <RotateCw aria-hidden="true" />
              {resendLabel ? <span>{resendLabel}</span> : <span>重试</span>}
            </button>
          ) : null}
          {onRestore ? (
            <button type="button" className="um-fail-btn" onClick={onRestore} data-testid="pending-restore-draft">
              <CornerDownLeft aria-hidden="true" />
              <span>放回输入框</span>
            </button>
          ) : null}
          {onDelete ? (
            <button type="button" className="um-fail-btn quiet" onClick={onDelete} data-testid="say-fail-delete">
              <Trash2 aria-hidden="true" />
              <span>删掉</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
};
