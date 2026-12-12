/** 话题顶栏下方的「已切备用模型」琥珀色单行提示条与一键切回按钮。 */
import React from 'react';
import { RotateCcw } from 'lucide-react';
import { toast } from 'sonner';
import type { TopicWorkerFailover } from '@shared/api.interface';
import { newOpId } from '@client/src/hooks/use-workbench';
import { opWords, plainReceipt } from './opWords';
import { useOutboxOp, type OpResult } from './sendOp';
import { formatTopicFailoverBar, workerRestorePayload } from './workerFailover';
import './worker-failover.css';

export const WorkerFailoverBar: React.FC<{
  topicKey: string;
  failover?: TopicWorkerFailover;
}> = ({ topicKey, failover }) => {
  const op = useOutboxOp(`worker-backup-restore:${topicKey}`);

  if (!failover || !topicKey) return null;

  const { lead, summary, fullTitle } = formatTopicFailoverBar(failover);

  const onRestore = (): void => {
    if (op.busy) return;
    void op
      .run({
        op_id: newOpId(),
        kind: 'settings',
        payload: workerRestorePayload(topicKey),
      })
      .then((r: OpResult) => {
        if (r.phase === 'done') {
          toast.success(plainReceipt(r.message) || '已切回原模型，下一条消息起生效');
        } else if (r.phase === 'failed' || r.phase === 'unsent') {
          toast.error(opWords(r.phase, r.message));
        } else {
          toast.message(opWords('timeout'));
        }
      });
  };

  return (
    <div className="wf-bar" role="status" data-testid="worker-failover-bar">
      <div className="wf-bar-main">
        <i className="wf-dot" aria-hidden="true" />
        <span className="wf-lead short">{lead}</span>
        <span className="wf-text" title={fullTitle} data-testid="worker-failover-summary">
          {summary}
        </span>
      </div>
      <button
        type="button"
        className="btn sm wf-restore-btn"
        disabled={op.busy}
        data-testid="worker-failover-restore-btn"
        onClick={onRestore}
      >
        <RotateCcw size={13} aria-hidden="true" />
        <span>{op.busy ? '切回中…' : '切回原模型'}</span>
      </button>
    </div>
  );
};
