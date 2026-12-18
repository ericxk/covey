/**
 * 方案 A 宿主原生底部提案确认卡（严格挂载在沙箱 iframe 之外的 React 原生 DOM，插件 CSS/JS 无法触碰）：
 * - 标明来源插件与目标话题路由（空闲新一轮 / 运行中补充或排队 / 待答问题卡强制排队保护）；
 * - 完整预览正文与可选结构化 JSON 参数，支持用户附言（兼容中文输入法 isComposing）；
 * - 提供「直接发送」「放入输入框」「取消」三颗原生动作按钮。
 */
import React, { useEffect, useState } from 'react';
import { Shield } from 'lucide-react';
import type { PanelProposal } from './panelDoc';
import { isHighRiskProposal } from './panelModel';

/** 新提案出现或切换后的防误触锁定时间（毫秒），防止插件趁用户点击瞬间弹出或换包诱发误发送 */
export const PANEL_CONFIRM_LOCK_MS = 900;

export interface PanelConfirmDockProps {
  proposal: PanelProposal;
  panelTitle: string;
  topicCode: string;
  topicRunning: boolean;
  pendingQuestion: boolean;
  readOnly: boolean;
  sending: boolean;
  errorText: string;
  onSend: (note: string, queueAfterTurn: boolean) => void;
  onDraft: (note: string) => void;
  onCancel: () => void;
}

export const PanelConfirmDock: React.FC<PanelConfirmDockProps> = ({
  proposal,
  panelTitle,
  topicCode,
  topicRunning,
  pendingQuestion,
  readOnly,
  sending,
  errorText,
  onSend,
  onDraft,
  onCancel,
}) => {
  const [note, setNote] = useState<string>('');
  const [expanded, setExpanded] = useState<boolean>(false);
  const [queueAfterTurn, setQueueAfterTurn] = useState<boolean>(false);
  const [armed, setArmed] = useState<boolean>(false);

  useEffect(() => {
    setArmed(false);
    const timer = window.setTimeout(() => setArmed(true), PANEL_CONFIRM_LOCK_MS);
    return () => window.clearTimeout(timer);
  }, [proposal.proposalId]);

  const highRisk: boolean = isHighRiskProposal(proposal);
  const isLongPreview: boolean = proposal.promptText.length > 260 || proposal.promptText.split('\n').length > 5;
  const routeLabel: string = pendingQuestion
    ? `发往 ${topicCode} · 排在当前问题卡之后`
    : topicRunning
      ? queueAfterTurn
        ? `发往 ${topicCode} · 排在当前执行轮之后`
        : `发往 ${topicCode} · 送入当前执行轮`
      : `发往 ${topicCode} · 作为新一轮消息发出`;

  const handleNoteKeyDown = (ev: React.KeyboardEvent<HTMLInputElement>): void => {
    if (ev.key !== 'Enter' || ev.nativeEvent.isComposing || ev.keyCode === 229 || ev.nativeEvent.keyCode === 229 || ev.shiftKey) return;
    if (readOnly || sending || !armed) return;
    ev.preventDefault();
    onSend(note, queueAfterTurn);
  };

  return (
    <div className="pa-bottom">
      <section
        className="pa-confirm-dock"
        role="region"
        aria-label="宿主原生写动作确认"
        data-testid="panel-confirm-dock"
      >
        <div className="pa-confirm-head">
          <span className="pa-confirm-origin">
            <Shield strokeWidth={1.8} aria-hidden="true" />
            <span>宿主原生确认 · 来自「{panelTitle}」</span>
          </span>
          <p className="pa-confirm-title">{proposal.title}</p>
          <div className="pa-confirm-route">{routeLabel}</div>
        </div>

        {readOnly ? (
          <div className="pa-confirm-guard" data-testid="panel-confirm-ro-guard">
            当前话题处于只读状态，已禁用发回话题动作。
          </div>
        ) : pendingQuestion ? (
          <div className="pa-confirm-guard" data-testid="panel-confirm-queue-guard">
            当前有问题卡待处理，本条将自动按排队模式（delivery: queue）发送，不会顶替你的答题。
          </div>
        ) : null}

        {highRisk ? (
          <div className="pa-confirm-guard" data-testid="panel-confirm-risk-guard">
            提示：涉及停跑、删除或高危改动，发出后仍由助手按 Covey 高危护栏核对，不会绕过审批。
          </div>
        ) : null}

        {errorText ? (
          <div className="pa-confirm-guard is-err" role="alert" data-testid="panel-confirm-error">
            {errorText}
          </div>
        ) : null}

        <div className={`pa-confirm-preview${expanded ? ' is-expanded' : ''}`} data-testid="panel-confirm-preview">
          {proposal.promptText}
        </div>

        {isLongPreview ? (
          <button
            type="button"
            className="pa-confirm-expand"
            onClick={() => setExpanded((v: boolean) => !v)}
          >
            {expanded ? '收起正文预览' : '展开完整正文'}
          </button>
        ) : null}

        {proposal.structured ? (
          <details className="pa-confirm-details">
            <summary>查看附带结构化参数（JSON）</summary>
            <pre className="pa-raw-log">{JSON.stringify(proposal.structured, null, 2)}</pre>
          </details>
        ) : null}

        {!readOnly && topicRunning && !pendingQuestion ? (
          <label className="pa-confirm-queue-opt">
            <input
              type="checkbox"
              checked={queueAfterTurn}
              disabled={sending}
              onChange={(ev: React.ChangeEvent<HTMLInputElement>) => setQueueAfterTurn(ev.target.checked)}
            />
            <span>排在当前执行轮之后再跑（不插进本轮）</span>
          </label>
        ) : null}

        <input
          type="text"
          className="pa-confirm-note"
          data-testid="panel-confirm-note"
          placeholder="可选：补一句给助手的说明（不会发给插件）"
          value={note}
          disabled={sending}
          onChange={(ev: React.ChangeEvent<HTMLInputElement>) => setNote(ev.target.value)}
          onKeyDown={handleNoteKeyDown}
        />

        <div className="pa-confirm-acts">
          <button
            type="button"
            className="btn pri"
            data-testid="panel-confirm-send"
            data-armed={armed ? '1' : '0'}
            disabled={readOnly || sending || !armed}
            onClick={() => onSend(note, queueAfterTurn)}
          >
            {sending ? '发送中…' : !armed ? '确认内容…' : '直接发送'}
          </button>
          <button
            type="button"
            className="btn"
            data-testid="panel-confirm-draft"
            disabled={readOnly || sending}
            onClick={() => onDraft(note)}
          >
            放入输入框
          </button>
          <button
            type="button"
            className="btn"
            data-testid="panel-confirm-cancel"
            disabled={sending}
            onClick={onCancel}
          >
            取消
          </button>
        </div>
      </section>
    </div>
  );
};
