/**
 * 旁栏精读笔记通用内容体（桌面 NoteRail 与手机 NoteSheet 共用一套状态与交互）：
 * - 顶栏：专项话题提供「本话题 | 专项总记」一键切换（独立话题隐藏）、同步状态、飞书文档胶囊、</> 源码切换与关闭；
 * - 冲突护栏：本地 base_rev 冲突三选一（保留本地覆盖并自动备份 / 采用远端 / 合并两版）；
 * - 主编辑区：TipTap 3 所见即所得与 </> 源码无损互切，支持锚点点击回跳原回答；
 * - 底栏：可选未发条目勾选、左配「填入输入框」（不关笔记栏）与「发给 ▾」（当前话题 / 专项负责人 / 管家 / 新开话题），
 *   右配唯一主按钮「汇总发送 (N)」，发后插浅色归档分隔线保留历史。
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  Code2,
  CornerDownLeft,
  ListChecks,
  Maximize2,
  Minimize2,
  RefreshCw,
  Send,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import type { LaunchData, LaunchPayload, NoteScope, SnapshotProject, SnapshotTopic } from '@shared/api.interface';
import { newOpId, useSettings, useSnapshot } from '@client/src/hooks/use-workbench';
import { onDevice } from './launch';
import { launchPayload } from './launchRepos';
import { sendOp } from './sendOp';
import { portalRoot } from './useFloatingPop';
import { NoteEditor } from './NoteEditor';
import { NoteFeishuMenu } from './NoteFeishuMenu';
import {
  applySummaryArchiveToLatest,
  buildSendTargetOptions,
  buildSummaryPayload,
  extractUnsentEntries,
  type NoteAnchorInfo,
  type NoteSendTargetKind,
  type NoteSendTargetOption,
  type UnsentNoteEntry,
} from './noteModel';

export { buildSendTargetOptions, type NoteSendTargetKind, type NoteSendTargetOption };
import {
  fetchNote,
  flushNoteSave,
  resolveLocalNoteConflict,
  selectNoteEntry,
  setNoteScopeForTopic,
  setNoteSourceMode,
  updateNoteMarkdown,
  useNoteEntry,
  useNoteScopeForTopic,
  useNoteSourceMode,
  useNoteStore,
} from './noteStore';

export interface NoteBodyProps {
  topic: SnapshotTopic | undefined;
  topicKey: string;
  topicTitle: string;
  project?: SnapshotProject;
  topicReadOnly?: boolean;
  noteReadOnly?: boolean;
  mobile?: boolean;
  expanded?: boolean;
  onToggleExpand?: () => void;
  onClose?: () => void;
  onInsertComposer: (markdown: string) => void;
  onJumpAnchor: (anchor: NoteAnchorInfo) => void;
  onNavigateTopic?: (topicKey: string) => void;
}

export const NoteBody: React.FC<NoteBodyProps> = ({
  topic,
  topicKey,
  topicTitle,
  project,
  topicReadOnly = false,
  noteReadOnly = false,
  mobile = false,
  expanded = false,
  onToggleExpand,
  onClose,
  onInsertComposer,
  onJumpAnchor,
  onNavigateTopic,
}) => {
  const qc = useQueryClient();
  const { data: snap } = useSnapshot();
  const { data: settings } = useSettings();
  const hasProject: boolean = Boolean(project?.key);
  const scope: NoteScope = useNoteScopeForTopic(topicKey, hasProject);
  const activeKey: string = scope === 'project' && project?.key ? project.key : topicKey;
  const activeReadOnly: boolean = scope === 'topic' ? noteReadOnly : false;
  const entry = useNoteEntry(scope, activeKey);
  const encodingError: boolean = Boolean(entry.meta?.encoding_error);
  const editorReadOnly: boolean = activeReadOnly || !entry.loaded || entry.loading || encodingError;
  const sourceMode: boolean = useNoteSourceMode(scope, activeKey);

  const [excludedIds, setExcludedIds] = useState<ReadOnlySetState>(() => new Set());
  const [pickerOpen, setPickerOpen] = useState<boolean>(false);
  const [targetKind, setTargetKind] = useState<NoteSendTargetKind>('current_topic');
  const [targetMenuOpen, setTargetMenuOpen] = useState<boolean>(false);
  const [targetMenuPos, setTargetMenuPos] = useState<{ bottom: number; left: number } | null>(null);
  const [sending, setSending] = useState<boolean>(false);
  const [encodingBusy, setEncodingBusy] = useState<boolean>(false);
  const targetBtnRef = useRef<HTMLButtonElement>(null);
  const targetMenuRef = useRef<HTMLDivElement>(null);

  // 进入或切换本话题 / 专项总记时拉取权威正文与飞书探测状态
  useEffect(() => {
    if (!activeKey) return;
    void fetchNote(scope, activeKey, qc, { readOnly: activeReadOnly });
  }, [scope, activeKey, qc, activeReadOnly]);

  // 切换笔记对象时重置临时勾选与弹窗
  useEffect(() => {
    setExcludedIds(new Set());
    setPickerOpen(false);
    setTargetMenuOpen(false);
  }, [scope, activeKey]);

  const { entries: unsentEntries } = useMemo(
    () => extractUnsentEntries(entry.markdown),
    [entry.markdown],
  );

  const selectedIds: Set<string> = useMemo(() => {
    const ids = new Set<string>();
    for (const item of unsentEntries) {
      if (!excludedIds.has(item.id)) ids.add(item.id);
    }
    return ids;
  }, [unsentEntries, excludedIds]);

  const summaryPreview = useMemo(
    () => buildSummaryPayload(unsentEntries, selectedIds),
    [unsentEntries, selectedIds],
  );

  const launchData: LaunchData | undefined = settings?.data?.launch;
  const targetOptions: NoteSendTargetOption[] = useMemo(
    () => buildSendTargetOptions({ topic, topicKey, topicReadOnly, project, snap, launchData }),
    [topic, topicKey, topicReadOnly, project, snap, launchData],
  );

  const activeTarget: NoteSendTargetOption | undefined = useMemo(
    () => targetOptions.find((o: NoteSendTargetOption) => o.kind === targetKind) ?? targetOptions[0],
    [targetOptions, targetKind],
  );

  useEffect(() => {
    if (!targetMenuOpen) return undefined;
    const onOutside = (e: PointerEvent): void => {
      const t = e.target as Element | null;
      if (!t) return;
      if (targetMenuRef.current?.contains(t) || targetBtnRef.current?.contains(t)) return;
      setTargetMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent): void => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setTargetMenuOpen(false);
      }
    };
    document.addEventListener('pointerdown', onOutside, true);
    window.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('pointerdown', onOutside, true);
      window.removeEventListener('keydown', onKey, true);
    };
  }, [targetMenuOpen]);

  const defaultDocTitle: string = scope === 'project' && project
    ? `专项「${project.title}」· 精读总记`
    : `${topic?.number ? `T${topic.number} ` : ''}${topicTitle || '话题'} · 精读笔记`;

  const handleToggleEntry = (id: string): void => {
    setExcludedIds((prev: Set<string>) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const handleInsertComposer = (): void => {
    if (!summaryPreview.markdown) {
      toast.message('当前没有可填入的未发笔记条目');
      return;
    }
    onInsertComposer(summaryPreview.markdown);
    toast.success(`已填入 ${summaryPreview.count} 条笔记到输入框`);
  };

  const handleSummarySend = async (): Promise<void> => {
    if (sending || !activeTarget || !entry.loaded) return;
    if (!summaryPreview.markdown || summaryPreview.count === 0) {
      toast.message('当前没有待汇总发送的笔记条目');
      return;
    }
    setSending(true);
    try {
      const text: string = summaryPreview.markdown;
      const sentCount: number = summaryPreview.count;
      const sentRawBlocks: string[] = summaryPreview.sentEntries.map((item: UnsentNoteEntry) => item.rawMarkdown);
      let phase: 'done' | 'timeout' | 'failed' | 'unsent' = 'failed';
      let errMsg = '';

      if (activeTarget.kind === 'new_topic') {
        if (!launchData) {
          toast.error('当前无法读取新建话题配置，请稍后重试');
          return;
        }
        const targetProj: string | undefined = project?.key && launchData.supports_project ? project.key : undefined;
        const payload: LaunchPayload = launchPayload(launchData, launchData.preselect, text, [], onDevice(launchData, launchData.preselect), targetProj);
        const res = await sendOp({ op_id: newOpId(), kind: 'launch', payload: { ...payload } }, qc, undefined, undefined, 90_000);
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          const num: number = Number(/T(\d+)/u.exec(res.message)?.[1] ?? 0);
          const created = num ? snap?.topics.find((x: SnapshotTopic) => x.number === num) : undefined;
          toast.success(res.message || '已按笔记汇总开启新话题', created && onNavigateTopic ? {
            action: { label: '去查看', onClick: () => onNavigateTopic(created.key) },
          } : undefined);
        }
      } else if (activeTarget.targetTopicKey) {
        const payload: Record<string, unknown> = activeTarget.kind === 'butler'
          ? { text, room: true }
          : { text };
        const res = await sendOp(
          { op_id: newOpId(), kind: 'say', topic_key: activeTarget.targetTopicKey, payload },
          qc,
        );
        phase = res.phase;
        errMsg = res.message;
        if (phase === 'done') {
          toast.success(`已汇总发送 ${sentCount} 条给 ${activeTarget.shortLabel}，笔记已留档`);
        }
      }

      if (phase === 'timeout') {
        toast.message(
          activeTarget.kind === 'new_topic'
            ? '已提交待确认：新开话题仍在处理中，请稍后在侧栏确认，避免重复创建'
            : `已提交待确认：汇总消息已进入发件箱，请去 ${activeTarget.shortLabel} 确认是否已发出，避免重复发送`,
        );
        return;
      }

      if (phase !== 'done') {
        toast.error(errMsg || '汇总发送失败，笔记内容已原样保留');
        return;
      }

      // 回执确认后再读取此刻最新正文定位已发条目并插入归档分隔线，保留发送等待期间新增的摘录与编辑
      const latestEntry = selectNoteEntry(useNoteStore.getState(), scope, activeKey);
      const archived = applySummaryArchiveToLatest(latestEntry.markdown, sentRawBlocks, activeTarget.shortLabel, new Date());
      setExcludedIds(new Set());
      setPickerOpen(false);
      updateNoteMarkdown(scope, activeKey, archived.nextMarkdown, qc, {
        external: true,
        readOnly: activeReadOnly,
        immediate: true,
        lastSentAt: Math.floor(Date.now() / 1000),
      });
    } finally {
      setSending(false);
    }
  };

  const handleEncodingReload = async (): Promise<void> => {
    if (encodingBusy) return;
    setEncodingBusy(true);
    try {
      const next = await fetchNote(scope, activeKey, qc, { force: true, readOnly: activeReadOnly });
      if (next.meta?.encoding_error) {
        toast.message('磁盘上的笔记文件仍不是 UTF-8 编码，请转存为 UTF-8 后再试');
      } else if (next.syncStatus !== 'error') {
        toast.success('已按 UTF-8 重新载入笔记');
      }
    } finally {
      setEncodingBusy(false);
    }
  };

  const handleEncodingRepair = async (): Promise<void> => {
    if (encodingBusy) return;
    setEncodingBusy(true);
    try {
      const ok: boolean = await flushNoteSave(scope, activeKey, qc, { force: true });
      if (ok) {
        toast.success('已备份原文件并修复为 UTF-8 编码');
      } else {
        toast.error(selectNoteEntry(useNoteStore.getState(), scope, activeKey).syncError || '修复笔记编码失败，请稍后重试');
      }
    } finally {
      setEncodingBusy(false);
    }
  };

  const syncWord: string = entry.syncStatus === 'loading'
    ? '载入中…'
    : entry.syncStatus === 'saving'
      ? '保存中…'
      : entry.syncStatus === 'conflict'
        ? '有冲突'
        : entry.syncStatus === 'error'
          ? '待重试'
          : encodingError
            ? '编码异常'
            : entry.dirty
              ? '待同步'
              : entry.loaded
                ? '已保存'
                : '';
  const syncStatusTone: string = encodingError && entry.syncStatus !== 'loading' && entry.syncStatus !== 'saving'
    ? 'conflict'
    : entry.syncStatus;

  return (
    <div className={`nr-body${mobile ? ' is-mobile' : ''}`} data-testid="note-body">
      <div className="nr-head">
        <div className="nr-head-l">
          {hasProject ? (
            <div className="nr-seg" role="tablist" aria-label="笔记归属范围">
              <button
                type="button"
                role="tab"
                aria-selected={scope === 'topic'}
                className={`nr-seg-btn short${scope === 'topic' ? ' is-on' : ''}`}
                data-testid="note-scope-topic"
                onClick={() => setNoteScopeForTopic(topicKey, 'topic')}
              >
                本话题
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={scope === 'project'}
                className={`nr-seg-btn short${scope === 'project' ? ' is-on' : ''}`}
                data-testid="note-scope-project"
                onClick={() => setNoteScopeForTopic(topicKey, 'project')}
              >
                专项总记
              </button>
            </div>
          ) : (
            <span className="nr-head-ttl">精读笔记</span>
          )}
          {syncWord ? (
            entry.syncStatus === 'error' ? (
              <button
                type="button"
                className="nr-sync is-err short"
                data-testid="note-sync-retry"
                title={entry.syncError || (entry.loaded ? '点击重试同步' : '点击重试加载')}
                onClick={() => {
                  if (!entry.loaded) void fetchNote(scope, activeKey, qc, { force: true, readOnly: activeReadOnly });
                  else void flushNoteSave(scope, activeKey, qc);
                }}
              >
                <RefreshCw strokeWidth={1.6} aria-hidden="true" />
                <span>{syncWord}</span>
              </button>
            ) : (
              <span className={`nr-sync is-${syncStatusTone} short`} data-testid="note-sync-status">
                {syncWord}
              </span>
            )
          ) : null}
        </div>

        <div className="nr-head-r">
          <NoteFeishuMenu
            scope={scope}
            targetKey={activeKey}
            entry={entry}
            defaultTitle={defaultDocTitle}
            readOnly={activeReadOnly}
            mobile={mobile}
          />
          <button
            type="button"
            className={`nr-ic-btn${sourceMode ? ' is-on' : ''}`}
            data-testid="note-source-toggle"
            aria-pressed={sourceMode}
            aria-label={sourceMode ? '切回富文本编辑' : '切换 Markdown 源码'}
            title={sourceMode ? '切回富文本编辑' : '切换 Markdown 源码'}
            onClick={() => setNoteSourceMode(scope, activeKey, !sourceMode)}
          >
            <Code2 strokeWidth={1.6} aria-hidden="true" />
          </button>
          {mobile && onToggleExpand ? (
            <button
              type="button"
              className="nr-ic-btn"
              data-testid="note-sheet-expand"
              aria-label={expanded ? '恢复半屏高度' : '展开全屏高度'}
              title={expanded ? '恢复半屏' : '展开全屏'}
              onClick={onToggleExpand}
            >
              {expanded ? <Minimize2 strokeWidth={1.6} aria-hidden="true" /> : <Maximize2 strokeWidth={1.6} aria-hidden="true" />}
            </button>
          ) : null}
          {!mobile && onClose ? (
            <button
              type="button"
              className="nr-ic-btn"
              data-testid="note-rail-close"
              aria-label="关闭笔记边栏"
              title="关闭笔记"
              onClick={onClose}
            >
              <X strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>
      </div>

      {activeReadOnly ? (
        <div className="nr-notice" role="note" data-testid="note-readonly-notice">
          机器人已不在该群，当前话题笔记仅支持查看与复制。
        </div>
      ) : null}

      {entry.syncStatus === 'error' && entry.syncError ? (
        <div className="nr-errbar" role="alert" data-testid="note-sync-error">
          <span>{entry.syncError}</span>
          <button
            type="button"
            className="btn sm"
            onClick={() => {
              if (!entry.loaded) void fetchNote(scope, activeKey, qc, { force: true, readOnly: activeReadOnly });
              else void flushNoteSave(scope, activeKey, qc);
            }}
          >
            {entry.loaded ? '重试保存' : '重试加载'}
          </button>
        </div>
      ) : null}

      {encodingError ? (
        <div className="nr-conflict" role="alert" data-testid="note-encoding-error">
          <div className="nr-conflict-h">
            <AlertTriangle strokeWidth={1.7} aria-hidden="true" />
            <span>笔记文件不是 UTF-8 编码</span>
          </div>
          <p className="nr-conflict-tx">
            磁盘上的 note.md 无法按 UTF-8 解码，当前已锁定编辑以防直接覆盖。请将原文件转存为 UTF-8 后点击“重新加载”，或点下方按钮在本机备份原文件后重置为 UTF-8。
          </p>
          <div className="nr-conflict-acts">
            <button
              type="button"
              className="btn sm pri"
              data-testid="note-encoding-reload"
              disabled={entry.loading || encodingBusy}
              onClick={() => void handleEncodingReload()}
            >
              重新加载
            </button>
            {!activeReadOnly ? (
              <button
                type="button"
                className="btn sm"
                data-testid="note-encoding-repair"
                disabled={entry.loading || encodingBusy}
                onClick={() => void handleEncodingRepair()}
              >
                {entry.markdown.trim() ? '备份原文件并覆盖为当前内容' : '备份原文件并重置'}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {entry.localConflict ? (
        <div className="nr-conflict" role="alert" data-testid="note-local-conflict">
          <div className="nr-conflict-h">
            <AlertTriangle strokeWidth={1.7} aria-hidden="true" />
            <span>笔记在别处已更新</span>
          </div>
          <p className="nr-conflict-tx">{entry.localConflict.message}</p>
          <div className="nr-conflict-acts">
            <button
              type="button"
              className="btn sm pri"
              data-testid="note-conflict-merge"
              onClick={() => void resolveLocalNoteConflict(scope, activeKey, 'merge', qc)}
            >
              合并两版
            </button>
            <button
              type="button"
              className="btn sm"
              data-testid="note-conflict-mine"
              onClick={() => void resolveLocalNoteConflict(scope, activeKey, 'keep_mine', qc)}
            >
              保留我的草稿（自动备份远端）
            </button>
            <button
              type="button"
              className="btn sm"
              data-testid="note-conflict-remote"
              onClick={() => void resolveLocalNoteConflict(scope, activeKey, 'use_remote', qc)}
            >
              采用远端最新
            </button>
          </div>
        </div>
      ) : null}

      <div className="nr-editor-area">
        <NoteEditor
          key={`${scope}:${activeKey}`}
          value={entry.markdown}
          externalRev={entry.externalRev}
          sourceMode={sourceMode}
          readOnly={editorReadOnly}
          placeholder={
            !entry.loaded
              ? '正在载入笔记…'
              : scope === 'project' && project
                ? `记录「${project.title}」跨话题的精读结论、关键依据与待跟进事项…`
                : '选中对话文字点「记入笔记」，或直接在此写下精读批注…'
          }
          onChange={(nextMd: string, opts?: { preserveTrailing?: boolean }) => {
            updateNoteMarkdown(scope, activeKey, nextMd, qc, {
              readOnly: activeReadOnly,
              preserveTrailing: opts?.preserveTrailing,
            });
          }}
          onBlurFlush={() => {
            if (!editorReadOnly && entry.dirty && !entry.localConflict) {
              void flushNoteSave(scope, activeKey, qc);
            }
          }}
          onJumpAnchor={onJumpAnchor}
        />
      </div>

      {unsentEntries.length >= 2 ? (
        <div className="nr-pick">
          <button
            type="button"
            className="nr-pick-bar"
            data-testid="note-pick-toggle"
            aria-expanded={pickerOpen}
            onClick={() => setPickerOpen((v: boolean) => !v)}
          >
            <ListChecks strokeWidth={1.6} aria-hidden="true" />
            <span>待发送条目（已选 {summaryPreview.count}/{unsentEntries.length}）</span>
            {pickerOpen ? <ChevronDown strokeWidth={1.6} aria-hidden="true" /> : <ChevronUp strokeWidth={1.6} aria-hidden="true" />}
          </button>
          {pickerOpen ? (
            <div className="nr-pick-list" data-testid="note-pick-list">
              {unsentEntries.map((item: UnsentNoteEntry) => {
                const checked: boolean = selectedIds.has(item.id);
                return (
                  <label key={item.id} className="nr-pick-row">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => handleToggleEntry(item.id)}
                    />
                    <span className="nr-pick-tx">{item.preview}</span>
                  </label>
                );
              })}
            </div>
          ) : null}
        </div>
      ) : null}

      <div className="nr-foot">
        <div className="nr-foot-l">
          <button
            type="button"
            className="btn sm nr-insert-btn"
            data-testid="note-insert-composer"
            disabled={!entry.loaded || topicReadOnly || summaryPreview.count === 0}
            title={topicReadOnly ? '当前话题不可发言' : '将勾选的未发笔记追加到当前输入框，不关闭笔记栏'}
            onClick={handleInsertComposer}
          >
            <CornerDownLeft strokeWidth={1.6} aria-hidden="true" />
            <span>填入输入框</span>
          </button>

          {targetOptions.length > 0 && activeTarget ? (
            <button
              ref={targetBtnRef}
              type="button"
              className="btn sm nr-target-btn"
              data-testid="note-target-btn"
              aria-haspopup="menu"
              aria-expanded={targetMenuOpen}
              onClick={() => {
                if (targetMenuOpen) {
                  setTargetMenuOpen(false);
                  return;
                }
                const r = targetBtnRef.current?.getBoundingClientRect();
                if (r) {
                  setTargetMenuPos({
                    bottom: Math.max(12, window.innerHeight - r.top + 6),
                    left: Math.max(12, Math.min(r.left, window.innerWidth - 220)),
                  });
                }
                setTargetMenuOpen(true);
              }}
            >
              <span className="nr-target-tx">发给 {activeTarget.shortLabel}</span>
              <ChevronDown strokeWidth={1.6} aria-hidden="true" />
            </button>
          ) : null}
        </div>

        <button
          type="button"
          className="btn sm pri nr-send-btn short"
          data-testid="note-summary-send"
          disabled={!entry.loaded || sending || !activeTarget || summaryPreview.count === 0}
          onClick={() => void handleSummarySend()}
        >
          <Send strokeWidth={1.6} aria-hidden="true" />
          <span>
            {sending
              ? '发送中…'
              : summaryPreview.count > 0
                ? `汇总发送 (${summaryPreview.count})`
                : '汇总发送'}
          </span>
        </button>
      </div>

      {targetMenuOpen && targetMenuPos
        ? createPortal(
            <div
              ref={targetMenuRef}
              className="nr-target-menu"
              role="menu"
              aria-label="选择汇总发送对象"
              data-testid="note-target-menu"
              data-note-ui="1"
              style={{ bottom: targetMenuPos.bottom, left: targetMenuPos.left }}
            >
              {targetOptions.map((opt: NoteSendTargetOption) => (
                <button
                  key={opt.kind}
                  type="button"
                  role="menuitemradio"
                  aria-checked={activeTarget?.kind === opt.kind}
                  className={`nr-target-opt${activeTarget?.kind === opt.kind ? ' is-on' : ''}`}
                  data-testid={`note-target-opt-${opt.kind}`}
                  onClick={() => {
                    setTargetKind(opt.kind);
                    setTargetMenuOpen(false);
                  }}
                >
                  <span>{opt.label}</span>
                </button>
              ))}
            </div>,
            portalRoot(),
          )
        : null}
    </div>
  );
};

type ReadOnlySetState = Set<string>;
