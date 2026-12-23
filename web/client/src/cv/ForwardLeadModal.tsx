/**
 * 网页工作台消息级「转给负责人」弹窗：
 * 选择任意可用专项的负责人，带上可选附言和该轮已同步的历史图片（经 reuse_images 免重传），直接发到负责人对话。
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Send, Sparkles, Trash2 } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { toast } from 'sonner';
import {
  BRANCH_DISCARD_REASON_MAX,
  BRANCH_MERGE_TEXT_MAX,
  type BranchDistillResult,
  type BranchMergeMode,
  type SnapshotProject,
  type SnapshotTopic,
  type TopicBranchOrigin,
} from '@shared/api.interface';
import { newOpId, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { Dialog, DialogContent } from '@/components/ui/dialog';
import { RouteCloseGuard } from '@/components/ui/portal';
import { branchOriginEnded, branchOriginLabel, branchOriginPath, branchOriginWord } from './branchContext';
import { topicAllows } from './groups';
import { isRunning, isWaiting } from './lib';
import { usePaneNavigate } from './PaneContext';
import { sendOp } from './sendOp';
import { buildBringBackPayload, buildForwardToLeadPayload, selectableLeadProjects, type ShareRound } from './shareFormat';
import { TopicChip, TopicText } from './TopicChip';
import { canDo } from './webOps';
import './share.css';

export interface ForwardLeadModalProps {
  sourceTitle: string;
  round: ShareRound;
  onClose: () => void;
}

export const ForwardLeadModal: React.FC<ForwardLeadModalProps> = ({ sourceTitle, round, onClose }) => {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { data: snap } = useSnapshot();
  const [query, setQuery] = useState<string>('');
  const [selectedKey, setSelectedKey] = useState<string>('');
  const [note, setNote] = useState<string>('');
  const [includeOwner, setIncludeOwner] = useState<boolean>(round.owner.length > 0);
  const [sending, setSending] = useState<boolean>(false);

  const projects = useMemo(
    () => selectableLeadProjects(snap?.projects ?? [], query),
    [snap?.projects, query],
  );

  const chosen: SnapshotProject | undefined = useMemo(
    () => projects.find((p) => p.key === selectedKey) ?? projects[0],
    [projects, selectedKey],
  );

  const payload = useMemo(
    () => buildForwardToLeadPayload([round], note, sourceTitle, includeOwner),
    [round, note, sourceTitle, includeOwner],
  );

  const submit = async (): Promise<void> => {
    if (!chosen?.lead_topic_key || sending) return;
    setSending(true);
    try {
      const res = await sendOp(
        {
          op_id: newOpId(),
          kind: 'say',
          topic_key: chosen.lead_topic_key,
          payload: {
            text: payload.text,
            ...(payload.reuseImages.length ? { reuse_images: payload.reuseImages } : {}),
          },
        },
        qc,
      );
      if (res.phase === 'done') {
        const dest = `/projects/${encodeURIComponent(chosen.key)}`;
        toast.success(`已转发给「${chosen.title}」负责人`, {
          action: { label: '去查看', onClick: () => navigate(dest) },
        });
        onClose();
      } else {
        toast.error(res.message || '转发失败，请稍后重试');
      }
    } finally {
      setSending(false);
    }
  };

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
        <DialogContent
          title="转发给专项负责人"
          size="md"
          noPadding
          className="shm-card shm-card-bui"
          aria-label="转发给专项负责人"
        >
          <div className="shm-body">
            <div className="shm-field">
              <label className="shm-label" htmlFor="fl-q">选择专项</label>
              <input
                id="fl-q"
                className="shm-in"
                value={query}
                placeholder="搜索专项名称或目标…"
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>

            <div className="shm-list">
              {projects.length ? projects.map((p) => (
                <button
                  key={p.key}
                  type="button"
                  className={`shm-row${chosen?.key === p.key ? ' on' : ''}`}
                  onClick={() => setSelectedKey(p.key)}
                >
                  <div className="shm-row-main">
                    <div className="shm-row-title">{p.title}</div>
                    {p.goal ? <div className="shm-row-sub">{p.goal}</div> : null}
                  </div>
                  <span className="shm-note">{p.status}</span>
                </button>
              )) : <p className="shm-note">没有找到可接收转发的专项</p>}
            </div>

            <div className="shm-field">
              <div className="shm-label">
                <span>附言（可选）</span>
                {round.owner.length > 0 ? (
                  <label className="shm-pick">
                    <input type="checkbox" checked={includeOwner} onChange={(e) => setIncludeOwner(e.target.checked)} />
                    <span>一并带上原提问</span>
                  </label>
                ) : null}
              </div>
              <textarea
                className="shm-ta"
                value={note}
                placeholder="写一句交代，比如：帮我拆成话题跟进一下（可不填）"
                onChange={(e) => setNote(e.target.value)}
              />
            </div>

            <p className="shm-note">
              将转发约 {payload.text.length} 字正文{payload.reuseImages.length ? `，并自动附带 ${payload.reuseImages.length} 张历史图片（免重传）` : ''}。
            </p>
          </div>

          <div className="shm-foot">
            <button type="button" className="shm-btn" onClick={onClose}>取消</button>
            <button type="button" className="shm-btn pri" disabled={!chosen || sending} onClick={() => void submit()}>
              <Send /> {sending ? '转发中…' : chosen ? `发给「${chosen.title}」负责人` : '发给负责人'}
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};

export interface BringBackTopicModalProps {
  /** 当前支线话题 key（用于按需提炼与 branch_merge） */
  sourceTopicKey?: string;
  sourceTitle: string;
  target: TopicBranchOrigin;
  /** 从单轮「带回」进入时传该轮；从支线页头「提炼并回」进入时可省略，打开后自动提炼草稿 */
  round?: ShareRound | null;
  /** 打开后是否自动调用 branch_distill 填充可编辑草稿 */
  autoDistill?: boolean;
  onClose: () => void;
}

