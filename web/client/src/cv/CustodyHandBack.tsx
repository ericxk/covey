/** 交回负责人托管的确认框（TopicPage 点开才懒加载，文案与发件见 TopicCustody.tsx）。 */
import React, { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { CornerUpLeft } from 'lucide-react';
import { TOPIC_CUSTODY_NOTE_MAX } from '@shared/api.interface';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { sendCustody } from './TopicCustody';
import './share.css';

/**
 * 交回负责人托管的确认框：说清交回后会发生什么，可选填交接附言（最多 500 字），也能不填直接交回。
 * 附言按字符（码点）数、去掉首尾空白后算，和服务端、Bridge 的校验同一个口径；输入框不设原生 maxLength
 * （它按 UTF-16 单元、在去空白之前截，emoji 和超长时会悄悄截掉），超了只标红计数并禁用提交，原文一字不动。
 */
export const HandBackModal: React.FC<{
  topicKey: string;
  topicLabel: string;
  projectTitle?: string;
  onClose: () => void;
}> = ({ topicKey, topicLabel, projectTitle, onClose }) => {
  const qc = useQueryClient();
  const [note, setNote] = useState<string>('');
  const [sending, setSending] = useState<boolean>(false);
  const clean: string = note.trim();
  const chars: number = Array.from(clean).length;
  const tooLong: boolean = chars > TOPIC_CUSTODY_NOTE_MAX;
  const lead: string = projectTitle ? `「${projectTitle}」负责人` : '负责人';

  const submit = async (): Promise<void> => {
    if (sending || tooLong) return;
    setSending(true);
    try {
      if (await sendCustody(qc, topicKey, 'delegated', clean)) onClose();
    } finally {
      setSending(false);
    }
  };

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next: boolean) => { if (!next) onClose(); }}>
        <DialogContent
          title={`把 ${topicLabel} 交回负责人托管`}
          size="sm"
          noPadding
          className="shm-card shm-card-bui"
          aria-label={`把 ${topicLabel} 交回负责人托管`}
          data-testid="custody-handback-modal"
        >
          <div className="shm-body">
            <p className="shm-note">
              交回后由{lead}接着推进：我把这个话题的进展摘要带给它并马上叫醒它，低风险的单选题先交给它按记忆处理。你随时在这里发话，就自动转回你亲自跟进。
            </p>
            <div className="shm-field">
              <div className="shm-label">
                <label htmlFor="custody-note">交接附言（可选）</label>
                <span className={`shm-note${tooLong ? ' is-err' : ''}`} data-testid="custody-handback-count">
                  {chars} / {TOPIC_CUSTODY_NOTE_MAX}
                </span>
              </div>
              <textarea
                id="custody-note"
                className="shm-ta"
                value={note}
                aria-invalid={tooLong}
                aria-describedby={tooLong ? 'custody-note-over' : undefined}
                placeholder="比如：模型换好了，接着把审查意见改完（可不填）"
                onChange={(e: React.ChangeEvent<HTMLTextAreaElement>) => setNote(e.target.value)}
                data-testid="custody-handback-note"
              />
              {tooLong ? (
                <p id="custody-note-over" className="shm-note is-err" role="alert" data-testid="custody-handback-over">
                  多了 {chars - TOPIC_CUSTODY_NOTE_MAX} 字，删短一些才能交回
                </p>
              ) : null}
            </div>
            <p className="shm-note">这和「托管设置」里问题卡自动推进的档位不是一回事，那个设置不受影响。</p>
          </div>
          <div className="shm-foot">
            <button type="button" className="shm-btn" onClick={onClose}>取消</button>
            <button
              type="button"
              className="shm-btn pri"
              disabled={sending || tooLong}
              onClick={() => void submit()}
              data-testid="custody-handback-submit"
            >
              <CornerUpLeft size={14} aria-hidden="true" /> {sending ? '交回中…' : '交回负责人'}
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};
