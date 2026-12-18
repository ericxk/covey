/**
 * 手机端插件面板底部抽屉（方案 A）：
 * - 复用 cv/m/Sheet.tsx（Base UI Drawer，swipeDirection="down"，closeOnEscape={false}）；
 * - 默认 65dvh，弹出原生底栏提案确认时平滑抬升至 82dvh（.has-confirm），点右上按钮可切 92dvh 全高（.is-tall）；
 * - 直接继承 .m-sheet 在托管态下的右下浮标与 Home 安全区避让，所有触控按钮 >= 44px。
 */
import React, { useEffect, useState } from 'react';
import { ChevronDown, ChevronUp, X } from 'lucide-react';
import type { SnapshotTopic } from '@shared/api.interface';
import { Sheet } from './m/Sheet';
import { pickActivePanel, resolveTopicPanels, type PanelKeyRef } from './panelModel';
import { useActivePanelForTopic } from './panelStore';
import { SandboxPanelHost } from './SandboxPanelHost';
import './panel.css';

export interface PanelSheetProps {
  open: boolean;
  onClose: () => void;
  topicKey: string;
  topic?: SnapshotTopic;
  readOnly: boolean;
  topicRunning: boolean;
  pendingQuestion: boolean;
  deepLinkPanel?: PanelKeyRef | null;
  turnFilter?: string;
  onSelectPanel?: (panel: PanelKeyRef) => void;
  onClearTurnFilter?: () => void;
}

export const PanelSheet: React.FC<PanelSheetProps> = ({
  open,
  onClose,
  topicKey,
  topic,
  readOnly,
  topicRunning,
  pendingQuestion,
  deepLinkPanel = null,
  turnFilter = '',
  onSelectPanel,
  onClearTurnFilter,
}) => {
  const [expanded, setExpanded] = useState<boolean>(false);
  const [hasProposal, setHasProposal] = useState<boolean>(false);
  const storedPanel = useActivePanelForTopic(topicKey);
  const panels = resolveTopicPanels(topic);
  const active = pickActivePanel(panels, storedPanel, deepLinkPanel);
  const headerTitle: string = active?.title || '插件面板';

  useEffect(() => {
    if (!open) {
      setExpanded(false);
      setHasProposal(false);
    }
  }, [open, topicKey]);

  const sheetClass = `panel-msheet${expanded ? ' is-tall' : ''}${hasProposal ? ' has-confirm' : ''}`;

  return (
    <Sheet
      open={open}
      onClose={onClose}
      className={sheetClass}
      closeOnEscape={false}
    >
      <div className="pa-msheet-hdr" data-testid="panel-msheet-hdr">
        <h2 className="pa-msheet-title" title={headerTitle}>
          {headerTitle}
        </h2>
        <div className="pa-msheet-acts">
          <button
            type="button"
            className="pa-msheet-ic"
            data-testid="panel-msheet-expand"
            aria-label={expanded ? '收起为半屏抽屉' : '展开为全高抽屉'}
            onClick={() => setExpanded((v: boolean) => !v)}
          >
            {expanded ? <ChevronDown aria-hidden="true" /> : <ChevronUp aria-hidden="true" />}
          </button>
          <button
            type="button"
            className="pa-msheet-ic"
            data-testid="panel-msheet-close"
            aria-label="关闭面板抽屉"
            onClick={onClose}
          >
            <X aria-hidden="true" />
          </button>
        </div>
      </div>
      {open ? (
        <SandboxPanelHost
          key={topicKey}
          topicKey={topicKey}
          topic={topic}
          layout="sheet"
          readOnly={readOnly}
          topicRunning={topicRunning}
          pendingQuestion={pendingQuestion}
          deepLinkPanel={deepLinkPanel}
          turnFilter={turnFilter}
          visible={open}
          paused={!open}
          onSelectPanel={onSelectPanel}
          onClearTurnFilter={onClearTurnFilter}
          onProposalChange={setHasProposal}
          onDraftInserted={onClose}
        />
      ) : null}
    </Sheet>
  );
};