/** 支线结论提炼与并回原话题弹窗：支持一键提炼 300–600 字可编辑草稿，并选择附入下一轮背景或立即排队续跑。 */
export const BringBackTopicModal: React.FC<BringBackTopicModalProps> = ({
  sourceTopicKey,
  sourceTitle,
  target,
  round = null,
  autoDistill = false,
  onClose,
}) => {
  const qc = useQueryClient();
  const paneNav = usePaneNavigate();
  const { data: snap } = useSnapshot();
  const settingsOps = useSettings().data?.data?.ops;
  const sourceTopic: SnapshotTopic | undefined = useMemo(
    () => (sourceTopicKey ? (snap?.topics ?? []).find((item: SnapshotTopic) => item.key === sourceTopicKey) : undefined),
    [snap?.topics, sourceTopicKey],
  );
  const sourceBlocked: boolean = Boolean(
    sourceTopicKey
    && (!sourceTopic || sourceTopic.branch?.state === 'discarded' || sourceTopic.caps?.readonly_reason || sourceTopic.kind !== 'topic'),
  );
  const supportsDistill: boolean = Boolean(
    sourceTopicKey && !sourceBlocked && canDo(settingsOps, 'branch_distill') && topicAllows(sourceTopic, 'branch_distill'),
  );
  const supportsMerge: boolean = Boolean(
    sourceTopicKey && !sourceBlocked && canDo(settingsOps, 'branch_merge') && topicAllows(sourceTopic, 'branch_merge'),
  );
  // 仅旧版 Bridge（全局 ops 不含 branch_merge 但支持 say）才回退 say 路径，严禁新版 Bridge 上无权/已舍弃支线走 say 旁路
  const legacySayFallback: boolean = Boolean(
    !sourceBlocked && !canDo(settingsOps, 'branch_merge') && canDo(settingsOps, 'say') && topicAllows(sourceTopic, 'say'),
  );
  const canSubmitBringBack: boolean = supportsMerge || legacySayFallback;

  const [includeOwner, setIncludeOwner] = useState<boolean>(
    Boolean(round && round.owner.length > 0 && !String(round.agent?.body || '').trim()),
  );
  const [mode, setMode] = useState<BranchMergeMode>(supportsMerge ? 'next_turn' : 'immediate');
  const modeTouchedRef = useRef<boolean>(false);
  const [sending, setSending] = useState<boolean>(false);
  const [distilling, setDistilling] = useState<boolean>(false);
  const [distillHint, setDistillHint] = useState<string>('');
  const [distillIsFallback, setDistillIsFallback] = useState<boolean>(false);

  const initialRoundPayload = useMemo(
    () => (round ? buildBringBackPayload([round], '', sourceTitle, includeOwner) : { text: '', reuseImages: [] as string[] }),
    [round, sourceTitle, includeOwner],
  );
  const [draft, setDraft] = useState<string>(() => (round ? initialRoundPayload.text : ''));
  const editedRef = useRef<boolean>(false);
  const unmountedRef = useRef<boolean>(false);
  const distillSeqRef = useRef<number>(0);
  const manualEditDuringDistillRef = useRef<boolean>(false);

  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      distillSeqRef.current += 1;
    };
  }, []);

  // settings 异步到达后若支持 branch_merge 且用户尚未手选方式，自动切到默认的「附入下一轮背景」
  useEffect(() => {
    if (supportsMerge && !modeTouchedRef.current) {
      setMode('next_turn');
    }
  }, [supportsMerge]);

  useEffect(() => {
    if (round && !editedRef.current && !distillHint) {
      setDraft(initialRoundPayload.text);
    }
  }, [round, initialRoundPayload.text, distillHint]);

  const originTopic: SnapshotTopic | undefined = useMemo(
    () => (snap?.topics ?? []).find((item: SnapshotTopic) => item.key === target.key),
    [snap?.topics, target.key],
  );
  const originLabel: string = branchOriginLabel(target);
  const originWord: string = branchOriginWord(target);
  // 负责人对话写明是哪个专项的（来源里的标题就是专项名），和话题页「来自」一样
  const originTitle: string = target.kind
    ? [originLabel, target.title].filter(Boolean).join(' · ')
    : originTopic?.title || target.title || originLabel;
  const originMissing: boolean = !originTopic;
  const originRetired: boolean = Boolean(originTopic?.caps?.readonly_reason);
  const originEnded: boolean = branchOriginEnded(target, snap?.projects);
  const originReadOnly: boolean = originMissing || originRetired || originEnded || Boolean(originTopic && !topicAllows(originTopic, 'say'));
  const originWaiting: boolean = Boolean(originTopic && isWaiting(originTopic));
  const originRunning: boolean = Boolean(originTopic && isRunning(originTopic));

  const runDistill = useCallback(async (source: 'auto' | 'manual' = 'manual'): Promise<void> => {
    if (!sourceTopicKey || !supportsDistill) return;
    const seq: number = distillSeqRef.current + 1;
    distillSeqRef.current = seq;
    manualEditDuringDistillRef.current = false;
    setDistilling(true);
    setDistillHint('');
    setDistillIsFallback(false);
    try {
      const res = await sendOp(
        {
          op_id: newOpId(),
          kind: 'branch_distill',
          topic_key: sourceTopicKey,
          payload: {},
        },
        qc,
        undefined,
        () => unmountedRef.current || distillSeqRef.current !== seq,
        75_000,
      );
      if (unmountedRef.current || distillSeqRef.current !== seq) return;
      const data = res.data as BranchDistillResult | undefined;
      if (res.phase === 'done' && data && data.ok && data.text) {
        if (manualEditDuringDistillRef.current) {
          setDistillHint('你已手动编辑草稿，已保留当前内容（如需覆盖可点「重新提炼」）');
        } else {
          editedRef.current = true;
          setDraft(data.text);
          if (data.fallback) {
            setDistillIsFallback(true);
            setDistillHint(data.fallback_reason || '已按最近结论整理初稿，可直接修改');
          } else {
            const rCount: number = data.rounds ?? 0;
            setDistillHint(rCount > 0 ? `已提炼 ${rCount} 轮支线对话，可直接删改` : '已提炼支线结论，可直接删改');
          }
        }
      } else {
        const msg: string = res.phase === 'timeout'
          ? '提炼等待超时，可以直接手动填写或点「重新提炼」'
          : (res.message || '未能提炼支线结论，可以直接手动填写');
        setDistillIsFallback(true);
        setDistillHint(msg);
      }
    } finally {
      if (!unmountedRef.current && distillSeqRef.current === seq) {
        setDistilling(false);
      }
    }
  }, [sourceTopicKey, supportsDistill, qc]);

  const autoRanRef = useRef<boolean>(false);
  useEffect(() => {
    if (autoDistill && supportsDistill && !originEnded && !autoRanRef.current) {
      autoRanRef.current = true;
      if (!editedRef.current) {
        void runDistill('auto');
      }
    }
  }, [autoDistill, supportsDistill, originEnded, runDistill]);

  const trimmedDraft: string = draft.trim();
  const draftChars: number = Array.from(trimmedDraft).length;
  const tooLong: boolean = draftChars > BRANCH_MERGE_TEXT_MAX;
  const effectiveMode: BranchMergeMode = supportsMerge ? mode : 'immediate';

  const submit = async (): Promise<void> => {
    if (originReadOnly || !canSubmitBringBack || sending || distilling || !trimmedDraft || tooLong) return;
    setSending(true);
    try {
      const reuseImages: string[] = round ? initialRoundPayload.reuseImages : [];
      const res = supportsMerge && sourceTopicKey
        ? await sendOp(
            {
              op_id: newOpId(),
              kind: 'branch_merge',
              topic_key: sourceTopicKey,
              payload: {
                text: trimmedDraft,
                mode: effectiveMode,
                ...(reuseImages.length ? { reuse_images: reuseImages } : {}),
              },
            },
            qc,
          )
        : legacySayFallback
          ? await sendOp(
              {
                op_id: newOpId(),
                kind: 'say',
                topic_key: target.key,
                payload: {
                  text: trimmedDraft,
                  delivery: 'queue' as const,
                  ...(reuseImages.length ? { reuse_images: reuseImages } : {}),
                },
              },
              qc,
            )
          : { phase: 'failed' as const, message: `当前支线不支持并回${originWord}` };
      if (res.phase === 'done') {
        const dest = branchOriginPath(target);
        toast.success(
          effectiveMode === 'next_turn'
            ? `已附入 ${originLabel} 下一轮背景`
            : `已发给 ${originLabel} 继续`,
          { action: { label: `去${originWord}看`, onClick: () => paneNav(dest) } },
        );
        onClose();
      } else {
        toast.error(res.message || `并回${originWord}没成功，请稍后重试`);
      }
    } finally {
      setSending(false);
    }
  };

  const originSub: string = originEnded
    ? `专项已经结束，${originWord}只读，不能并回；需要留下的结论请先复制出来`
    : originMissing
      ? `${originWord}不在当前列表中（可能已归档），请先打开${originWord}确认状态后再并回`
      : originRetired
        ? `${originWord}已停用只读，不能直接并回`
        : originReadOnly
          ? `${originWord}当前只读，不能并回`
          : originWaiting
            ? `${originWord}在等你确认问题；选“立即发给${originWord}继续”会自动排队等回答完再跑`
            : originRunning
              ? `${originWord}正在运行；选“附入下一轮背景”不打断它，选“立即继续”会排在当前轮后`
              : `${originWord}当前空闲，两种并回方式都可用`;

  const immediateDesc: string = originWaiting
    ? `${originWord}正在等你确认问题，发送后会自动排在问题处理完再继续`
    : originRunning
      ? `${originWord}正在运行，发送后会自动排在当前轮次之后继续`
      : `发送后立即让${originWord}开启新一轮继续推进`;

  const submitLabel: string = sending
    ? '并回中…'
    : effectiveMode === 'next_turn'
      ? `附入 ${originLabel} 下一轮背景`
      : originWaiting || originRunning
        ? `排队发给 ${originLabel} 继续`
        : `立即发给 ${originLabel} 继续`;

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
        <DialogContent
          title={`把结论并回 ${originLabel}`}
          size="md"
          noPadding
          className="shm-card shm-card-bui"
          aria-label={`把结论并回 ${originLabel}`}
          data-testid="bring-back-modal"
        >
          <div className="shm-body">
            <div className="shm-field">
              <div className="shm-label">{target.kind ? '并回到' : '目标原话题'}</div>
              <div className="shm-row shm-row-static" data-testid="bring-back-target">
                <div className="shm-row-main">
                  <div className="shm-row-title">
                    {target.number ? (
                      <>
                        <TopicChip number={target.number} topicKey={target.key} />{' · '}
                      </>
                    ) : null}
                    <TopicText text={originTitle} />
                  </div>
                  <div className="shm-row-sub is-whole" data-testid="bring-back-status">{originSub}</div>
                </div>
                {originTopic?.state ? <span className="shm-note">{originTopic.state}</span> : null}
              </div>
            </div>

            <div className="shm-field">
              <div className="shm-label">
                <span>结论草稿（可自由编辑）</span>
                <div className="shm-distill-bar">
                  {round && round.owner.length > 0 && !distillHint ? (
                    <label className="shm-pick">
                      <input
                        type="checkbox"
                        checked={includeOwner}
                        onChange={(e) => setIncludeOwner(e.target.checked)}
                        data-testid="bring-back-include-owner"
                      />
                      <span>带上原提问</span>
                    </label>
                  ) : null}
                  {supportsDistill ? (
                    <button
                      type="button"
                      className="shm-distill-btn"
                      disabled={distilling || sending}
                      onClick={() => void runDistill('manual')}
                      data-testid="bring-back-distill-btn"
                    >
                      <Sparkles size={13} aria-hidden="true" />
                      <span>{distilling ? '提炼中…' : distillHint ? '重新提炼' : '提炼结论'}</span>
                    </button>
                  ) : null}
                </div>
              </div>
              <textarea
                className="shm-ta shm-ta-tall"
                value={draft}
                placeholder={
                  distilling
                    ? '正在把支线探索压成 300–600 字结论草稿…'
                    : supportsDistill
                      ? `点右上角「提炼结论」自动生成 300–600 字初稿，或直接写下要带回${originWord}的结论`
                      : `写下要带回${originWord}的结论或摘要`
                }
                onChange={(e) => {
                  editedRef.current = true;
                  if (distilling) manualEditDuringDistillRef.current = true;
                  setDraft(e.target.value);
                }}
                data-testid="bring-back-editor"
              />
              <div className="shm-distill-meta">
                <span
                  className={`shm-distill-hint${tooLong ? ' is-err' : distillIsFallback ? ' is-warn' : ''}`}
                  data-testid="bring-back-distill-hint"
                >
                  {tooLong
                    ? supportsDistill
                      ? `已超出 ${BRANCH_MERGE_TEXT_MAX} 字上限，请精简或点「提炼结论」压缩后再并回`
                      : `已超出 ${BRANCH_MERGE_TEXT_MAX} 字上限，请精简后再带回`
                    : distilling
                      ? '正在跨轮次提炼支线结论…'
                      : (() => {
                          const imgCount: number = round ? initialRoundPayload.reuseImages.length : 0;
                          const imgSuffix: string = imgCount ? `（将自动附带 ${imgCount} 张历史图片）` : '';
                          if (distillHint) return `${distillHint}${imgSuffix}`;
                          return imgCount
                            ? `将自动附带 ${imgCount} 张历史图片（免重传）`
                            : '建议控制在 300–600 字，只留结论、依据与下一步';
                        })()}
                </span>
                <span className={`shm-note${tooLong ? ' is-err' : ''}`} data-testid="bring-back-char-count">
                  {draftChars} / {BRANCH_MERGE_TEXT_MAX} 字
                </span>
              </div>
            </div>

            {supportsMerge && !originEnded ? (
              <div className="shm-field">
                <div className="shm-label">并回方式</div>
                <div className="shm-modes" role="radiogroup" aria-label="选择并回方式">
                  <button
                    type="button"
                    role="radio"
                    aria-checked={effectiveMode === 'next_turn'}
                    className={`shm-mode${effectiveMode === 'next_turn' ? ' is-on' : ''}`}
                    onClick={() => {
                      modeTouchedRef.current = true;
                      setMode('next_turn');
                    }}
                    data-testid="bring-back-mode-next"
                  >
                    <span className="shm-mode-dot" aria-hidden="true" />
                    <span className="shm-mode-main">
                      <span className="shm-mode-t">附入{originWord}下一轮背景（不立刻重跑）</span>
                      <span className="shm-mode-s">只挂到{originWord}背景，等你下次在{originWord}发话时自动带上</span>
                    </span>
                  </button>
                  <button
                    type="button"
                    role="radio"
                    aria-checked={effectiveMode === 'immediate'}
                    className={`shm-mode${effectiveMode === 'immediate' ? ' is-on' : ''}`}
                    onClick={() => {
                      modeTouchedRef.current = true;
                      setMode('immediate');
                    }}
                    data-testid="bring-back-mode-immediate"
                  >
                    <span className="shm-mode-dot" aria-hidden="true" />
                    <span className="shm-mode-main">
                      <span className="shm-mode-t">立即发给{originWord}继续</span>
                      <span className="shm-mode-s">{immediateDesc}</span>
                    </span>
                  </button>
                </div>
              </div>
            ) : null}
          </div>

          <div className="shm-foot">
            <button type="button" className="shm-btn" onClick={onClose}>取消</button>
            {originMissing && !originEnded ? (
              <button
                type="button"
                className="shm-btn"
                onClick={() => {
                  onClose();
                  paneNav(branchOriginPath(target));
                }}
                data-testid="bring-back-open-origin"
              >
                去{originWord}确认
              </button>
            ) : null}
            <button
              type="button"
              className="shm-btn pri"
              disabled={originReadOnly || !canSubmitBringBack || sending || distilling || !trimmedDraft || tooLong}
              onClick={() => void submit()}
              data-testid="bring-back-submit"
            >
              <Send /> {submitLabel}
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};

