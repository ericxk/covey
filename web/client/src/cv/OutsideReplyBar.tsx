/**
 * 外部直答话题（v106）「同时发回原会话」开关与外发去向提示条。
 * 默认关闭（回复仅留网页）；用户手动打开后高亮提示将发回的具体群聊或私聊，防误发外部群。
 * 话题处于等待回答且底栏直接代答时锁定并隐藏开关，提示回复去向跟随提问那一轮。
 */
import React, { useId } from 'react';
import { AlertTriangle, CornerUpLeft, WifiOff } from 'lucide-react';
import { OUTSIDE_ANSWER_LOCK_TEXT, outsideReplyCopy, type OutsideTargetMeta } from './outsideReply';
import './outside-reply.css';

export interface OutsideReplyBarProps {
  target: OutsideTargetMeta;
  enabled: boolean;
  onToggle: (next: boolean) => void;
  lockedForAnswer?: boolean;
  mobile?: boolean;
}

export const OutsideReplyBar: React.FC<OutsideReplyBarProps> = ({
  target,
  enabled,
  onToggle,
  lockedForAnswer = false,
  mobile = false,
}) => {
  const labelId: string = useId();
  const targetId: string = useId();
  const bannerId: string = useId();

  if (lockedForAnswer) {
    return (
      <div
        className={`oxr-bar is-locked${mobile ? ' is-mobile' : ''}`}
        role="note"
        data-testid="outside-reply-answer-lock"
        data-ext-reply="0"
      >
        <div className="oxr-row">
          <div className="oxr-left">
            <CornerUpLeft className="oxr-ic" aria-hidden="true" />
            <span className="oxr-lock-tx">{OUTSIDE_ANSWER_LOCK_TEXT}</span>
          </div>
        </div>
      </div>
    );
  }

  const copy = outsideReplyCopy(target);
  return (
    <div
      className={`oxr-bar${enabled ? ' is-on' : ''}${mobile ? ' is-mobile' : ''}`}
      data-testid="outside-reply-bar"
      data-ext-reply={enabled ? '1' : '0'}
      data-chat-type={target.chatType}
      data-plugin-offline={target.pluginOffline ? '1' : '0'}
    >
      <div className="oxr-row">
        <div className="oxr-left">
          <CornerUpLeft className="oxr-ic" aria-hidden="true" />
          <span id={labelId} className="oxr-title short">{copy.switchLabel}</span>
          {!enabled ? (
            <span
              id={targetId}
              className="oxr-target"
              title={target.displayTarget}
              data-testid="outside-reply-target-hint"
            >
              {target.shortTarget}
            </span>
          ) : null}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          aria-labelledby={labelId}
          aria-describedby={enabled ? bannerId : targetId}
          className="oxr-switch"
          data-testid="outside-reply-switch"
          onClick={() => onToggle(!enabled)}
        >
          <span className="oxr-switch-tx short" aria-hidden="true" data-testid="outside-reply-state">
            {enabled ? copy.onSummary : copy.offSummary}
          </span>
          <span className="oxr-track" aria-hidden="true">
            <span className="oxr-thumb" />
          </span>
        </button>
      </div>
      {enabled ? (
        <div
          id={bannerId}
          className="oxr-banner"
          role="status"
          aria-live="polite"
          data-testid="outside-reply-banner"
        >
          {target.pluginOffline ? (
            <WifiOff className="oxr-banner-ic" aria-hidden="true" />
          ) : (
            <AlertTriangle className="oxr-banner-ic" aria-hidden="true" />
          )}
          <div className="oxr-banner-tx">
            <span className="oxr-banner-lead" data-testid="outside-reply-target">
              {mobile ? copy.onLeadMobile : copy.onLead}
            </span>
            {!mobile ? <span className="oxr-banner-sub">{copy.onSub}</span> : null}
          </div>
        </div>
      ) : null}
    </div>
  );
};
