import React, { useLayoutEffect, useRef, useState } from 'react';
import { ExternalLink } from 'lucide-react';
import type { QuestionDecisionPack as DecisionPackData } from '@shared/api.interface';
import { TopicText } from './TopicChip';

/** 选项上方展示的紧凑决策包摘要（高价值决策卡 decision / owner_asked 各项都有，其他题只有不选代价一行）：
 *  按「背景 / 实测依据 / 不选代价 / 方案文档」展示已有字段，保留多行背景换行；
 *  完整展开文本统一由后端 expanded_background 给出，结合真实 DOM 溢出测量（useLayoutEffect + ResizeObserver）按需显示「展开全文 / 收起」。 */
export const QuestionDecisionPack: React.FC<{
  pack: DecisionPackData | null;
}> = ({ pack }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  const [clampedOverflow, setClampedOverflow] = useState<boolean>(false);
  const listRef = useRef<HTMLDListElement | null>(null);

  const bg: string = pack?.background ?? '';
  const ev: string = pack?.evidence ?? '';
  const cost: string = pack?.cost ?? '';

  useLayoutEffect(() => {
    const el: HTMLDListElement | null = listRef.current;
    if (!el || expanded) return undefined;
    const measure = (): void => {
      const nodes = el.querySelectorAll<HTMLElement>('.q-dpack-v');
      const overflow: boolean = Array.from(nodes).some((node: HTMLElement) => node.scrollHeight > node.clientHeight + 1);
      setClampedOverflow(overflow);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [bg, ev, cost, expanded]);

  if (!pack) return null;
  const expandedBg: string = pack.expanded_background ?? '';
  const showExpandBtn: boolean = Boolean(expandedBg) || clampedOverflow || expanded;
  const hasSummaryRows: boolean = Boolean(pack.background || pack.evidence || pack.cost);
  const showFoot: boolean = Boolean(pack.plan_url) || showExpandBtn;
  const expandOnlyFoot: boolean = !pack.plan_url && showExpandBtn;
  const backgroundText: string = expanded && expandedBg ? expandedBg : (pack.background ?? '');

  return (
    <section
      className="q-dpack"
      data-testid="question-decision-pack"
      data-expanded={expanded ? '1' : undefined}
      aria-label="决策摘要"
    >
      {hasSummaryRows ? (
        <dl ref={listRef} className="q-dpack-list">
          {pack.background ? (
            <div className="q-dpack-row">
              <dt className="q-dpack-k">背景</dt>
              <dd className="q-dpack-v"><TopicText text={backgroundText} /></dd>
            </div>
          ) : null}
          {pack.evidence ? (
            <div className="q-dpack-row">
              <dt className="q-dpack-k">实测依据</dt>
              <dd className="q-dpack-v"><TopicText text={pack.evidence} /></dd>
            </div>
          ) : null}
          {pack.cost ? (
            <div className="q-dpack-row is-cost">
              <dt className="q-dpack-k">不选代价</dt>
              <dd className="q-dpack-v"><TopicText text={pack.cost} /></dd>
            </div>
          ) : null}
        </dl>
      ) : null}
      {showFoot ? (
        <div className={expandOnlyFoot ? 'q-dpack-foot is-expand-only' : hasSummaryRows ? 'q-dpack-foot has-sep' : 'q-dpack-foot'}>
          {pack.plan_url ? (
            <a
              href={pack.plan_url}
              target="_blank"
              rel="noopener noreferrer"
              className="q-dpack-link"
              data-testid="question-plan-link"
              title={pack.plan_url}
            >
              <ExternalLink className="q-dpack-link-ic" aria-hidden="true" />
              <span>{pack.plan_title || '查看详细方案文档'}</span>
            </a>
          ) : null}
          {showExpandBtn ? (
            <button
              type="button"
              className="q-dpack-more"
              aria-expanded={expanded}
              data-testid="question-dpack-expand"
              onClick={() => setExpanded((v: boolean) => !v)}
            >
              <span>{expanded ? '收起' : '展开全文'}</span>
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
};