export interface DiscardBranchModalProps {
  sourceTopicKey: string;
  sourceLabel: string;
  target: TopicBranchOrigin;
  onClose: () => void;
  onDiscarded?: () => void;
}

/** 支线一键舍弃确认弹窗：归档收起支线不污染主线，可选顺手记一句不采纳原因给原话题参考。 */
export const DiscardBranchModal: React.FC<DiscardBranchModalProps> = ({
  sourceTopicKey,
  sourceLabel,
  target,
  onClose,
  onDiscarded,
}) => {
  const qc = useQueryClient();
  const [reason, setReason] = useState<string>('');
  const [sending, setSending] = useState<boolean>(false);
  const originLabel: string = branchOriginLabel(target);
  const reasonChars: number = Array.from(reason.trim()).length;

  const confirmDiscard = async (): Promise<void> => {
    if (sending) return;
    setSending(true);
    try {
      const cleanReason: string = reason.trim();
      const res = await sendOp(
        {
          op_id: newOpId(),
          kind: 'branch_discard',
          topic_key: sourceTopicKey,
          payload: cleanReason ? { reason: cleanReason } : {},
        },
        qc,
      );
      if (res.phase === 'done') {
        toast.success(cleanReason ? `已舍弃 ${sourceLabel}，不采纳原因已记入 ${originLabel} 参考` : `已舍弃并归档收起 ${sourceLabel}`);
        onClose();
        onDiscarded?.();
      } else {
        toast.error(res.message || '舍弃支线没成功，请稍后重试');
      }
    } finally {
      setSending(false);
    }
  };

  return (
    <>
      <RouteCloseGuard open onClose={onClose} />
      <Dialog open onOpenChange={(next) => { if (!next) onClose(); }}>
        <DialogContent
          title={`舍弃支线 ${sourceLabel}`}
          size="sm"
          noPadding
          className="shm-card shm-card-bui"
          aria-label={`舍弃支线 ${sourceLabel}`}
          data-testid="discard-branch-modal"
        >
          <div className="shm-body">
            <p className="shm-note">
              舍弃后这条支线会归档收起、不再占侧栏列表，也不会污染{' '}
              {target.number ? <TopicChip number={target.number} topicKey={target.key} /> : originLabel}
              ；如果正在执行会先自动停掉，后续仍可在搜索里查回。
            </p>
            <div className="shm-field">
              <div className="shm-label">
                <span>
                  顺手记一句不采纳原因给{' '}
                  {target.number ? <TopicChip number={target.number} topicKey={target.key} /> : originLabel} 参考（可选）
                </span>
                <span className="shm-note">{reasonChars} / {BRANCH_DISCARD_REASON_MAX}</span>
              </div>
              <textarea
                className="shm-ta"
                value={reason}
                maxLength={BRANCH_DISCARD_REASON_MAX}
                placeholder={`例如：这个方向的改造成本偏高，已放弃，${branchOriginWord(target)}继续按主方案推进（可留空）`}
                onChange={(e) => setReason(e.target.value)}
                data-testid="discard-branch-reason"
              />
            </div>
          </div>
          <div className="shm-foot">
            <button type="button" className="shm-btn" onClick={onClose}>取消</button>
            <button
              type="button"
              className="shm-btn danger"
              disabled={sending}
              onClick={() => void confirmDiscard()}
              data-testid="discard-branch-submit"
            >
              <Trash2 size={14} aria-hidden="true" /> {sending ? '处理中…' : '确认舍弃'}
            </button>
          </div>
        </DialogContent>
      </Dialog>
    </>
  );
};
