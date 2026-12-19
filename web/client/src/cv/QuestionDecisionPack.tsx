import React, { useState } from 'react';
import { ExternalLink } from 'lucide-react';
import type { QuestionDecisionPack as DecisionPackData, QuestionItem } from '@shared/api.interface';
import { extraContextForPack } from './questionDecision';

/** 仅在高价值决策卡（decision / owner_asked）选项上方展示的紧凑决策包摘要：
 *  按「背景 / 实测依据 / 不选代价 / 方案文档」展示已有字段，缺失字段不占任何空间。 */
export const QuestionDecisionPack: React.FC<{
  question: QuestionItem;
  pack: DecisionPackData | null;
}> = ({ question, pack }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  if (!pack) return null;
  const fullContext: string = extraContextForPack(question, pack);
  const hasSummaryRows: boolean = Boolean(pack.background || pack.evidence || pack.cost);
  return (
    <section className="q-dpack" data-testid="question-decision-pack" aria-label="决策摘要">
      {hasSummaryRows ? (
        <dl className="q-dpack-list">
          {pack.background ? (
            <div className="q-dpack-row">
              <dt className="q-dpack-k">背景</dt>
              <dd className="q-dpack-v">
                <span>{expanded && fullContext ? fullContext : pack.background}</span>
                {fullContext ? (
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
              </dd>
            </div>
          ) : null}
          {pack.evidence ? (
            <div className="q-dpack-row">
              <dt className="q-dpack-k">实测依据</dt>
              <dd className="q-dpack-v">{pack.evidence}</dd>
            </div>
          ) : null}
          {pack.cost ? (
            <div className="q-dpack-row is-cost">
              <dt className="q-dpack-k">不选代价</dt>
              <dd className="q-dpack-v">{pack.cost}</dd>
            </div>
          ) : null}
        </dl>
      ) : null}
      {pack.plan_url ? (
        <div className={hasSummaryRows ? 'q-dpack-foot has-sep' : 'q-dpack-foot'}>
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
        </div>
      ) : null}
    </section>
  );
};
