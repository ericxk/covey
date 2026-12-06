/* 转交管家或本专项负责人后的状态与回复回执（HandoverLine.tsx）：在普通话题与专项负责人对话页统一展示，不折叠，
 * 清晰区分排队/处理中、等你确认、已完成和未完成四类状态；下面一排去向（交给的专项、开出的话题和它此刻的状态）点了就去看进展。 */
import React from 'react';
import { Link } from 'react-router-dom';
import type { TurnView } from '@shared/api.interface';
import { useSnapshot } from '@client/src/hooks/use-workbench';
import { shortWhen } from './format';
import { Md } from './Md';
import { handoverGoes, parseHandoverLine, type HandoverGo, type ParsedHandover } from './room';
import './handover.css';

export const HandoverLine: React.FC<{ t: TurnView; now: number; hl?: boolean }> = ({ t, now, hl = false }) => {
  const info: ParsedHandover = parseHandoverLine(t);
  const { data } = useSnapshot();
  const goes: HandoverGo[] = handoverGoes(t, data);
  return (
    <div
      className={`ho ho-${info.tone}${hl ? ' hl' : ''}`}
      data-seq={t.seq}
      data-topic-key={t.topic_key || undefined}
      data-testid="handover-receipt"
      data-phase={info.phase}
      data-target={info.target}
    >
      <div className="ho-head">
        <span className="ho-label short">{info.badge}</span>
        <span className="ho-at">{shortWhen(t.started_at ?? t.ended_at, now)}</span>
      </div>
      <div className="ho-body">
        <Md body={info.body} dim={false} />
      </div>
      {goes.length ? (
        <div className="chips ho-go">
          {goes.map((g: HandoverGo) => (
            <Link key={g.key} to={g.to} className={`chip${g.tone ? ` ${g.tone}` : ''}`} data-testid="handover-go">
              <span className="ho-go-t">
                → {g.tag ? <b>{g.tag}</b> : null}
                {g.tag && g.text ? ' ' : ''}
                {g.text}
              </span>
              {g.state ? <span className="ho-go-s">· {g.state}</span> : null}
            </Link>
          ))}
        </div>
      ) : null}
    </div>
  );
};
