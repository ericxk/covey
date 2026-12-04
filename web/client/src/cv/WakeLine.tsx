/* 负责人没对外汇报的一轮唤醒（数据约定 v68）：对话里一行淡字，写几点、为什么醒和调度记录的头一句；点开看调度记录原文和派出的话题。
 * 默认收着：负责人一天醒几十次，摊开会把和你说的话挤走；也不藏：网页上看得出负责人一直在动。 */
import React, { useEffect, useState } from 'react';
import { ChevronRight } from 'lucide-react';
import type { TurnView } from '@shared/api.interface';
import { shortWhen } from './format';
import { Md } from './Md';
import { StartedChips } from './turnBits';
import './wake.css';

export const WakeLine: React.FC<{ t: TurnView; now: number; hl?: boolean }> = ({ t, now, hl = false }) => {
  const [open, setOpen] = useState<boolean>(hl);
  useEffect(() => {
    if (hl) setOpen(true);
  }, [hl]);
  const line: string = t.body.replace(/^负责人调度：/u, '');
  const why: string = (t.wake?.why ?? '').trim();
  return (
    <div className={`wk${open ? ' open' : ''}${hl ? ' hl' : ''}`} data-seq={t.seq} data-topic-key={t.topic_key || undefined} data-testid="lead-wake">
      <button type="button" className="wk-row" aria-expanded={open} onClick={() => setOpen((v: boolean) => !v)}>
        <ChevronRight className="wk-chev" aria-hidden="true" />
        <span className="wk-tag">调度</span>
        <span className="wk-line">{line}</span>
        <span className="wk-at">{shortWhen(t.started_at ?? t.ended_at, now)}</span>
      </button>
      {open ? (
        <div className="wk-body">
          <p className="wk-why">{why ? `自动唤醒：${why}；` : '自动唤醒；'}这一轮没发给你，下面是负责人记的调度记录。</p>
          {t.wake?.text ? <Md body={t.wake.text} dim={false} /> : <p className="wk-why">没写调度记录。</p>}
          {t.started_topics?.length ? <StartedChips items={t.started_topics} /> : null}
        </div>
      ) : null}
    </div>
  );
};
