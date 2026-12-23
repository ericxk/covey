/** 首包长静默的两个出口：「看诊断」就地展开停在哪一步和为什么，「切备用重试」停下这一轮、用备用模型重新做。
 *  过程卡顶栏和输入框上沿的运行胶囊共用；没有能切的备用时只说原因，带去设置页。 */
import React, { useState } from 'react';
import { ArrowRightLeft, Stethoscope } from 'lucide-react';
import { toast } from 'sonner';
import type { TopicSilence } from '@shared/api.interface';
import { useIsDesktop } from '@client/src/hooks/use-breakpoint';
import { newOpId } from '@client/src/hooks/use-workbench';
import { Button } from '@/components/ui/button';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { MODEL_SETTINGS_TO } from './failedSay';
import { Sheet } from './m/Sheet';
import { opWords } from './opWords';
import { usePaneNavigate } from './PaneContext';
import { recoverPayload } from './recover';
import { useOutboxOp, type OpResult } from './sendOp';
import { silenceCanSwitch, silenceNeedsBackup, silenceRows, type SilenceRow } from './silence';
import './silence.css';

const DIAGNOSIS_TITLE = '为什么还没有回应';

export const SilenceActions: React.FC<{
  /** 这一轮所在的话题（管家、负责人也行） */
  topicKey: string;
  silence: TopicSilence;
  /** 当前时刻（秒），跟着外层的计时走 */
  now: number;
  /** 只读页只看诊断，不给切换 */
  readOnly?: boolean;
}> = ({ topicKey, silence, now, readOnly }) => {
  const desktop: boolean = useIsDesktop();
  const nav = usePaneNavigate();
  const [open, setOpen] = useState<boolean>(false);
  // 和停住那一轮的恢复按钮同一把锁：一个话题同一时刻只有一条恢复操作在等
  const op = useOutboxOp(`recover:${topicKey}`);
  const payload = recoverPayload(silence.job_id === null ? null : String(silence.job_id), 'backup');
  const canSwitch: boolean = !readOnly && payload !== null && silenceCanSwitch(silence);

  const onSwitch = (): void => {
    if (!payload || op.busy) return;
    setOpen(false);
    void op.run({ op_id: newOpId(), kind: 'recover', topic_key: topicKey, payload: { ...payload } }, true).then((r: OpResult) => {
      const words: string = opWords(r.phase, r.message);
      if (r.phase === 'failed' || r.phase === 'unsent') toast.error(words);
      else if (r.phase === 'done') toast.success(words);
      else toast.message(words);
    });
  };

  const body = (
    <>
      <dl className="sil-rows" data-testid="silence-diagnosis">
        {silenceRows(silence, now).map((row: SilenceRow) => (
          <div key={row.key} className="sil-row" data-row={row.key}>
            <dt className="short">{row.name}</dt>
            <dd>{row.text}</dd>
          </div>
        ))}
      </dl>
      {silenceNeedsBackup(silence) && !readOnly ? (
        <div className="sil-foot">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            data-testid="silence-to-settings"
            onClick={() => {
              setOpen(false);
              nav(MODEL_SETTINGS_TO);
            }}
          >
            去设置备用模型
          </Button>
        </div>
      ) : null}
    </>
  );
  const trigger = (
    <Button type="button" variant="quiet" size="sm" className="sil-btn" data-testid="silence-diagnose-btn">
      <Stethoscope aria-hidden="true" />
      看诊断
    </Button>
  );

  return (
    <div className="sil-acts">
      {desktop ? (
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger render={trigger} />
          <PopoverContent side="bottom" align="start" title={DIAGNOSIS_TITLE} className="sil-pop">{body}</PopoverContent>
        </Popover>
      ) : (
        <>
          {React.cloneElement(trigger, { onClick: () => setOpen(true) })}
          <Sheet open={open} onClose={() => setOpen(false)} title={DIAGNOSIS_TITLE}>{body}</Sheet>
        </>
      )}
      {canSwitch ? (
        <Button
          type="button"
          variant="secondary"
          size="sm"
          className="sil-btn"
          disabled={op.busy}
          title={`停下这一轮，重新做时用 ${silence.backup}`}
          data-testid="silence-switch-btn"
          onClick={onSwitch}
        >
          <ArrowRightLeft aria-hidden="true" />
          {op.busy ? '正在切…' : '切备用重试'}
        </Button>
      ) : null}
    </div>
  );
};
