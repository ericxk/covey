import React, { useState } from 'react';
import { Sparkles } from 'lucide-react';
import type { PendingBranchNote } from '@shared/api.interface';
import { TopicChip, TopicText } from './TopicChip';

/** 输入框上方的待注入支线背景提示带（附入下一轮背景的并回结论或舍弃参考）：话题、管家和负责人的对话都由 Conversation 画 */
export const PendingBranchBanner: React.FC<{ notes: readonly PendingBranchNote[] | undefined }> = ({ notes }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  if (!notes || !notes.length) return null;
  return (
    <div className="br-pending" role="status" data-testid="pending-branch-banner">
      <div className="br-pending-head">
        <span className="br-pending-title">
          <Sparkles size={13} aria-hidden="true" />
          <span>已附入 {notes.length} 条支线背景，下一轮发送时自动带上</span>
        </span>
        <button
          type="button"
          className="br-pending-toggle"
          onClick={() => setExpanded((v) => !v)}
          data-testid="pending-branch-toggle"
        >
          {expanded ? '收起' : '查看内容'}
        </button>
      </div>
      {expanded ? (
        <div className="br-pending-list" data-testid="pending-branch-list">
          {notes.map((item: PendingBranchNote) => {
            const kindWord: string = item.kind === 'discard_reason' ? '已舍弃参考' : '并回结论';
            return (
              <div key={item.id} className="br-pending-row">
                <div className="br-pending-meta">
                  {item.source_number ? (
                    <TopicChip number={item.source_number} topicKey={item.source_key || undefined} />
                  ) : (
                    '支线'
                  )}
                  {item.source_title ? <> · <TopicText text={item.source_title} /></> : null}（{kindWord}）
                </div>
                <div className="br-pending-tx"><TopicText text={item.text} /></div>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};
