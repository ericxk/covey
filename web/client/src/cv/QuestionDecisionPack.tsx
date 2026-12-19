import React, { useState } from 'react';
import { ExternalLink } from 'lucide-react';
import type { QuestionDecisionPack as DecisionPackData, QuestionItem } from '@shared/api.interface';
import { expandedBackgroundForPack, extraContextForPack, packHasMobileOverflow } from './questionDecision';

/** 仅在高价值决策卡（decision / owner_asked）选项上方展示的紧凑决策包摘要：
 *  按「背景 / 实测依据 / 不选代价 / 方案文档」展示已有字段，保留多行背景换行，手机端默认两行收紧并可展开全文。 */
export const QuestionDecisionPack: React.FC<{
  question: QuestionItem;
  pack: DecisionPackData | null;
}> = ({ question, pack }) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  if (!pack) return null;
  const fullContext: string = extraContextForPack(question, pack);
  const mobileOverflow: boolean = packHasMobileOverflow(pack);
  const showExpandBtn: boolean = Boolean(fullContext) || mobileOverflow;
  const hasSummaryRows: boolean = Boolean(pack.background || pack.evidence || pack.cost);
  const showFoot: boolean = Boolean(pack.plan_url) || showExpandBtn;
  const backgroundText: string = expanded && fullContext
    ? expandedBackgroundForPack(pack, fullContext)
    : (pack.background ?? '');

  return (
    <section
      className="q-dpack"
      data-testid="question-decision-pack"
      data-expanded={expanded ? '1' : undefined}
      aria-label="决策摘要"
    >
      {hasSummaryRows ? (
        <dl className="q-dpack-list">
          {pack.background ? (
            <div className="q-dpack-row">
              <dt className="q-dpack-k">背景</dt>
              <dd className="q-dpack-v">{backgroundText}</dd>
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
      {showFoot ? (
        <div
          className={`q-dpack-foot${hasSummaryRows ? ' has-sep' : ''}${!pack.plan_url && !fullContext ? ' is-mobile-only' : ''}`}
        >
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
          ) : <span />}
          {showExpandBtn ? (
            <button
              type="button"
              className={`q-dpack-more${!fullContext ? ' is-mobile-only' : ''}`}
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
