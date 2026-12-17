/**
 * 外部直答话题（v106）「同时发回原会话」开关与外发去向提示条。
 * 默认关闭（回复仅留网页）；用户手动打开后高亮提示将发回的具体群聊或私聊，防误发外部群。
 */
import React, { useId } from 'react';
import { AlertTriangle, Send, WifiOff } from 'lucide-react';
import { outsideReplyCopy, type OutsideTargetMeta } from './outsideReply';
import './outside-reply.css';

export interface OutsideReplyBarProps {
  target: OutsideTargetMeta;
  enabled: boolean;
  onToggle: (next: boolean) => void;
  mobile?: boolean;
}

export const OutsideReplyBar: React.FC<OutsideReplyBarProps> = ({
  target,
  enabled,
  onToggle,
  mobile = false,
}) => {
  const copy = outsideReplyCopy(target);
  const bannerId: string = useId();
  return (
    <div
      className={`oxr-bar${enabled ? ' is-on' : ''}${mobile ? ' is-mobile' : ''}`}
      data-testid="outside-reply-bar"
      data-ext-reply={enabled ? '1' : '0'}
      data-chat-type={target.chatType}
      data-plugin-offline={target.pluginOffline ? '1' : '0'}
    >
      <div className="oxr-row">
        <div className="oxr-left" title={enabled ? copy.onLead : copy.offTooltip}>
          <Send className="oxr-ic" aria-hidden="true" />
          <span className="oxr-title short">{copy.switchLabel}</span>
          {enabled ? (
            <span className="oxr-badge short" data-testid="outside-reply-badge">
              {copy.onBadge}
            </span>
          ) : null}
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          aria-label={copy.switchLabel}
          aria-describedby={enabled ? bannerId : undefined}
          className="oxr-switch"
          data-testid="outside-reply-switch"
          onClick={() => onToggle(!enabled)}
        >
          <span className="oxr-switch-tx short" data-testid="outside-reply-state">
            {enabled ? '已开启' : copy.offSummary}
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
              {copy.onLead}
            </span>
            <span className="oxr-banner-sub">{copy.onSub}</span>
          </div>
        </div>
      ) : null}
    </div>
  );
};
