/**
 * 原生交互流程图视图（v90，零 iframe、零模型代码）：
 * - 桌面宽屏按阶段自适应横排 + 向右箭头，窄分屏/手机自动切纵向流 + 向下箭头；
 * - 节点按暖石语义色分层，点击节点向统一画布外壳汇报详情与元信息（支持摘录与追问），划词时自动避让不误触切换。
 */
import React from 'react';
import { ChevronDown, ChevronRight } from 'lucide-react';
import type { NativeFlowNode, NativeFlowView as FlowViewData, NativeKvItem } from '@shared/api.interface';

export interface NativeCanvasSelection {
  id: string;
  label: string;
  detail: string;
  meta?: NativeKvItem[];
}

export interface NativeFlowViewProps {
  view: FlowViewData;
  selectedId: string | null;
  onSelect: (item: NativeCanvasSelection | null) => void;
}

function hasTextSelection(): boolean {
  if (typeof window === 'undefined' || !window.getSelection) return false;
  return Boolean(window.getSelection()?.toString().trim());
}

function summarizeNode(node: NativeFlowNode): string {
  const parts: string[] = [];
  if (node.detail) parts.push(node.detail);
  else if (node.sub) parts.push(node.sub);
  if (node.items?.length) {
    parts.push(node.items.map((it: NativeKvItem) => `${it.k}：${it.v}`).join('；'));
  }
  return parts.join(' ').trim();
}

export const NativeFlowView: React.FC<NativeFlowViewProps> = ({ view, selectedId, onSelect }) => {
  const stageCount: number = view.stages.length;

  const handleToggle = (node: NativeFlowNode, stageTitle: string): void => {
    if (hasTextSelection()) return;
    if (selectedId === node.id) {
      onSelect(null);
      return;
    }
    const baseMeta: NativeKvItem[] = [{ k: '所在阶段', v: stageTitle }];
    if (node.meta?.length) {
      for (const m of node.meta) baseMeta.push(m);
    }
    onSelect({
      id: node.id,
      label: node.title,
      detail: summarizeNode(node),
      meta: baseMeta.slice(0, 6),
    });
  };

  return (
    <div
      className="cv-flow"
      data-testid="native-flow-view"
      data-stages={stageCount}
    >
      {view.stages.map((stage, sIdx: number) => (
        <React.Fragment key={`${stage.title}-${sIdx}`}>
          {sIdx > 0 ? (
            <div className="cv-flow-conn" aria-hidden="true">
              <ChevronRight className="cv-flow-conn-h" strokeWidth={1.7} />
              <ChevronDown className="cv-flow-conn-v" strokeWidth={1.7} />
            </div>
          ) : null}
          <section className="cv-flow-stage" aria-label={stage.title}>
            <div className="cv-flow-stage-hd">{stage.title}</div>
            <div className="cv-flow-nodes">
              {stage.nodes.map((node: NativeFlowNode) => {
                const isSel: boolean = selectedId === node.id;
                return (
                  <div
                    key={node.id}
                    role="button"
                    tabIndex={0}
                    aria-pressed={isSel}
                    data-testid={`flow-node-${node.id}`}
                    className={`cv-flow-node tone-${node.tone}${isSel ? ' is-selected' : ''}`}
                    onClick={() => handleToggle(node, stage.title)}
                    onKeyDown={(e: React.KeyboardEvent) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        handleToggle(node, stage.title);
                      }
                    }}
                  >
                    <div className="cv-flow-node-top">
                      <span className="cv-flow-node-title">{node.title}</span>
                      {node.tag ? (
                        <span className={`cv-flow-tag tone-${node.tone}`}>{node.tag}</span>
                      ) : null}
                    </div>
                    {node.sub ? <div className="cv-flow-node-sub">{node.sub}</div> : null}
                    {node.items?.length ? (
                      <dl className="cv-flow-node-items">
                        {node.items.map((it: NativeKvItem, kIdx: number) => (
                          <div key={`${it.k}-${kIdx}`} className="cv-flow-node-item">
                            <dt>{it.k}</dt>
                            <dd>{it.v}</dd>
                          </div>
                        ))}
                      </dl>
                    ) : null}
                  </div>
                );
              })}
            </div>
          </section>
        </React.Fragment>
      ))}
    </div>
  );
};
